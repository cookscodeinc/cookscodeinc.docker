# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""forgejo ci_runner, part guest, state absent: with and without the guest.

The real entry point runs under real Ansible against a stand-in for Forgejo: its runner API, its sign-in and its command
line. The guest is either this machine with recording scripts (healthy, or with one that fails: broken inside) or an SSH
address nobody answers (off or gone). Never skips.
"""

import base64
import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from test_forgejo_ci_runner_registration import AS_ROOT, HOSTPART, ROOT, SUDO, Forgejo

MINE = ("example-native-ci-2", "example-flatpak-ci-2")
OTHERS = ("example-native-ci", "example-native-ci-22")
CLI = """#!/bin/sh
case "$*" in
  *"user list"*) printf 'ID\\tUsername\\tEmail\\tIsActive\\n1\\tci-admin\\tci@example.invalid\\ttrue\\n';;
  *change-password*) while [ "$1" != --password ]; do shift; done; printf %s "$2" > "$FAKE_PASSWORD";;
esac
"""
BROKEN = '#!/bin/sh\necho "Read-only file system" >&2\nexit 1\n'


class SignedForgejo(Forgejo, http.server.BaseHTTPRequestHandler):
    """The runner API behind Forgejo's sign-in: only the password the command line set last is good."""

    password: Path

    def signed_in(self) -> bool:
        good = self.password.read_text() if self.password.exists() else ""
        sent = self.headers.get("Authorization", "")
        return bool(good) and sent == "Basic " + base64.b64encode(f"ci-admin:{good}".encode()).decode()

    def do_GET(self) -> None:
        if not self.signed_in():
            self.reply(401)
        elif self.path == "/api/v1/user":
            self.reply(200, {"login": "ci-admin", "is_admin": True})
        else:
            self.reply(200, self.runners)

    def do_DELETE(self) -> None:
        if self.signed_in():
            super().do_DELETE()
        else:
            self.reply(401)


class World:
    def __init__(self, tmp: Path, url: str, api: type[SignedForgejo]) -> None:
        self.tmp, self.url, self.api = tmp, url, api
        for folder in ("bin", "units", "etc", "state"):
            (tmp / folder).mkdir()
        for name, text in (("sudo", SUDO), ("forgejo", CLI)):
            self.program(name, text)
        # systemctl is the fake one of the host part, unless a test puts another in bin.
        systemd = {"unit_dir": f"{tmp}/units", "units": {}, "unit_ports": {}, "listening": []}
        (tmp / "state.json").write_text(json.dumps(systemd))
        role = tmp / "roles/forgejo"
        shutil.copytree(ROOT / "roles/forgejo", role)
        # The guest's fixed places are in the temporary folder.
        for path in (role / "tasks/ci_runner/guest").glob("*.yml"):
            text = path.read_text(encoding="utf-8").replace('"/etc/systemd/system/', f'"{tmp}/units/')
            text = text.replace('match("^/etc/', 'match("^/').replace('match("^/var/lib/[^ /]+$")', 'match("^/")')
            path.write_text(text, encoding="utf-8")
        for name in MINE:
            (tmp / f"units/{name.lower()}.service").write_text("unit")
            (tmp / f"etc/{name}.json").write_text("{}")
            (tmp / f"state/{name}").mkdir()

    def program(self, name: str, text: str) -> None:
        path = self.tmp / "bin" / name
        path.write_text(text)
        path.chmod(0o755)

    def register(self, *names: str) -> None:
        for name in names:
            number = len(self.api.runners) + 1
            self.api.runners.append({"id": number, "name": name, "status": "offline", "version": "v1", "labels": ["x"]})

    def left(self) -> list[str]:
        return [item["name"] for item in self.api.runners]

    def files(self) -> list[str]:
        return sorted(str(p.relative_to(self.tmp)) for d in ("units", "etc", "state") for p in (self.tmp / d).iterdir())

    def run(self, *, reachable: bool, **settings: Any) -> tuple[int, str]:
        local = {"ansible_connection": "local", "ansible_python_interpreter": str(AS_ROOT)}
        # Nobody answers there: any task that is not sent to the Forgejo host ends the run as unreachable.
        gone = {"ansible_host": "127.0.0.1", "ansible_port": 9, "ansible_ssh_common_args": "-F /dev/null"}
        hosts = {"guest": local if reachable else gone, "server": local}
        (self.tmp / "hosts.yml").write_text(yaml.safe_dump({"all": {"hosts": hosts}}))
        play = {
            "hosts": "guest",
            "gather_facts": False,
            "tasks": [{"ansible.builtin.include_role": {"name": "forgejo", "tasks_from": "ci_runner"}}],
        }
        (self.tmp / "play.yml").write_text(yaml.safe_dump([play]))
        runners = [
            {
                "name": name,
                "unit": name,
                "config": f"{self.tmp}/etc/{name}.json",
                "home": f"{self.tmp}/state/{name}",
                "labels": [f"label-{name}"],
            }
            for name in MINE
        ]
        given = {
            "forgejo_ci_runner_part": "guest",
            "forgejo_ci_runner_state": "absent",
            "forgejo_ci_runner_runners": runners,
            "forgejo_ci_runner_server_url": "http://192.0.2.65:13300/",
            "forgejo_ci_runner_binary_path": f"{self.tmp}/state/forgejo-runner",
            "forgejo_ci_runner_user": "no-such-runner",
            "forgejo_ci_runner_group": "no-such-runner",
            "forgejo_ci_runner_forgejo_host": "server",
            "forgejo_ci_runner_forgejo_url": self.url,
            "forgejo_ci_runner_admin_cli": [f"{self.tmp}/bin/forgejo"],
            "forgejo_ci_runner_admin_user": "ci-admin",
            "forgejo_ci_runner_admin_email": "ci@example.invalid",
            **settings,
        }
        programs = (self.tmp / "bin", HOSTPART, Path(sys.executable).parent, os.environ["PATH"])
        path = os.pathsep.join(str(folder) for folder in programs)
        env = {
            **os.environ,
            "PATH": path,
            "ANSIBLE_ROLES_PATH": str(self.tmp / "roles"),
            "ANSIBLE_BECOME_EXE": str(self.tmp / "bin/sudo"),
            "ANSIBLE_NOCOLOR": "1",
            "ANSIBLE_PIPELINING": "1",
            "FAKE_STATE": str(self.tmp),
            "FAKE_PASSWORD": str(self.api.password),
        }
        command = shutil.which("ansible-playbook", path=path)
        assert command, "ansible-playbook is not on PATH (install the project venv); this test never skips"
        argv = [command, "-i", str(self.tmp / "hosts.yml"), "-e", json.dumps(given), str(self.tmp / "play.yml")]
        done = subprocess.run(argv, cwd=self.tmp, env=env, capture_output=True, text=True, check=False, timeout=300)
        return done.returncode, " ".join((done.stdout + done.stderr).split())


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    api = type("Handler", (SignedForgejo,), {"runners": [], "calls": [], "password": tmp_path / "password"})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        made = World(tmp_path, f"http://127.0.0.1:{server.server_address[1]}", api)
        made.register(OTHERS[0], *MINE, OTHERS[1])
        yield made
    finally:
        server.shutdown()
        server.server_close()


def test_a_healthy_guest_is_cleared_and_its_runners_leave_forgejo(world: World) -> None:
    code, out = world.run(reachable=True)
    assert code == 0, out[-3000:]
    assert world.left() == list(OTHERS) and world.files() == []


def test_a_guest_that_does_not_answer_stops_the_ordinary_removal(world: World) -> None:
    code, out = world.run(reachable=False)
    assert code != 0 and "unreachable=1" in out, out[-3000:]
    assert world.api.calls == []


def test_the_registrations_go_without_the_guest(world: World) -> None:
    before = world.files()
    code, out = world.run(reachable=False, forgejo_ci_runner_registrations_only=True)
    assert code == 0 and "unreachable=0" in out, out[-3000:]
    assert "Accept: the session password is refused" in out  # the administrator session is closed again
    assert world.left() == list(OTHERS) and world.api.calls == ["DELETE 2", "DELETE 3"]
    assert world.files() == before
    # Again, with nothing left to take out: nothing changes.
    code, out = world.run(reachable=False, forgejo_ci_runner_registrations_only=True)
    assert code == 0 and "changed=0" in out, out[-3000:]
    assert world.api.calls == ["DELETE 2", "DELETE 3"]


def test_a_guest_that_is_broken_inside_stops_and_the_registrations_still_go(world: World) -> None:
    world.program("systemctl", BROKEN)
    code, out = world.run(reachable=True)
    assert code != 0 and "Read-only file system" in out, out[-3000:]
    assert world.left() == [OTHERS[0], *MINE, OTHERS[1]]
    code, out = world.run(reachable=True, forgejo_ci_runner_registrations_only=True)
    assert code == 0, out[-3000:]
    assert world.left() == list(OTHERS)


def test_two_registrations_of_one_name_stop_it_before_the_first_removal(world: World) -> None:
    world.register(MINE[1], OTHERS[0])  # a second one of another guest's runner is not its business
    code, out = world.run(reachable=False, forgejo_ci_runner_registrations_only=True)
    assert code != 0, out[-3000:]
    assert f"more than one registration of {MINE[1]}. One of them" in out, out[-3000:]
    assert world.api.calls == []


@pytest.mark.parametrize("wrong", [{"forgejo_ci_runner_state": "present"}, {"forgejo_ci_runner_part": "host"}])
def test_it_only_ever_takes_runners_out(world: World, wrong: dict[str, str]) -> None:
    code, out = world.run(reachable=False, forgejo_ci_runner_registrations_only=True, **wrong)
    assert code != 0 and "forgejo_ci_runner_registrations_only takes runners out of Forgejo" in out, out[-3000:]
    assert world.api.calls == []
