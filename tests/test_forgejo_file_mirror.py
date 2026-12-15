# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The forgejo role's organizations and file_mirror helpers against a small stand-in Forgejo.

The stand-in answers the API calls the helpers make (users, organizations, teams, generic packages) and serves a
download, so the real code paths run: settings applied once and then left alone, a URL file and a local file
uploaded and read back, a wrong SHA-256 refused before anything is uploaded, a stored version never overwritten,
and a restricted reader that can see the packages only through its team.
"""

import base64
import hashlib
import http.server
import importlib.util
import json
import os
import re
import stat
import threading
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / "roles/forgejo/files"
ADMIN = ("site-admin", "admin-password")
PAYLOAD = b"x" * 70000 + b"mirror"
PAYLOAD_SHA = hashlib.sha256(PAYLOAD).hexdigest()


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, FILES / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ORGS = load("organizations")
MIRROR = load("file_mirror")


class Stand(http.server.BaseHTTPRequestHandler):
    state: dict[str, Any]

    def log_message(self, *args: Any) -> None:
        return

    def user(self) -> str | None:
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return None
        name, _, password = base64.b64decode(header[6:]).decode().partition(":")
        known = self.state["users"].get(name)
        return name if known and known["password"] == password else None

    def reply(self, status: int, body: Any = None) -> None:
        raw = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def body(self) -> bytes:
        return self.rfile.read(int(self.headers.get("Content-Length", "0")))

    def can_read(self, who: str, owner: str) -> bool:
        if self.state["users"][who]["admin"]:
            return True
        return any(
            who in team["members"]
            for team in self.state["orgs"].get(owner, {}).get("teams", [])
        )

    def do_GET(self) -> None:  # noqa: PLR0911 - one branch per stand-in route
        if self.path.startswith("/download/"):
            data = self.state["downloads"].get(self.path)
            self.send_response(200 if data else 404)
            self.send_header("Content-Length", str(len(data or b"")))
            self.end_headers()
            self.wfile.write(data or b"")
            return
        who = self.user()
        if who is None:
            return self.reply(401)
        users, orgs = self.state["users"], self.state["orgs"]
        if self.path == "/api/v1/user":
            info = users[who]
            return self.reply(
                200,
                {
                    "login": who,
                    "is_admin": info["admin"],
                    "restricted": info["restricted"],
                },
            )
        if m := re.fullmatch(r"/api/v1/users/([^/]+)", self.path):
            return self.reply(200 if m[1] in users else 404, {"login": m[1]})
        if m := re.fullmatch(r"/api/v1/orgs/([^/?]+)", self.path):
            return (
                self.reply(200, orgs[m[1]]["info"]) if m[1] in orgs else self.reply(404)
            )
        if m := re.fullmatch(r"/api/v1/orgs/([^/]+)/teams\?limit=50", self.path):
            return self.reply(
                200,
                [
                    {k: v for k, v in t.items() if k != "members"}
                    for t in orgs[m[1]]["teams"]
                ],
            )
        if m := re.fullmatch(r"/api/v1/teams/(\d+)/members/([^/]+)", self.path):
            team = self.team(int(m[1]))
            return self.reply(200 if m[2] in team["members"] else 404)
        if m := re.fullmatch(
            r"/api/v1/packages/([^/]+)/generic/([^/]+)/([^/]+)/files", self.path
        ):
            if not self.can_read(who, m[1]):
                return self.reply(404)
            files = self.state["packages"].get((m[1], m[2], m[3]))
            if files is None:
                return self.reply(404)
            return self.reply(200, [{"name": n, "sha256": s} for n, s in files.items()])
        return self.reply(404)

    def team(self, team_id: int) -> dict[str, Any]:
        return next(
            t
            for org in self.state["orgs"].values()
            for t in org["teams"]
            if t["id"] == team_id
        )

    def do_POST(self) -> None:
        who = self.user()
        if who is None or not self.state["users"][who]["admin"]:
            return self.reply(403)
        payload = json.loads(self.body())
        if self.path == "/api/v1/admin/users":
            self.state["users"][payload["username"]] = {
                "password": payload["password"],
                "admin": payload["admin"],
                "restricted": payload["restricted"],
            }
            return self.reply(201, {"login": payload["username"]})
        if m := re.fullmatch(r"/api/v1/orgs/([^/]+)/teams", self.path):
            self.state["next_team"] += 1
            team = {
                "id": self.state["next_team"],
                "name": payload["name"],
                "permission": payload["permission"],
                "units_map": payload["units_map"],
                "members": [],
            }
            self.state["orgs"][m[1]]["teams"].append(team)
            return self.reply(201, {k: v for k, v in team.items() if k != "members"})
        return self.reply(404)

    def do_PATCH(self) -> None:
        who = self.user()
        m = re.fullmatch(r"/api/v1/orgs/([^/]+)", self.path)
        if who is None or not self.state["users"][who]["admin"] or not m:
            return self.reply(403)
        self.state["orgs"][m[1]]["info"].update(json.loads(self.body()))
        self.state["patches"] += 1
        return self.reply(200, self.state["orgs"][m[1]]["info"])

    def do_PUT(self) -> None:
        who = self.user()
        if who is None or not self.state["users"][who]["admin"]:
            return self.reply(403)
        if m := re.fullmatch(r"/api/v1/teams/(\d+)/members/([^/]+)", self.path):
            self.team(int(m[1]))["members"].append(m[2])
            return self.reply(204)
        if m := re.fullmatch(
            r"/api/packages/([^/]+)/generic/([^/]+)/([^/]+)/([^/]+)", self.path
        ):
            data = self.body()
            files = self.state["packages"].setdefault((m[1], m[2], m[3]), {})
            if m[4] in files:
                return self.reply(409)
            files[m[4]] = hashlib.sha256(data).hexdigest()
            self.state["uploads"] += 1
            return self.reply(201)
        return self.reply(404)


@pytest.fixture
def forgejo() -> Any:
    state = {
        "users": {ADMIN[0]: {"password": ADMIN[1], "admin": True, "restricted": False}},
        "orgs": {
            "example": {
                "info": {
                    "username": "example",
                    "visibility": "private",
                    "description": "",
                },
                "teams": [],
            }
        },
        "packages": {},
        "downloads": {"/download/tool.iso": PAYLOAD},
        "next_team": 0,
        "patches": 0,
        "uploads": 0,
    }
    handler = type("Handler", (Stand,), {"state": state})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1], state
    finally:
        server.shutdown()
        server.server_close()


def base(port: int) -> dict[str, Any]:
    return {"port": port, "admin_username": ADMIN[0], "admin_password": ADMIN[1]}


def test_organization_settings_are_applied_once(forgejo: Any) -> None:
    port, state = forgejo
    config = {
        **base(port),
        "organizations": [{"name": "example", "visibility": "public"}],
    }
    first = ORGS.apply(config)
    assert first["changed"] and first["organizations"][0]["fields"] == ["visibility"]
    assert state["orgs"]["example"]["info"]["visibility"] == "public"
    assert ORGS.apply(config)["changed"] is False
    assert state["patches"] == 1


def test_organizations_are_never_created_and_settings_are_checked(forgejo: Any) -> None:
    port, _ = forgejo
    with pytest.raises(ValueError, match="does not exist"):
        ORGS.apply(
            {
                **base(port),
                "organizations": [{"name": "missing", "visibility": "public"}],
            }
        )
    with pytest.raises(ValueError, match="visibility"):
        ORGS.apply(
            {
                **base(port),
                "organizations": [{"name": "example", "visibility": "everyone"}],
            }
        )
    with pytest.raises(ValueError, match="unknown settings"):
        ORGS.apply({**base(port), "organizations": [{"name": "example", "owner": "x"}]})


def mirror_config(
    port: int, tmp_path: Path, mirrors: list[dict[str, Any]]
) -> dict[str, Any]:
    MIRROR.OWNER_UID = os.getuid()
    return {
        **base(port),
        "reader": {
            "username": "mirror-reader",
            "email": "r@localhost.invalid",
            "credential": str(tmp_path / "password"),
            "team": "mirror-readers",
        },
        "work_dir": str(tmp_path / "work"),
        "timeout": 30,
        "mirrors": mirrors,
    }


def url_entry(port: int, sha: str = PAYLOAD_SHA) -> dict[str, Any]:
    return {
        "owner": "example",
        "package": "tool",
        "version": "1.0",
        "file": "tool.iso",
        "sha256": sha,
        "url": f"http://127.0.0.1:{port}/download/tool.iso",
    }


def test_files_are_uploaded_read_back_and_left_alone(
    forgejo: Any, tmp_path: Path
) -> None:
    port, state = forgejo
    local = tmp_path / "local.iso"
    local.write_bytes(b"local-file")
    entries = [
        url_entry(port),
        {
            "owner": "example",
            "package": "media",
            "version": "2",
            "file": "local.iso",
            "sha256": hashlib.sha256(b"local-file").hexdigest(),
            "source": str(local),
        },
    ]
    config = mirror_config(port, tmp_path, entries)
    first = MIRROR.mirror(config)
    assert first["changed"] and first["reader_changed"]
    assert [item["uploaded"] for item in first["files"]] == [True, True]
    assert state["packages"][("example", "tool", "1.0")] == {"tool.iso": PAYLOAD_SHA}
    assert not list(
        (tmp_path / "work").iterdir()
    ), "url downloads are removed after the upload"
    assert local.exists(), "a local source is never removed"
    again = MIRROR.mirror(config)
    assert again["changed"] is False and state["uploads"] == 2


def test_the_reader_is_restricted_and_reads_through_its_team(
    forgejo: Any, tmp_path: Path
) -> None:
    port, state = forgejo
    MIRROR.mirror(mirror_config(port, tmp_path, [url_entry(port)]))
    reader = state["users"]["mirror-reader"]
    assert reader["restricted"] and not reader["admin"]
    credential = tmp_path / "password"
    assert stat.S_IMODE(credential.stat().st_mode) == 0o600
    assert credential.read_text() == reader["password"]
    (team,) = state["orgs"]["example"]["teams"]
    assert team["units_map"] == {"repo.packages": "read"} and team["members"] == [
        "mirror-reader"
    ]


def test_a_wrong_download_is_refused_before_any_upload(
    forgejo: Any, tmp_path: Path
) -> None:
    port, state = forgejo
    with pytest.raises(ValueError, match="does not match the pinned sha256"):
        MIRROR.mirror(mirror_config(port, tmp_path, [url_entry(port, "0" * 64)]))
    assert state["uploads"] == 0
    assert not list((tmp_path / "work").iterdir())


def test_a_stored_version_is_never_overwritten(forgejo: Any, tmp_path: Path) -> None:
    port, state = forgejo
    state["packages"][("example", "tool", "1.0")] = {"tool.iso": "f" * 64}
    with pytest.raises(ValueError, match="never overwritten"):
        MIRROR.mirror(mirror_config(port, tmp_path, [url_entry(port)]))
    assert state["uploads"] == 0


def test_entries_are_checked(forgejo: Any, tmp_path: Path) -> None:
    port, _ = forgejo
    both = {**url_entry(port), "source": "/tmp/x"}
    with pytest.raises(ValueError, match="exactly one of url and source"):
        MIRROR.mirror(mirror_config(port, tmp_path, [both]))
    relative = {k: v for k, v in url_entry(port).items() if k != "url"} | {
        "source": "x.iso"
    }
    with pytest.raises(ValueError, match="absolute"):
        MIRROR.mirror(mirror_config(port, tmp_path, [relative]))
    with pytest.raises(ValueError, match="exist"):
        MIRROR.mirror(
            mirror_config(port, tmp_path, [{**url_entry(port), "owner": "nobody"}])
        )
