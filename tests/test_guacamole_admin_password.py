# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The standard administrator password never opens Guacamole to other machines, and the role puts another in its place.

The machines are those of test_guacamole_lifecycle.py. Beside each a small web server answers as Guacamole's own
interface does (guacamole-client 1.6.0: TokenRESTService, UserResource, APIError). It keeps a password for each database
that the Docker stand-in made, wants Duo when the running stack has it, and writes down where the stack could be reached
whenever it accepted the standard password. The role runs twice, for five machines at once (MACHINES), and every test
looks at what one of them went through.
"""

import json
import re
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import pytest

import test_guacamole_lifecycle as lifecycle
from test_guacamole_lifecycle import BYSTANDER, PROXY, STACK, WITH_PROXY, Host, failures

host, installed = lifecycle.host, lifecycle.installed
STANDARD, OWN = "guacadmin", "made up for this test"
SIGN_IN, CHANGE = "/guacamole/api/tokens", "/guacamole/api/session/data/postgresql/users/guacadmin/password"
NETWORK = {**PROXY, "guacamole_proxy_bind_ip": "0.0.0.0"}
DUO = {
    "guacamole_duo_enabled": True,
    "guacamole_duo": {
        "api_hostname": "api.example.com",
        "client_id": "DIEXAMPLE",
        "redirect_uri": "https://a.example",
    },
    "guacamole_duo_client_secret": "s" * 40,
}
MACHINES = {
    "repeat": {**NETWORK, **DUO},  # Duo does not answer in the second run
    "came-back": {**NETWORK, **DUO},  # before the second run somebody restores the standard password
    "new-database": {"guacamole_bind_ip": "0.0.0.0"},  # another volume is in its place before the second run
    "failing": NETWORK,  # in the first run the password is not set, although Guacamole says so
    "by-hand": {"guacamole_proxy_bind_ip": "0.0.0.0"},  # the proxy is off; somebody set a password of his own
}
SET = "Set the administrator's password"
REMEMBER = "Remember the database whose administrator does not have the standard password"
TOLD = "Guacamole's administrator guacadmin does not have the standard password, but guacamole_admin_password was not"


class Guacamole(ThreadingHTTPServer):
    """What Guacamole answers on one machine, and what happened there."""

    def __init__(self, folder: Path) -> None:
        super().__init__(("127.0.0.1", 0), Answer)
        folder.mkdir()
        self.host = Host(folder, {})
        self.passwords: dict[int, str] = {}
        self.standard_accepted: list[list[str]] = []
        self.failing = self.no_duo = False
        self.changed: list[set[str]] = []  # the steps that changed something, for each run
        self.said: list[str] = []  # what the step that failed said, for each run
        self.told: list[bool] = []  # that Guacamole did not accept the setting's password, for each run
        here = f"127.0.0.1:{self.server_port}:8080"
        self.closed = {"services": STACK, "ports": [here], "duo": False}
        self.opened = {"services": WITH_PROXY, "ports": [here, "0.0.0.0:443:443"], "duo": False}
        self.opened_with_duo = {**self.opened, "duo": True}

    @property
    def password(self) -> str:
        """The administrator's password in the database that runs now."""
        return self.passwords.get(self.host.docker()["made"], STANDARD)

    @password.setter
    def password(self, value: str) -> None:
        self.passwords[self.host.docker()["made"]] = value

    @property
    def starts(self) -> list[dict[str, Any]]:
        return self.host.docker()["starts"]


class Answer(BaseHTTPRequestHandler):
    server: Guacamole

    def log_message(self, *_arguments: Any) -> None:
        """Nothing on the tests' output."""

    def answer(self, status: int, **body: Any) -> None:
        text = b"" if status == 204 else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(text)))
        self.end_headers()
        self.wfile.write(text)

    def body(self) -> str:
        return self.rfile.read(int(self.headers["Content-Length"])).decode()

    def do_GET(self) -> None:
        self.answer(200 if self.path == "/guacamole/" else 404)

    def do_POST(self) -> None:
        guacamole, form = self.server, {name: values[0] for name, values in parse_qs(self.body()).items()}
        if self.path != SIGN_IN or form != {"username": "guacadmin", "password": guacamole.password}:
            self.answer(403, type="INVALID_CREDENTIALS")
            return
        if guacamole.password == STANDARD:
            guacamole.standard_accepted.append(guacamole.starts[-1]["ports"])
        if guacamole.starts[-1]["duo"] and guacamole.no_duo:
            self.answer(500, type="INTERNAL_ERROR")
        elif guacamole.starts[-1]["duo"]:
            self.answer(403, type="INSUFFICIENT_CREDENTIALS")
        else:
            self.answer(200, authToken="a token", dataSource="postgresql")

    def do_PUT(self) -> None:
        guacamole, change = self.server, json.loads(self.body())
        right = (CHANGE, "a token", guacamole.password)
        if (self.path, self.headers["Guacamole-Token"], change["oldPassword"]) != right:
            self.answer(403, type="PERMISSION_DENIED")
            return
        if not guacamole.failing:
            guacamole.password = change["newPassword"]
        self.answer(204)


def run(machines: dict[str, Guacamole]) -> str:
    """The role once on all machines; each keeps what it changed and what it said when it failed."""
    first = next(iter(machines.values())).host
    each = {
        name: one.host.as_machine(guacamole_port=one.server_port, guacamole_admin_password=OWN, **MACHINES[name])
        for name, one in machines.items()
    }
    output = first.run("present", "-vvv", fails=True, each=each)
    said = failures(output)
    steps = [(step.split("]")[0].split(" : ")[-1], step) for step in output.split("\nTASK [")[1:]]
    for name, one in machines.items():
        one.changed.append({title for title, step in steps if re.search(rf"^changed: \[{name}\]", step, re.MULTILINE)})
        one.said.append(said.get(name, ""))
        one.told.append(any(re.search(rf"^ok: \[{name}\]", step, re.MULTILINE) and TOLD in step for _, step in steps))
    return output


@pytest.fixture(scope="module")
def machines(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Guacamole]]:
    folder = tmp_path_factory.mktemp("guacamole")
    machines = {name: Guacamole(folder / name) for name in MACHINES}
    for one in machines.values():
        threading.Thread(target=one.serve_forever, daemon=True).start()
    machines["by-hand"].passwords[1] = "somebody's own password"
    machines["failing"].failing = True
    outputs = run(machines)

    machines["failing"].failing = False
    machines["repeat"].no_duo = True
    machines["came-back"].password = STANDARD
    machines["new-database"].host.change_docker(running=[], made=2)
    outputs += run(machines)
    assert OWN not in outputs and "a token" not in outputs
    yield machines
    for one in machines.values():
        assert one.host.docker()["projects"]["another-stack"] == BYSTANDER
        one.shutdown()
        one.server_close()


def knows_the_database(guacamole: Guacamole) -> bool:
    return (guacamole.host.base / "admin-password-set").exists()


def test_a_new_database_answers_its_own_host_alone_until_the_password_is_set(machines: dict[str, Guacamole]) -> None:
    """Without Duo too, because a password alone lets nobody in there, not even the role. The next run finds the password
    in place and changes nothing of it. When Duo does not answer it cannot check that, says so and goes on."""
    one = machines["repeat"]
    assert one.starts == [one.closed, one.opened_with_duo, one.opened_with_duo]
    assert one.password == OWN
    assert one.standard_accepted == [one.closed["ports"]]
    assert {SET, REMEMBER} <= one.changed[0]
    assert not {SET, REMEMBER} & one.changed[1]
    assert one.said == ["", ""]
    assert one.told == [False, True]
    assert (one.host.base / "admin-password-set").read_text() == "the time of database 1\n"
    assert (one.host.base / "admin-password-set").stat().st_mode & 0o777 == 0o600


def test_another_database_starts_closed_again(machines: dict[str, Guacamole]) -> None:
    one = machines["new-database"]
    opened = {**one.closed, "ports": [f"0.0.0.0:{one.server_port}:8080"]}
    assert one.starts == [one.closed, opened, one.closed, opened]
    assert one.password == OWN
    assert one.told == [False, False]
    assert one.standard_accepted == [one.closed["ports"], one.closed["ports"]]
    assert (one.host.base / "admin-password-set").read_text() == "the time of database 2\n"


def test_a_password_that_cannot_be_set_leaves_the_stack_closed(machines: dict[str, Guacamole]) -> None:
    """And the next run begins there again."""
    one = machines["failing"]
    assert one.said[0].startswith("Guacamole's administrator guacadmin may still have the standard password: ")
    assert "HTTP 200, the change with 204, the sign-in with guacamole_admin_password with HTTP 403." in one.said[0]
    assert "Guacamole answers this host alone now." in one.said[0]
    assert one.said[1] == ""
    assert one.starts == [one.closed, one.closed, one.opened]
    assert one.standard_accepted == [one.closed["ports"], one.closed["ports"]]
    assert one.password == OWN


def test_a_standard_password_that_came_back_is_found(machines: dict[str, Guacamole]) -> None:
    """Somebody restored an old copy into the same database. With Duo on the role cannot sign in to change it: it says so
    and forgets the database, so its next run starts closed."""
    one = machines["came-back"]
    assert one.starts == [one.closed, one.opened_with_duo, one.opened_with_duo]
    assert one.said[0] == ""
    assert "HTTP 403, the change with nothing (not tried)" in one.said[1]
    assert "alone now" not in one.said[1]
    assert not knows_the_database(one)


def test_a_password_that_somebody_set_by_hand_stays(machines: dict[str, Guacamole]) -> None:
    """The run says so and goes on. Nobody else reaches this Guacamole, so one start is enough."""
    one = machines["by-hand"]
    assert one.starts == [one.closed, one.closed]
    assert one.password == "somebody's own password"
    assert one.said == ["", ""]
    assert one.told == [True, True]
    assert not any(SET in changed for changed in one.changed)
    assert knows_the_database(one)


OPEN = {
    "web": {"guacamole_bind_ip": "192.0.2.7"},
    "every-address": {"guacamole_bind_ip": ""},
    "looks-like-loopback": {"guacamole_bind_ip": "2001:db8::1"},
    "proxy": {**NETWORK, "guacamole_bind_ip": "[::1]"},
    "both": {**NETWORK, "guacamole_bind_ip": "0.0.0.0"},
}


def test_no_password_and_other_machines_stops_before_anything_is_done(host: Host) -> None:
    refused = {**OPEN, "short": {**NETWORK, "guacamole_admin_password": "fifteen letters"}}
    said = failures(host.run("present", fails=True, each=refused))
    assert sorted(said) == sorted(refused)
    names = {"proxy": "guacamole_proxy_bind_ip", "both": "guacamole_bind_ip and guacamole_proxy_bind_ip"}
    for name in OPEN:
        assert said[name] == (
            "Set guacamole_admin_password to at least 16 characters (keep it in the Vault), or set "
            f"{names.get(name, 'guacamole_bind_ip')} to 127.0.0.1: other machines would reach Guacamole there while its "
            "administrator guacadmin still has the standard password."
        )
    assert said["short"].startswith("guacamole_admin_password is too short. Set it to at least 16 characters")
    assert not host.base.exists()
    assert host.docker()["starts"] == []
