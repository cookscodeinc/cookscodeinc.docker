# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""forgejo ci_runner guest cleanup timer, run end to end against stand-ins.

The role's cleanup tasks run through ansible-playbook with systemctl, sudo and docker replaced by recording scripts,
into a temporary unit directory. The rendered service's commands are then executed against the recording docker, so
the test proves exactly what the timer would remove: never running containers, tagged images or volumes. Never skips.
"""

import os
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/forgejo"
PLAYBOOK = Path(sys.executable).parent / "ansible-playbook"
if not PLAYBOOK.exists():
    PLAYBOOK = Path(shutil.which("ansible-playbook") or "ansible-playbook")

# The tests' "root" interpreter (tests/hostpart): files owned by root are owned by the account running the tests.
AS_ROOT = ROOT / "tests/hostpart/bin/python-as-root"

SERVICE = "cookscodeinc-forgejo-ci-cleanup.service"
TIMER = "cookscodeinc-forgejo-ci-cleanup.timer"
UNITS = [SERVICE, TIMER]

SUDO = """#!/bin/sh
while [ $# -gt 0 ]; do
  case "$1" in -u|-p) shift 2;; -*) shift;; *) break;; esac
done
exec "$@"
"""
# Keeps enabled/active state in marker files so the module sees its own changes.
SYSTEMCTL = """#!/bin/sh
echo "$*" >> "$FAKE_SYSTEMCTL_LOG"
s="$FAKE_SYSTEMD_STATE"
for a; do last="$a"; done
case "$*" in
  *show*)
    echo "Id=$last"; echo "Names=$last"; echo "LoadState=loaded"
    if [ -f "$s.active" ]; then echo "ActiveState=active"; echo "SubState=waiting"
    else echo "ActiveState=inactive"; echo "SubState=dead"; fi
    if [ -f "$s.enabled" ]; then echo "UnitFileState=enabled"; else echo "UnitFileState=disabled"; fi
    exit 0;;
  *is-enabled*) if [ -f "$s.enabled" ]; then echo enabled; exit 0; fi; echo disabled; exit 1;;
  *is-active*) if [ -f "$s.active" ]; then echo active; exit 0; fi; echo inactive; exit 3;;
  *disable*) rm -f "$s.enabled";;
  *enable*) touch "$s.enabled";;
  *stop*) rm -f "$s.active";;
  *start*) touch "$s.active";;
esac
exit 0
"""
DOCKER = """#!/bin/sh
echo "$*" >> "$FAKE_DOCKER_LOG"
exit 0
"""


def executable(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def run(tmp: Path, state: str, **variables: object) -> tuple[int, str, list[str]]:
    bindir = tmp / "bin"
    bindir.mkdir(exist_ok=True)
    for name, text in (("sudo", SUDO), ("systemctl", SYSTEMCTL), ("docker", DOCKER), ("fstrim", DOCKER)):
        executable(bindir / name, text)
    units = tmp / "units"
    units.mkdir(exist_ok=True)
    log = tmp / "systemctl.log"
    log.write_text("")
    play = [
        {
            "hosts": "localhost",
            "gather_facts": False,
            "tasks": [
                {
                    "ansible.builtin.include_role": {"name": "forgejo", "tasks_from": "ci_runner/guest/cleanup"},
                    "vars": {"__forgejo_ci_runner_cleanup_state": state, "__forgejo_ci_runner_cleanup_units": UNITS},
                }
            ],
        }
    ]
    (tmp / "play.yml").write_text(yaml.safe_dump(play))
    extra = {
        "forgejo_ci_runner_unit_dir": str(units),
        "forgejo_ci_runner_cleanup_docker_cli": str(bindir / "docker"),
        "forgejo_ci_runner_cleanup_fstrim_cli": str(bindir / "fstrim"),
        **variables,
    }
    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "ANSIBLE_ROLES_PATH": str(ROOT / "roles"),
        "ANSIBLE_BECOME_EXE": str(bindir / "sudo"),
        "ANSIBLE_LOCALHOST_WARNING": "False",
        "ANSIBLE_NOCOLOR": "1",
        "ANSIBLE_PIPELINING": "1",
        "FAKE_SYSTEMCTL_LOG": str(log),
        "FAKE_SYSTEMD_STATE": str(tmp / "timer"),
    }
    result = subprocess.run(
        [str(PLAYBOOK), "-i", "localhost,", "-c", "local", "-e", "ansible_python_interpreter=" + str(AS_ROOT),
         "-e", yaml.safe_dump(extra, default_flow_style=True).strip(), str(tmp / "play.yml")],
        cwd=tmp, env=env, capture_output=True, text=True, check=False,
    )
    return result.returncode, result.stdout + result.stderr, log.read_text().splitlines()


def exec_lines(tmp: Path) -> list[list[str]]:
    lines = (tmp / "units" / SERVICE).read_text().splitlines()
    return [shlex.split(line.split("=", 1)[1]) for line in lines if line.startswith("ExecStart=")]


def test_present_installs_and_starts_the_timer_then_is_idempotent(tmp_path: Path) -> None:
    code, out, calls = run(tmp_path, "present")
    assert code == 0, out
    assert sorted(p.name for p in (tmp_path / "units").iterdir()) == sorted(UNITS)
    assert any("daemon-reload" in c for c in calls), calls
    assert any("enable" in c and TIMER in c for c in calls), calls
    assert any("start" in c and TIMER in c for c in calls), calls
    timer = (tmp_path / "units" / TIMER).read_text()
    assert "OnUnitActiveSec=1d" in timer and "Persistent=true" in timer

    code, out, calls = run(tmp_path, "present")
    assert code == 0, out
    assert not any("daemon-reload" in c for c in calls), calls
    assert "changed=0" in out, out


def test_service_removes_only_old_stopped_containers_dangling_images_and_old_cache(tmp_path: Path) -> None:
    code, out, _ = run(tmp_path, "present")
    assert code == 0, out
    docker_log = tmp_path / "docker.log"
    docker_log.write_text("")
    env = {**os.environ, "FAKE_DOCKER_LOG": str(docker_log)}
    for argv in exec_lines(tmp_path):
        subprocess.run(argv, env=env, check=True)
    assert docker_log.read_text().splitlines() == [
        "container prune --force --filter until=24h",
        "image prune --force",
        "builder prune --force --filter until=72h",
        "--all --verbose --quiet-unsupported",
    ]
    docker_commands = " | ".join(" ".join(a[1:]) for a in exec_lines(tmp_path) if a[0].endswith("docker"))
    for forbidden in ("--all", "-a", "volume", "system", "rm", "rmi", "kill", "stop"):
        assert forbidden not in docker_commands.split(), (forbidden, docker_commands)


def test_ages_and_trim_are_settings(tmp_path: Path) -> None:
    code, out, _ = run(
        tmp_path, "present",
        forgejo_ci_runner_cleanup_container_age="6h",
        forgejo_ci_runner_cleanup_build_cache_age="168h",
        forgejo_ci_runner_cleanup_trim=False,
        forgejo_ci_runner_cleanup_interval="12h",
    )
    assert code == 0, out
    argv = exec_lines(tmp_path)
    assert [a[1:] for a in argv] == [
        ["container", "prune", "--force", "--filter", "until=6h"],
        ["image", "prune", "--force"],
        ["builder", "prune", "--force", "--filter", "until=168h"],
    ]
    assert "OnUnitActiveSec=12h" in (tmp_path / "units" / TIMER).read_text()


def test_absent_stops_and_removes_the_timer(tmp_path: Path) -> None:
    assert run(tmp_path, "present")[0] == 0
    code, out, calls = run(tmp_path, "absent")
    assert code == 0, out
    assert list((tmp_path / "units").iterdir()) == []
    assert any("disable" in c and TIMER in c for c in calls), calls
    assert any("stop" in c and TIMER in c for c in calls), calls
    assert any("daemon-reload" in c for c in calls), calls


def test_absent_without_a_timer_changes_nothing(tmp_path: Path) -> None:
    code, out, calls = run(tmp_path, "absent")
    assert code == 0, out
    assert calls == [], calls
    assert "changed=0" in out, out


def test_guest_present_and_absent_wire_the_cleanup() -> None:
    present = yaml.safe_load((ROLE / "tasks/ci_runner/guest/present.yml").read_text())
    absent = yaml.safe_load((ROLE / "tasks/ci_runner/guest/absent.yml").read_text())

    def cleanup(tasks: list) -> dict:
        flat = [step for task in tasks for step in task.get("block", [task])]
        found = [t for t in flat if t.get("ansible.builtin.include_tasks") == "ci_runner/guest/cleanup.yml"]
        assert len(found) == 1
        return found[0]["vars"]

    assert "forgejo_ci_runner_cleanup" in cleanup(present)["__forgejo_ci_runner_cleanup_state"]
    assert cleanup(present)["__forgejo_ci_runner_cleanup_units"] == UNITS
    assert cleanup(absent) == {"__forgejo_ci_runner_cleanup_state": "absent", "__forgejo_ci_runner_cleanup_units": UNITS}
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
    specs = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text())["argument_specs"]["main"]["options"]
    for name, value in defaults.items():
        if name.startswith("forgejo_ci_runner_cleanup"):
            assert specs[name]["default"] == value, name
