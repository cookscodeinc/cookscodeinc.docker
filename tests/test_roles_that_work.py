# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Roles that stopped or were unsafe with their README's example, run by Ansible with folders of the test.

Nobody is root here: the copies of the roles lose "owner" and "group", and the shared container engine is a stand-in
that writes down what it was asked for; the role that installs Docker is an empty one.
"""

import getpass
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ENGINE = """---
- name: "Write down the call"
  ansible.builtin.lineinfile:
    path: "FOLDER/calls"
    line: "{{ container_engine_desired_state }} {{ container_engine_project_src }}"
    create: true
    mode: "0600"
"""


@pytest.fixture
def place(tmp_path: Path) -> Path:
    engine = (
        tmp_path
        / "c/ansible_collections/cookscodeinc/utils/roles/container_engine/tasks"
    )
    engine.mkdir(parents=True)
    (engine / "main.yml").write_text(ENGINE.replace("FOLDER", str(tmp_path)))
    docker = tmp_path / "c/ansible_collections/cookscodeinc/pkgs/roles/docker_ce/tasks"
    docker.mkdir(parents=True)
    (docker / "main.yml").write_text("---\n[]\n")
    return tmp_path


def run(
    place: Path, role: str, *options: str, tasks: str = "main", **settings: object
) -> subprocess.CompletedProcess[str]:
    copy = place / "c/ansible_collections/cookscodeinc/docker/roles" / role
    if not copy.exists():
        shutil.copytree(ROOT / "roles" / role, copy)
        for path in (copy / "tasks").rglob("*.yml"):
            text = path.read_text(encoding="utf-8")
            text = re.sub(r"(?m)^ +(?:owner|group): \"?(?:root|1000)\"?\n", "", text)
            path.write_text(text, encoding="utf-8")
    play = [
        {
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "vars": {
                "ansible_become_exe": str(ROOT / "tests/lifecycle/bin/fake-sudo"),
                "ansible_python_interpreter": sys.executable,
                "ansible_fqdn": "host.example.com",
                **settings,
            },
            "tasks": [
                {
                    "ansible.builtin.include_role": {
                        "name": f"cookscodeinc.docker.{role}",
                        "tasks_from": tasks,
                    }
                }
            ],
        }
    ]
    (place / "play.yml").write_text(json.dumps(play), encoding="utf-8")
    return subprocess.run(
        [
            str(Path(sys.executable).parent / "ansible-playbook"),
            "-i",
            "localhost,",
            str(place / "play.yml"),
            *options,
        ],
        env={
            **os.environ,
            "ANSIBLE_COLLECTIONS_PATH": str(place / "c"),
            "ANSIBLE_LOCAL_TEMP": str(place / "local"),
            "ANSIBLE_REMOTE_TEMP": str(place / "remote"),
            "ANSIBLE_NOCOLOR": "1",
        },
        cwd=place,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.mark.parametrize("role", ["px4", "ros2"])
def test_a_development_container_comes_and_goes_and_the_workspace_stays(
    place: Path, role: str
) -> None:
    base = place / role
    settings = {f"{role}_base_dir": str(base), f"{role}_extra_environment": {"A": "b"}}
    first = run(place, role, **settings)
    assert first.returncode == 0, first.stdout + first.stderr
    service = yaml.safe_load((base / "compose.yml").read_text())["services"][role]
    assert service["command"] == ["sleep", "infinity"]
    assert service["environment"]["A"] == "b"
    assert mode(base / "compose.yml") == 0o600
    for volume in service["volumes"]:
        assert Path(volume.split(":")[0]).is_dir(), volume
    assert (place / "calls").read_text().split() == ["present", str(base)]
    second = run(place, role, **settings)
    assert second.returncode == 0 and "changed=0" in second.stdout, second.stdout

    (base / "workspace/my-work").write_text("mine")
    gone = run(place, role, **settings, **{f"{role}_state": "absent"})
    assert gone.returncode == 0, gone.stdout
    assert "teardown" in (place / "calls").read_text()
    assert (base / "workspace/my-work").read_text() == "mine"
    all_gone = run(place, role, **settings, **{f"{role}_state": "teardown"})
    assert all_gone.returncode == 0 and not base.exists(), all_gone.stdout


@pytest.mark.parametrize(
    "passwords",
    [
        {},
        {"timesketch_admin_password": "mine"},
        {
            "timesketch_admin_password": "SetSecurePasswordHere",
            "timesketch_db_password": "mine",
        },
    ],
)
def test_timesketch_never_starts_with_a_password_everybody_knows(
    place: Path, passwords: dict[str, str]
) -> None:
    base = place / "timesketch"
    done = run(place, "timesketch", timesketch_base_dir=str(base), **passwords)
    assert done.returncode != 0 and "passwords of your own" in done.stdout
    assert not base.exists() and not (place / "calls").exists()


def test_timesketch_keeps_its_secrets_and_its_key(place: Path) -> None:
    base = place / "timesketch"
    settings = {
        "timesketch_base_dir": str(base),
        "timesketch_admin_password": "first-one",
        "timesketch_db_password": "second-one",
    }
    first = run(place, "timesketch", tasks="configure/01_seed", **settings)
    assert first.returncode == 0, first.stdout + first.stderr
    files = [base / "compose.yml", base / "config/timesketch.conf", base / "secret_key"]
    assert [mode(path) for path in files] == [0o600] * 3
    web = yaml.safe_load(files[0].read_text())["services"]["timesketch-web"]
    assert web["ports"] == ["127.0.0.1:5000:5000"]
    key = files[2].read_text().strip()
    assert len(key) == 64 and f'SECRET_KEY = "{key}"' in files[1].read_text()
    second = run(place, "timesketch", "--diff", tasks="configure/01_seed", **settings)
    assert second.returncode == 0 and "changed=0" in second.stdout, second.stdout
    for output in (first.stdout, second.stdout):
        assert key not in output and "second-one" not in output


def scanner(place: Path, user: str) -> dict[str, str]:
    return {
        "skillspector_user": user,
        "skillspector_group": user,
        "skillspector_user_home": str(place / "home"),
        "skillspector_base_dir": str(place / "base"),
    }


def test_skillspector_leaves_an_existing_account_as_it_is(place: Path) -> None:
    (place / "home").mkdir(mode=0o710)
    (place / "home").chmod(0o710)
    me = getpass.getuser()
    done = run(place, "skillspector", tasks="configure/01_seed", **scanner(place, me))
    assert done.returncode == 0, done.stdout + done.stderr
    assert mode(place / "home") == 0o710
    assert f"{os.getuid()}:{os.getgid()}" in (place / "base/compose.yml").read_text()


def test_skillspector_makes_a_missing_account(place: Path) -> None:
    done = run(
        place,
        "skillspector",
        "--check",
        tasks="configure/01_seed",
        **scanner(place, "no-such-scanner"),
    )
    assert done.returncode == 0, done.stdout + done.stderr
    made = done.stdout.split("Make the account] ")[1].split("TASK")[0]
    assert "changed: [localhost]" in made
    steps = yaml.safe_load(
        (ROOT / "roles/skillspector/tasks/configure/01_seed.yml").read_text()
    )
    account = steps[1]["block"][1]["ansible.builtin.user"]
    assert account["shell"] == "/usr/sbin/nologin" and account["password_lock"] is True


def test_paperclip_is_not_put_back_without_the_sign_in_keys(place: Path) -> None:
    backup = place / "backups/20260131T051000Z"
    (backup / "data").mkdir(parents=True)
    (backup / "backup.json").write_text("{}")
    (place / "base/data").mkdir(parents=True)
    done = run(
        place,
        "paperclip",
        tasks="restore",
        paperclip_restore_backup=backup.name,
        paperclip_backup_dir=str(place / "backups"),
        paperclip_directory={
            "base": str(place / "base"),
            "data": str(place / "base/data"),
        },
        paperclip_file={
            name: str(place / "base" / name)
            for name in ("restored", "compose", "secrets", "marker")
        },
    )
    assert done.returncode != 0, done.stdout
    assert "Set paperclip_auth_secret and paperclip_tool_signing_secret" in re.sub(
        r"\s+", " ", done.stdout
    )
    assert [path.name for path in (place / "base").iterdir()] == ["data"]


def test_headscale_and_live_site_do_not_say_or_show_more_than_is_so() -> None:
    role = ROOT / "roles/headscale"
    texts = [
        (role / name).read_text(encoding="utf-8")
        for name in ("tasks/configure/01_seed.yml", "handlers/main.yml")
    ]
    for text in texts:
        for task in yaml.safe_load(text):
            template = task.get("ansible.builtin.template", {})
            if template.get("src") == "compose.yml.j2":
                assert template["mode"] == "0600"
    defaults = yaml.safe_load((role / "defaults/main.yml").read_text(encoding="utf-8"))
    assert defaults["headscale_headplane_host_bind_ip"] == "127.0.0.1"
    status = (ROOT / "roles/live_site/tasks/status.yml").read_text(encoding="utf-8")
    assert "Cloudflare Access" not in status and "not checked here" in status
