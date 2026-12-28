# SPDX-FileCopyrightText: Copyright © 2026, Cook's Code, Inc.
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The office filled from a Paperclip, against a stand-in Paperclip in this process."""

import json
import os
import runpy
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

ROLE = Path(__file__).resolve().parents[1] / "roles/cubicle"
READER = runpy.run_path(str(ROLE / "files/paperclip_reader.py"))
ACCOUNT = runpy.run_path(str(ROLE / "files/paperclip_account.py"))
RELAY = runpy.run_path(str(ROLE / "files/status_relay.py"))
RENDERER = runpy.run_path(str(ROLE / "files/status_server.py"))
SECRET = "NOT-FOR-THE-OFFICE"
AGENTS = [
    {
        "id": "11111111-aaaa",
        "name": "Ada <Lead>",
        "role": "cto",
        "status": "idle",
        "adapterConfig": {"apiKey": SECRET},
        "title": SECRET,
    },
    {"id": "22222222-bbbb", "name": "Bo", "role": "researcher", "status": "paused"},
    {"id": "33333333-cccc", "name": "Gone", "role": "ceo", "status": "terminated"},
]
RUNS = [
    {
        "agentId": "11111111-aaaa",
        "status": "succeeded",
        "createdAt": "2026-01-02",
        "stdoutExcerpt": SECRET,
    },
    {"agentId": "11111111-aaaa", "status": "running", "createdAt": "2026-01-01"},
]


class Fake(HTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        self.status = 200
        self.users = {"owner@example.com": "owner-password"}
        self.members: dict[str, dict[str, Any]] = {}
        self.keys: dict[str, str] = {}
        self.writes: list[str] = []


class Handler(BaseHTTPRequestHandler):
    server: Fake

    def log_message(self, message_format: str, *args: Any) -> None:
        return

    def answer(self, status: int, value: Any, cookie: str = "") -> None:
        body = json.dumps(value).encode()
        self.send_response(status)
        if cookie:
            self.send_header("Set-Cookie", f"session={cookie}; Path=/")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def who(self) -> str:
        key = self.headers.get("Authorization", "").removeprefix("Bearer ")
        if key:
            return self.server.keys.get(key, "")
        return self.headers.get("Cookie", "").removeprefix("session=").strip('"')

    def do_GET(self) -> None:
        me, fake = self.who(), self.server
        if self.path == "/api/health":
            self.answer(fake.status, {})
        elif fake.status != 200 or not me:
            self.answer(fake.status if fake.status != 200 else 401, {})
        elif self.path == "/api/companies":
            member = me.startswith("owner") or me in fake.members
            one = [{"id": "c1", "name": "Example Co.", "description": SECRET}]
            self.answer(200, one if member else [])
        elif self.path == "/api/companies/c1/agents":
            self.answer(200, AGENTS)
        elif self.path.startswith("/api/companies/c1/heartbeat-runs"):
            self.answer(200, RUNS)
        elif self.path == "/api/companies/c1/members":
            self.answer(200, {"members": list(fake.members.values())})
        elif self.path == "/api/board-api-keys":
            self.answer(200, [{"id": k} for k, v in fake.keys.items() if v == me])
        else:
            self.answer(404, {})

    def do_DELETE(self) -> None:
        self.server.keys.pop(self.path.rsplit("/", 1)[1], None)
        self.answer(200, {})

    def do_POST(self) -> None:
        fake, me = self.server, self.who()
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"] or 0)))
        fake.writes.append(self.path)
        if self.path == "/api/auth/sign-up/email":
            new = body["email"] not in fake.users
            if new:
                fake.users[body["email"]] = body["password"]
            self.answer(200 if new else 422, {}, body["email"] if new else "")
        elif self.path == "/api/auth/sign-in/email":
            good = fake.users.get(body["email"]) == body["password"]
            self.answer(200 if good else 401, {}, body["email"] if good else "")
        elif self.path == "/api/companies/c1/invites":
            assert me.startswith("owner") and body["humanRole"] == "viewer"
            self.answer(201, {"token": "invite"})
        elif self.path == "/api/invites/invite/accept":
            self.answer(202, {"id": me, "status": "pending_approval"})
        elif self.path.endswith("/approve"):
            email = self.path.split("/")[-2]
            fake.members[email] = {
                "id": email,
                "status": "active",
                "membershipRole": "viewer",
                "user": {"email": email},
            }
            self.answer(200, {})
        elif self.path.endswith("/archive"):
            fake.members.pop(self.path.split("/")[-2])
            self.answer(200, {})
        elif self.path == "/api/board-api-keys":
            key = f"key{len(fake.keys)}"
            fake.keys[key] = me
            self.answer(201, {"token": key})
        else:
            self.answer(200, {})


@pytest.fixture
def paperclip() -> Iterator[Fake]:
    server = Fake()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def settings(paperclip: Fake, tmp_path: Path, state: str) -> dict[str, Any]:
    return {
        "state": state,
        "url": paperclip.url,
        "owner_email": "owner@example.com",
        "owner_password": "owner-password",
        "reader_email": "office@example.com",
        "reader_password": "reader-password",
        "key_file": str(tmp_path / "key"),
        "company": "",
    }


def office(folder: Path, now: int) -> dict[str, Any]:
    registry = json.loads((folder / "registry.json").read_text())
    observations = json.loads((folder / "observations.json").read_text())
    feed = RENDERER["build_feed"](registry, observations, now)
    assert isinstance(feed, dict)
    return feed


def test_account_is_made_once_and_taken_away(paperclip: Fake, tmp_path: Path) -> None:
    present = settings(paperclip, tmp_path, "present")
    assert ACCOUNT["give"](present) == ["account", "membership", "key"]
    assert (tmp_path / "key").stat().st_mode & 0o777 == 0o600
    writes = len(paperclip.writes)
    assert ACCOUNT["give"](present) == []
    assert len(paperclip.writes) == writes
    assert ACCOUNT["take"](present) == ["key", "membership"]
    assert paperclip.keys == {} and paperclip.members == {}
    assert not (tmp_path / "key").exists()
    assert ACCOUNT["take"](present) == []
    # Present again: the same account, a new membership and key.
    assert ACCOUNT["give"](present) == ["membership", "key"]


def test_an_account_with_another_password_is_named(
    paperclip: Fake, tmp_path: Path
) -> None:
    paperclip.users["office@example.com"] = "another"
    with pytest.raises(SystemExit, match="does not know its password"):
        ACCOUNT["give"](settings(paperclip, tmp_path, "present"))


def test_the_password_stays_when_the_access_goes() -> None:
    steps = (ROLE / "tasks/state/stop_paperclip.yml").read_text()
    removed = steps[steps.index("Remove the reader and its units") :]
    assert "paperclip_password" not in removed


def test_a_silent_paperclip_is_noticed() -> None:
    assert ACCOUNT["answers"]("http://127.0.0.1:1") is False


def test_account_that_is_more_than_a_viewer_is_refused(
    paperclip: Fake, tmp_path: Path
) -> None:
    paperclip.users["office@example.com"] = "reader-password"
    paperclip.members["office@example.com"] = {
        "status": "active",
        "membershipRole": "operator",
        "user": {"email": "office@example.com"},
    }
    with pytest.raises(SystemExit, match="more than a viewer"):
        ACCOUNT["give"](settings(paperclip, tmp_path, "present"))
    assert paperclip.keys == {}


def test_only_name_department_and_state_are_written(
    paperclip: Fake, tmp_path: Path
) -> None:
    paperclip.keys["k"] = "owner@example.com"
    assert READER["run"](paperclip.url, tmp_path, "k", 100) == ""
    written = "".join(path.read_text() for path in tmp_path.iterdir())
    for unwanted in (SECRET, "11111111", "cto", "researcher", "Gone", "2026-01"):
        assert unwanted not in written
    registry = json.loads((tmp_path / "registry.json").read_text())
    assert set(registry) == {"company", "agents"}
    assert sorted(registry["agents"].values(), key=lambda one: one["name"]) == [
        {"name": "Ada Lead", "role": "engineering"},
        {"name": "Bo", "role": "operations"},
    ]
    observations = json.loads((tmp_path / "observations.json").read_text())
    assert all(set(one) == {"state", "observed_at"} for one in observations.values())
    assert {a["name"]: a["status"] for a in office(tmp_path, 100)["agents"]} == {
        "Ada Lead": "running",
        "Bo": "paused",
    }
    assert all(path.stat().st_mode & 0o777 == 0o600 for path in tmp_path.iterdir())


@pytest.mark.parametrize(
    "status, words",
    [(401, "Paperclip refused the key"), (500, "Paperclip cannot be reached")],
)
def test_trouble_is_said_and_no_old_state_is_shown(
    paperclip: Fake, tmp_path: Path, status: int, words: str
) -> None:
    paperclip.keys["k"] = "owner@example.com"
    READER["run"](paperclip.url, tmp_path, "k", 100)
    paperclip.status = status
    assert READER["run"](paperclip.url, tmp_path, "k", 101) == words
    feed = office(tmp_path, 101)
    assert feed["company"] == words
    assert [a["status"] for a in feed["agents"]] == ["paused", "paused"]


def test_nothing_listening(tmp_path: Path) -> None:
    trouble = READER["run"]("http://127.0.0.1:1", tmp_path, "k", 100)
    assert trouble == "Paperclip cannot be reached"
    assert office(tmp_path, 100)["agents"] == []


def test_relay_copies_a_registry_only_when_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, destination = tmp_path / "source", tmp_path / "destination"
    source.mkdir(mode=0o700)
    destination.mkdir(mode=0o755)
    destination.chmod(0o755)
    original = RELAY["directory"]
    monkeypatch.setitem(
        RELAY["relay"].__globals__,
        "directory",
        lambda path, uid, mode, *, trusted_parents: original(
            path, uid, mode, trusted_parents=False
        ),
    )
    old = {"company": "Old", "agents": {}}
    (destination / "registry.json").write_text(json.dumps(old))
    (destination / "registry.json").chmod(0o644)
    paths = RELAY["RelayPaths"](source, destination, os.getuid(), os.getuid(), True)
    new = {"company": "New", "agents": {"a1": {"name": "Ada", "role": "security"}}}
    READER["publish"](source, "registry.json", new)
    READER["publish"](
        source,
        "observations.json",
        {"a1": {"state": "running", "observed_at": 100}},
    )
    assert RELAY["relay"](paths, 100) == 1
    assert json.loads((destination / "registry.json").read_text()) == new
    READER["publish"](source, "registry.json", new | {"task": SECRET})
    RELAY["relay"](paths, 100)
    assert json.loads((destination / "registry.json").read_text()) == new


def test_off_by_default() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
    assert not any(key.endswith("_approved") and "paperclip" in key for key in defaults)
    assert defaults["cubicle_paperclip_state"] == "absent"
    unit = (ROLE / "templates/paperclip-reader.service.j2").read_text()
    assert "User={{ cubicle_paperclip_reader.user }}" in unit
    assert "LoadCredential=key:{{ cubicle_file.paperclip_key }}" in unit
