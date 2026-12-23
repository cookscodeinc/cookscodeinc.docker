# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The forgejo role's backup and backup_accept, run with real Ansible on the small machine of backup_standins.py.

The systemctl stand-in runs the installed unit's own commands, so what is tested is what the timer would run. The
guide's restore commands are taken from the guide and run as they are written.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from backup_standins import IMAGE_ID, ROOT, SECRET, Machine, executable, tree

ROLES = ROOT / "roles"
# The tests' "root" interpreter: files owned by root are owned by the account running the tests.
AS_ROOT = ROOT / "tests/hostpart/bin/python-as-root"
PACKAGE = """#!/usr/bin/python
import os
from ansible.module_utils.basic import AnsibleModule
module = AnsibleModule(argument_spec={"name": {"type": "list"}, "state": {"type": "str"}})
with open(os.path.join(os.environ["BACKUP_WORLD"], "packages.log"), "a") as log:
    log.write(" ".join(module.params["name"]) + "\\n")
module.exit_json(changed=False)
"""


class Host(Machine):
    """The machine with the role on it."""

    def __init__(self, top: Path) -> None:
        super().__init__(top)
        self.units = top / "units"
        self.units.mkdir()
        self.state.rmdir()  # the role makes it
        modules = top / "collections/ansible_collections/standin/test/plugins/modules"
        modules.mkdir(parents=True)
        (modules / "package.py").write_text(PACKAGE)
        # The module's Python: the tests' own, and it stands in for /usr/bin/python3 where the machine has none.
        executable(
            self.bin / "python",
            f"#!{sys.executable}\n"
            "import os, runpy, subprocess, sys\n"
            "if not os.path.exists('/usr/bin/python3'):\n"
            "    real = subprocess.Popen.__init__\n"
            "    def init(self, args, *more, **named):\n"
            "        python = isinstance(args, list) and os.fsdecode(args[0]) == '/usr/bin/python3'\n"
            "        real(self, [sys.executable, *args[1:]] if python else args, *more, **named)\n"
            "    subprocess.Popen.__init__ = init\n"
            f"sys.argv.insert(0, {str(AS_ROOT)!r})\n"
            "sys.argv.pop(1)\n"
            f"runpy.run_path({str(AS_ROOT)!r}, run_name='__main__')\n",
        )
        self.environment.update(
            BACKUP_UNITS=str(self.units),
            ANSIBLE_ROLES_PATH=str(ROLES),
            ANSIBLE_COLLECTIONS_PATH=f"{top / 'collections'}:{os.environ.get('ANSIBLE_COLLECTIONS_PATH', '')}",
            ANSIBLE_BECOME_EXE=str(self.bin / "sudo"),
            ANSIBLE_LOCALHOST_WARNING="False",
            ANSIBLE_NOCOLOR="1",
            ANSIBLE_LOCAL_TEMP=str(top / "atmp"),
            ANSIBLE_REMOTE_TEMP=str(top / "rtmp"),
        )

    def variables(self) -> dict[str, Any]:
        paths = {name: str(self.top / name) for name in ("install", "config", "state", "units")}
        return {
            "ansible_connection": "local",
            "ansible_python_interpreter": str(self.bin / "python"),
            "ansible_package_use": "standin.test.package",
            "forgejo_backup_paths": paths,
            "forgejo_backup_dir": str(self.backups),
            "forgejo_backup_min_free_gib": 0,
            "forgejo_base_dir": str(self.deployment),
            "forgejo_external_url": self.url,
            "forgejo_package_reader_credential_dir": str(self.helper),
        }

    def play(self, *entry_points: str, check: bool = False, **changes: Any) -> tuple[int, str]:
        tasks = [{"ansible.builtin.include_role": {"name": "forgejo", "tasks_from": e}} for e in entry_points]
        play = [{"hosts": "localhost", "gather_facts": False, "tasks": tasks}]
        (self.top / "play.yml").write_text(yaml.safe_dump(play))
        (self.top / "vars.json").write_text(json.dumps({**self.variables(), **changes}))
        program = Path(sys.executable).parent / "ansible-playbook"
        done = subprocess.run(
            [str(program), "-i", "localhost,", "-e", f"@{self.top / 'vars.json'}", str(self.top / "play.yml")]
            + (["--check"] if check else []),
            cwd=self.top,
            env=self.environment,
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )
        said = done.stdout + done.stderr
        assert SECRET not in said
        return done.returncode, said

    def files(self) -> list[str]:
        """What the entry point installed."""
        folders = [self.top / name for name in ("install", "config", "units")]
        return sorted(str(p.relative_to(self.top)) for f in folders if f.exists() for p in f.iterdir())

    def systemctl(self) -> list[str]:
        log = self.top / "systemctl.log"
        said = log.read_text().splitlines() if log.exists() else []
        log.write_text("")
        return said


@pytest.fixture
def host(tmp_path: Path) -> Iterator[Host]:
    made = Host(tmp_path)
    try:
        yield made
    finally:
        made.close()


INSTALLED = [
    "config/config.json",
    "install/backup.py",
    "install/backup_repositories.py",
    "units/cookscodeinc-forgejo-backup-start-again.service",
    "units/cookscodeinc-forgejo-backup.service",
    "units/cookscodeinc-forgejo-backup.timer",
]
PRESENT = {"forgejo_backup_state": "present"}


def test_nothing_is_installed_unless_the_site_asks_for_it(host: Host) -> None:
    code, said = host.play("backup")
    assert code == 0 and "changed=0" in said, said
    assert host.files() == [] and not host.backups.exists() and host.systemctl() == []


def test_present_installs_the_timer_and_a_repeat_changes_nothing(host: Host) -> None:
    code, said = host.play("backup", **PRESENT, forgejo_backup_time="03:15", forgejo_backup_keep_days=30)
    assert code == 0, said
    assert host.files() == INSTALLED
    assert host.backups.stat().st_mode & 0o777 == 0o700
    assert (host.top / "config").stat().st_mode & 0o777 == 0o700
    assert (host.top / "config/config.json").stat().st_mode & 0o777 == 0o600
    config = json.loads((host.top / "config/config.json").read_text())
    assert (config["keep_days"], config["min_free_gib"], config["destination"]) == (30, 0, str(host.backups))
    assert config["answers"] == f"{host.url}api/healthz"
    assert config["sources"][0] == {"name": "data", "volume": "cookscodeinc-forgejo_data"}
    assert "/etc/cookscodeinc-forgejo-*" in config["host_paths"] and str(host.helper) in config["host_paths"]
    timer = (host.units / "cookscodeinc-forgejo-backup.timer").read_text()
    assert "OnCalendar=*-*-* 03:15:00" in timer and "Persistent=true" in timer
    calls = host.systemctl()
    assert any("daemon-reload" in call for call in calls)
    state = json.loads((host.top / "systemd.json").read_text())
    assert state["cookscodeinc-forgejo-backup.timer"] == {"active": True, "enabled": True}
    assert state["cookscodeinc-forgejo-backup-start-again.service"] == {"active": False, "enabled": True}
    # Installing makes no backup and does not touch the app.
    assert host.names() == [] and host.calls("docker") == []

    code, said = host.play("backup", **PRESENT, forgejo_backup_time="03:15", forgejo_backup_keep_days=30)
    assert code == 0 and "changed=0" in said, said
    assert not any("daemon-reload" in call for call in host.systemctl())


def test_check_mode_reports_and_changes_nothing(host: Host) -> None:
    code, said = host.play("backup", check=True, **PRESENT)
    assert code == 0 and "changed=0" not in said, said
    assert host.files() == [] and not host.backups.exists()


def test_the_units_start_the_app_again_and_do_not_hide_a_missing_disk(host: Host) -> None:
    code, said = host.play("backup", **PRESENT, forgejo_backup_dir=str(host.backups), forgejo_backup_mount_point="/")
    assert code != 0 and "forgejo_backup_mount_point is empty or" in said  # "/" itself is no backup disk
    code, said = host.play("backup", **PRESENT)
    assert code == 0, said
    service = (host.units / "cookscodeinc-forgejo-backup.service").read_text()
    program = f"/usr/bin/python3 -I {host.top}/install/backup.py"
    config = f"{host.top}/config/config.json"
    assert f"ExecStart={program} run {config}" in service
    assert f"ExecStopPost={program} start-again {config}" in service
    settings = [line for line in service.splitlines() if not line.startswith("#")]
    assert not [line for line in settings if line.startswith(("ProtectSystem", "ReadWritePaths", "RequiresMounts"))]
    boot = (host.units / "cookscodeinc-forgejo-backup-start-again.service").read_text()
    assert f"ConditionPathExists={host.top}/state/stopped" in boot and "WantedBy=multi-user.target" in boot


def test_a_missing_backup_disk_stops_the_run_before_a_folder_is_made(host: Host) -> None:
    disk = host.backups.parent
    code, said = host.play("backup", **PRESENT, forgejo_backup_mount_point=str(disk))
    assert code != 0 and f"nothing is mounted on {disk}" in said
    assert not disk.exists() and not host.systemctl()


@pytest.mark.parametrize(
    "wrong",
    [
        {"forgejo_backup_state": "sometimes"},
        {"forgejo_backup_time": "25:00"},
        {"forgejo_backup_time": "4:30"},
        {"forgejo_backup_keep_days": 0},
        {"forgejo_backup_min_free_gib": -1},
        {"forgejo_backup_dir": "/srv"},
        {"forgejo_backup_dir": "/srv/../etc/backups"},
        {"forgejo_backup_mount_point": "/mnt/other"},
    ],
)
def test_wrong_settings_are_refused(host: Host, wrong: dict[str, Any]) -> None:
    code, said = host.play("backup", **{**PRESENT, **wrong})
    assert code != 0 and ("Check the backup settings" in said or "Validating arguments" in said), said
    assert host.files() == [] and not host.backups.exists()


def test_accept_makes_a_backup_and_proves_a_restore_with_the_running_image(host: Host) -> None:
    code, said = host.play("backup", "backup_accept", **PRESENT)
    assert code == 0, said
    assert "git accepts its 2 repositories" in " ".join(said.split())
    (name,) = host.names()  # the stand-in is gone
    assert tree(host.backups / name / "data") == tree(host.volume)
    runs = [call for call in host.calls("docker") if call.startswith("run ")]
    assert len(runs) == 2
    for call in runs:
        assert f" {IMAGE_ID} " in call and "--network=none" in call and "--cap-drop=ALL" in call
        assert f"--volume={host.backups}/.stand-in/data:/var/lib/gitea" in call
    assert " migrate --work-path=/var/lib/gitea --config=/var/lib/gitea/custom/conf/app.ini" in runs[0]
    assert ":/var/lib/gitea:ro " in runs[1]
    assert host.runs and "opened_by_the_image" not in host.database.read_bytes().decode("latin-1")
    # A repeat proves a new backup.
    code, said = host.play("backup_accept", **PRESENT)
    assert code == 0 and len(host.names()) == 2, said


@pytest.mark.parametrize("damage", ["folder", "object"])
def test_accept_refuses_a_backup_with_a_missing_or_broken_repository(host: Host, damage: str) -> None:
    repository = host.repositories / "one.git"
    if damage == "folder":
        shutil.rmtree(repository)
    else:
        for path in (repository / "objects").glob("[0-9a-f][0-9a-f]/*"):
            path.unlink()
    code, said = host.play("backup", "backup_accept", **PRESENT)
    assert code != 0
    assert ("1 of 2 repositories are not in the copy: owner/one.git" if damage == "folder" else "git refuses") in said
    assert len(host.names()) == 1 and not host.names()[0].startswith("."), "the stand-in must go"


def test_accept_says_why_a_backup_failed(host: Host) -> None:
    assert host.play("backup", **PRESENT)[0] == 0
    host.hook(rsync_3="exit 1")
    code, said = host.play("backup_accept", **PRESENT)
    assert code != 0 and "The backup failed: rsync" in said
    assert host.runs and host.names() == []


def test_accept_tells_that_the_nightly_backups_were_failing(host: Host) -> None:
    assert host.play("backup", **PRESENT)[0] == 0
    last = host.state / "last-run.json"
    last.write_text(json.dumps({"started": 1.0, "ok": False, "error": "nothing is mounted on /mnt/disk"}))
    code, said = host.play("backup_accept", **PRESENT)
    assert code != 0 and "failed: nothing is mounted on /mnt/disk" in " ".join(said.split())
    assert len(host.names()) == 1
    record = json.loads(last.read_text())
    assert record["ok"] is True
    last.write_text(json.dumps({**record, "started": record["started"] - 50 * 3600}))
    code, said = host.play("backup_accept", **PRESENT)
    assert code != 0 and "was 50.0 hours ago" in said
    assert host.play("backup_accept", **PRESENT)[0] == 0


@pytest.mark.parametrize("state", ["absent", "teardown"])
def test_removal_keeps_every_backup(host: Host, state: str) -> None:
    assert host.play("backup", "backup_accept", **PRESENT)[0] == 0
    kept = tree(host.backups)
    code, said = host.play("backup", forgejo_backup_state=state)
    assert code == 0, said
    assert host.files() == [] and not host.state.exists() and tree(host.backups) == kept and host.runs
    units = json.loads((host.top / "systemd.json").read_text())
    assert not any(unit["active"] or unit["enabled"] for unit in units.values())
    code, said = host.play("backup", forgejo_backup_state=state)
    assert code == 0 and "changed=0" in said, said


def commands(guide: Path) -> str:
    """Every command of the guide's "How to restore", in order."""
    text = guide.read_text("utf-8").split("## How to restore", 1)[1].split("\n## ", 1)[0]
    blocks = re.findall(r"^ *```bash\n(.*?)^ *```$", text, re.MULTILINE | re.DOTALL)
    return "\n".join(blocks)


def replace_once(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, f"the guide has {old!r} {text.count(old)} times"
    return text.replace(old, new)


def test_the_guides_restore_commands_bring_everything_back(host: Host) -> None:
    host.sql("INSERT INTO note VALUES ('worth keeping')")
    assert host.play("backup", "backup_accept", **PRESENT)[0] == 0
    (name,) = host.names()
    before = tree(host.volume)
    kept = tree(host.backups)
    # Then somebody loses the data.
    shutil.rmtree(host.repositories)
    host.sql("DROP TABLE note")

    script = commands(ROLES / "forgejo/docs/backup.md")
    script = replace_once(script, "/var/backups/cookscodeinc-forgejo/20260131T043000Z", str(host.backups / name))
    script = replace_once(script, "PROJECT=/opt/forgejo", f"PROJECT={host.deployment}")
    script = replace_once(script, "http://127.0.0.1:3300/", host.url)
    executable(host.bin / "curl", '#!/bin/sh\necho "curl $*" >> "$BACKUP_WORLD/curl.log"\n')
    done = subprocess.run(
        ["bash", "-c", script], env=host.environment, capture_output=True, text=True, check=False, timeout=60
    )
    assert done.returncode == 0, done.stderr
    assert tree(host.volume) == before
    assert (host.top / "volume.before-restore").is_dir() and tree(host.backups) == kept
    assert host.runs and f"{host.url}api/healthz" in (host.top / "curl.log").read_text()


def test_the_settings_are_documented() -> None:
    defaults = yaml.safe_load((ROLES / "forgejo/defaults/main.yml").read_text("utf-8"))
    names = [name for name in defaults if name.startswith("forgejo_backup_")]
    assert len(names) == 6 and defaults["forgejo_backup_state"] == "absent"
    guide = (ROLES / "forgejo/docs/backup.md").read_text("utf-8")
    options = yaml.safe_load((ROLES / "forgejo/meta/argument_specs.yml").read_text("utf-8"))["argument_specs"]
    for name in names:
        assert f"| `{name}` |" in guide, name
        assert options["backup"]["options"][name]["default"] == defaults[name], name
    assert "backup_accept" in options
