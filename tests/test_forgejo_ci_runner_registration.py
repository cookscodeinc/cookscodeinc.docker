# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""forgejo ci_runner: registering a runner whose configuration is missing on the guest.

The role's own tasks (ci_runner/guest/list.yml and runner.yml) run under real Ansible against a small stand-in for
Forgejo's administrator runner API. A registration that was never used (offline, no version, no labels) is what a run
leaves that stopped before it wrote the configuration: it is removed by its id and the runner is registered again. Every
other registration of the name stops the run with nothing changed. sudo and systemctl are recording scripts, and the unit
folder in the copied role is a temporary one. Never skips.
"""

import getpass
import grp
import http.server
import json
import os
import shutil
import stat
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
AS_ROOT = ROOT / "tests/hostpart/bin/python-as-root"
NAME = "example-native-ci"
OTHER = {"id": 7, "name": "example-other-ci", "status": "offline", "version": "", "labels": None}
UNUSED = {"id": 4, "name": NAME, "status": "offline", "version": "", "labels": None}
SWITCHED_OFF = {"id": 4, "name": NAME, "status": "offline", "version": "v12.0.0", "labels": ["example"]}
MESSAGE = f"Forgejo already has a runner named {NAME} but the guest has no configuration for it"

SUDO = """#!/bin/sh
while [ $# -gt 0 ]; do
  case "$1" in -u|-p) shift 2;; -*) shift;; *) break;; esac
done
exec "$@"
"""
SYSTEMCTL = """#!/bin/sh
for a; do last="$a"; done
s="$FAKE_SYSTEMD_STATE"
case "$*" in
  *show*) echo "Id=$last"; echo "LoadState=loaded"
    if [ -f "$s.active" ]; then echo "ActiveState=active"; else echo "ActiveState=inactive"; fi
    if [ -f "$s.enabled" ]; then echo "UnitFileState=enabled"; else echo "UnitFileState=disabled"; fi;;
  *is-enabled*) if [ -f "$s.enabled" ]; then echo enabled; exit 0; fi; echo disabled; exit 1;;
  *is-active*) if [ -f "$s.active" ]; then echo active; exit 0; fi; echo inactive; exit 3;;
  *enable*) touch "$s.enabled";;
  *start*) touch "$s.active";;
esac
exit 0
"""


class Forgejo(http.server.BaseHTTPRequestHandler):
    """GET lists the runners, POST registers one (as Forgejo does: offline, no version, labels null), DELETE by id."""

    runners: list[dict[str, Any]]
    calls: list[str]

    def reply(self, code: int, body: Any = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        if body is not None:
            self.wfile.write(json.dumps(body).encode())

    def do_GET(self) -> None:
        self.reply(200, self.runners)

    def do_POST(self) -> None:
        sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        new = max([item["id"] for item in self.runners] + [100]) + 1
        self.calls.append(f"POST {sent['name']}")
        self.runners.append({"id": new, "name": sent["name"], "status": "offline", "version": "", "labels": None})
        self.reply(201, {"id": new, "uuid": f"uuid-{new}", "token": f"token-{new}"})

    def do_DELETE(self) -> None:
        wanted = int(self.path.rsplit("/", 1)[1])
        self.calls.append(f"DELETE {wanted}")
        self.runners[:] = [item for item in self.runners if item["id"] != wanted]
        self.reply(204)

    def log_message(self, *args: Any) -> None:
        pass


class Guest:
    """The guest's files in a temporary folder, and the play that runs the real tasks for one runner."""

    def __init__(self, tmp: Path, url: str, handler: type[Forgejo]) -> None:
        self.tmp, self.url, self.api = tmp, url, handler
        self.config = tmp / f"etc/{NAME}.json"
        self.home = tmp / "home"
        self.units = tmp / "units"
        for folder in (self.config.parent, self.units, tmp / "bin"):
            folder.mkdir()
        for name, text in (("sudo", SUDO), ("systemctl", SYSTEMCTL)):
            program = tmp / "bin" / name
            program.write_text(text)
            program.chmod(program.stat().st_mode | stat.S_IXUSR)
        role = tmp / "roles/forgejo"
        shutil.copytree(ROOT / "roles/forgejo", role)
        tasks = role / "tasks/ci_runner/guest/runner.yml"
        text = tasks.read_text(encoding="utf-8")
        assert text.count('"/etc/systemd/system/') == 2
        tasks.write_text(text.replace('"/etc/systemd/system/', f'"{self.units}/'), encoding="utf-8")

    def runner(self, name: str) -> dict[str, Any]:
        return {
            "name": name,
            "state": "present",
            "capacity": 1,
            "privileged": False,
            "labels": ["example"],
            "description": "Example runner",
            "unit_description": "Example runner",
            "unit": f"{name}-unit",
            "config": str(self.config.with_name(f"{name}.json")),
            "home": str(self.home),
            "connection": "example",
        }

    def run(self, *names: str) -> tuple[int, str]:
        play = [
            {
                "hosts": "localhost",
                "gather_facts": False,
                "module_defaults": {"ansible.builtin.uri": {"return_content": True, "use_proxy": False}},
                "tasks": [
                    {"ansible.builtin.include_role": {"name": "forgejo", "tasks_from": "ci_runner/guest/list"}},
                    {
                        "ansible.builtin.include_role": {"name": "forgejo", "tasks_from": "ci_runner/guest/runner"},
                        "loop": [self.runner(name) for name in names or (NAME,)],
                        "loop_control": {"loop_var": "__runner"},
                    },
                ],
            }
        ]
        (self.tmp / "play.yml").write_text(yaml.safe_dump(play))
        extra = {
            "forgejo_ci_runner_forgejo_url": self.url,
            "forgejo_ci_runner_forgejo_host": "localhost",
            "forgejo_ci_runner_server_url": "http://192.0.2.65:13300/",
            "forgejo_ci_runner_user": getpass.getuser(),
            "forgejo_ci_runner_group": grp.getgrgid(os.getgid()).gr_name,
        }
        env = {
            **os.environ,
            "PATH": f"{self.tmp / 'bin'}{os.pathsep}{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
            "ANSIBLE_ROLES_PATH": str(self.tmp / "roles"),
            "ANSIBLE_BECOME_EXE": str(self.tmp / "bin/sudo"),
            "ANSIBLE_LOCALHOST_WARNING": "False",
            "ANSIBLE_NOCOLOR": "1",
            "FAKE_SYSTEMD_STATE": str(self.tmp / "unit"),
        }
        command = shutil.which("ansible-playbook", path=env["PATH"])
        assert command, "ansible-playbook is not on PATH (install the project venv); this test never skips"
        result = subprocess.run(
            [
                command,
                "-i",
                "localhost,",
                "-c",
                "local",
                "-e",
                f"ansible_python_interpreter={AS_ROOT}",
                "-e",
                json.dumps(extra),
                str(self.tmp / "play.yml"),
            ],
            cwd=self.tmp,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode, result.stdout + result.stderr

    def token(self) -> str:
        return json.loads(self.config.read_text())["server"]["connections"]["example"]["token"]


@pytest.fixture
def guest(tmp_path: Path) -> Iterator[Guest]:
    handler = type("Handler", (Forgejo,), {"runners": [], "calls": []})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield Guest(tmp_path, f"http://127.0.0.1:{server.server_address[1]}", handler)
    finally:
        server.shutdown()
        server.server_close()


def test_a_new_runner_is_registered_once_and_kept(guest: Guest) -> None:
    code, out = guest.run()
    assert code == 0, out[-3000:]
    assert guest.api.calls == [f"POST {NAME}"]
    assert guest.token() == "token-101"
    code, out = guest.run()
    assert code == 0, out[-3000:]
    assert "changed=0" in out, out[-1500:]
    assert guest.api.calls == [f"POST {NAME}"]


@pytest.mark.parametrize("labels", [None, []])
def test_a_registration_that_was_never_used_is_replaced(guest: Guest, labels: Any) -> None:
    guest.api.runners += [dict(OTHER), dict(UNUSED, labels=labels)]
    code, out = guest.run()
    assert code == 0, out[-3000:]
    assert guest.api.calls == ["DELETE 4", f"POST {NAME}"]
    assert [item["name"] for item in guest.api.runners] == [OTHER["name"], NAME]
    assert guest.token() == "token-101"
    assert "an earlier run stopped before it wrote the configuration" in " ".join(out.split())
    code, out = guest.run()
    assert code == 0 and "changed=0" in out, out[-1500:]


def test_a_run_that_stops_after_the_registration_is_finished_by_the_next_one(guest: Guest) -> None:
    """The real failure: something stands where the runner's state folder has to be."""
    guest.home.write_text("in the way")
    code, out = guest.run()
    assert code != 0 and "already exists as a file" in out, out[-3000:]
    assert not guest.config.exists()
    assert [item["name"] for item in guest.api.runners] == [NAME]
    guest.home.unlink()
    code, out = guest.run()
    assert code == 0, out[-3000:]
    assert guest.api.calls == [f"POST {NAME}", "DELETE 101", f"POST {NAME}"]
    assert [item["name"] for item in guest.api.runners] == [NAME]


@pytest.mark.parametrize(
    "registered",
    [
        pytest.param([SWITCHED_OFF], id="used-and-only-switched-off"),
        pytest.param([dict(SWITCHED_OFF, status="idle")], id="online"),
        pytest.param([dict(UNUSED, status="idle")], id="online-without-version-and-labels"),
        pytest.param([dict(UNUSED, version="v12.0.0")], id="has-a-version"),
        pytest.param([dict(UNUSED, labels=["example"])], id="has-labels"),
        pytest.param([UNUSED, dict(UNUSED, id=5)], id="two-of-the-name"),
        pytest.param([{k: v for k, v in UNUSED.items() if k != "status"}], id="no-status-field"),
        pytest.param([{k: v for k, v in UNUSED.items() if k != "version"}], id="no-version-field"),
        pytest.param([{k: v for k, v in UNUSED.items() if k != "labels"}], id="no-labels-field"),
    ],
)
def test_any_other_registration_of_the_name_stops_the_run(guest: Guest, registered: list[dict[str, Any]]) -> None:
    guest.api.runners += [dict(item) for item in registered]
    before = json.dumps(guest.api.runners)
    code, out = guest.run()
    assert code != 0, out[-3000:]
    assert MESSAGE in " ".join(out.split()), out[-3000:]
    assert guest.api.calls == []
    assert json.dumps(guest.api.runners) == before
    assert not guest.config.exists()


def test_each_runner_of_the_guest_is_judged_on_its_own(guest: Guest) -> None:
    """The first runner's registration was never used and is replaced; the second one's was used, so the run stops."""
    second = dict(SWITCHED_OFF, id=5, name="example-second-ci")
    guest.api.runners += [dict(UNUSED), dict(second)]
    code, out = guest.run(NAME, second["name"])
    assert code != 0, out[-3000:]
    assert f"Forgejo already has a runner named {second['name']}" in " ".join(out.split()), out[-3000:]
    assert guest.api.calls == ["DELETE 4", f"POST {NAME}"]
    assert second in guest.api.runners
