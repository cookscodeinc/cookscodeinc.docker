# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The forgejo role's package_reader helper against the stand-in Forgejo.

One restricted account per client, in the read-only packages team of exactly the listed organizations, with its
password in a root-only file; a repeat changes nothing; access to an organization no longer listed is withdrawn; an
absent client is deleted with its file; the mirror's own reader and the administrator are never touched; no password
appears in the output.
"""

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
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/forgejo"


def load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


STAND = load(ROOT / "tests/test_forgejo_file_mirror.py", "stand_in_forgejo_for_readers")
READERS = load(ROLE / "files/package_reader.py", "package_reader")
ADMIN = STAND.ADMIN


class ReaderStand(STAND.Stand):
    """The stand-in Forgejo plus the routes the package readers need."""

    def do_GET(self) -> None:
        who = self.user()
        if m := re.fullmatch(r"/api/v1/admin/orgs\?limit=(\d+)&page=(\d+)", self.path):
            if who is None or not self.state["users"][who]["admin"]:
                return self.reply(403)
            names = sorted(self.state["orgs"])
            size, page = int(m[1]), int(m[2])
            return self.reply(200, [{"username": name} for name in names[(page - 1) * size : page * size]])
        if m := re.fullmatch(r"/api/v1/packages/([^/?]+)\?limit=1", self.path):
            self.state["package_reads"].append((who, m[1]))
            return self.reply(200, []) if who is not None and self.can_read(who, m[1]) else self.reply(404)
        if m := re.fullmatch(r"/api/v1/repos/([^/]+/[^/]+)/collaborators/([^/]+)(/permission)?", self.path):
            held = self.state["repositories"][m[1]].get(m[2])
            if not m[3]:
                return self.reply(204 if held else 404)
            return self.reply(200, {"permission": held or "none"})
        if m := re.fullmatch(r"/api/v1/user/repos\?limit=(\d+)&page=(\d+)", self.path):
            names = [name for name, held in self.state["repositories"].items() if who in held or name == "example/seen"]
            size, page = int(m[1]), int(m[2])
            return self.reply(200, [{"full_name": name} for name in names[(page - 1) * size : page * size]])
        if m := re.fullmatch(r"/api/v1/repos/([^/]+/[^/]+)/branches\?limit=1", self.path):
            return self.reply(200 if who in self.state["repositories"].get(m[1], {}) else 404, [])
        return super().do_GET()

    def do_PUT(self) -> None:
        if m := re.fullmatch(r"/api/v1/repos/([^/]+/[^/]+)/collaborators/([^/]+)", self.path):
            who = self.user()
            if who is None or not self.state["users"][who]["admin"]:
                return self.reply(403)
            size = int(self.headers["Content-Length"])
            self.state["repositories"][m[1]][m[2]] = json.loads(self.rfile.read(size))["permission"]
            return self.reply(204)
        return super().do_PUT()

    def do_DELETE(self) -> None:
        who = self.user()
        if who is None or not self.state["users"][who]["admin"]:
            return self.reply(403)
        if m := re.fullmatch(r"/api/v1/teams/(\d+)/members/([^/]+)", self.path):
            self.team(int(m[1]))["members"].remove(m[2])
            return self.reply(204)
        if m := re.fullmatch(r"/api/v1/repos/([^/]+/[^/]+)/collaborators/([^/]+)", self.path):
            del self.state["repositories"][m[1]][m[2]]
            return self.reply(204)
        if m := re.fullmatch(r"/api/v1/admin/users/([^/?]+)\?purge=true", self.path):
            del self.state["users"][m[1]]
            for org in self.state["orgs"].values():
                for team in org["teams"]:
                    if m[1] in team["members"]:
                        team["members"].remove(m[1])
            return self.reply(204)
        return self.reply(404)


@pytest.fixture
def setup(tmp_path: Path) -> Any:
    state: dict[str, Any] = {
        "users": {ADMIN[0]: {"password": ADMIN[1], "admin": True, "restricted": False}},
        "orgs": {
            name: {"info": {"username": name, "visibility": "private"}, "teams": []} for name in ("example", "other")
        },
        "packages": {},
        "downloads": {},
        "next_team": 0,
        "patches": 0,
        "uploads": 0,
        "package_reads": [],
        "repositories": {"example/app": {}, "other/config": {}, "example/seen": {}},
    }
    handler = type("Handler", (ReaderStand,), {"state": state})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    READERS.enroll_reader.__globals__["OWNER_UID"] = os.getuid()
    folder = tmp_path / "readers"
    folder.mkdir(mode=0o700)

    def config(readers: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
        for reader in readers:
            if reader.get("state", "present") == "present" and re.fullmatch(r"[a-z0-9-]+", str(reader.get("name"))):
                (folder / reader["name"]).mkdir(mode=0o700, exist_ok=True)
        return {
            "port": port,
            "admin_username": ADMIN[0],
            "admin_password": ADMIN[1],
            "team": "mirror-readers",
            "prefix": "pkg-",
            "email_domain": "localhost.invalid",
            "credential_dir": str(folder),
            "reserved_usernames": ["forgejo-mirror"],
            "readers": readers,
            **extra,
        }

    try:
        yield state, folder, config
    finally:
        server.shutdown()
        server.server_close()


def members(state: dict[str, Any], org: str) -> list[str]:
    return [name for team in state["orgs"][org]["teams"] for name in team["members"]]


def test_a_client_gets_its_own_restricted_account_and_a_repeat_changes_nothing(setup: Any) -> None:
    state, folder, config = setup
    first = READERS.run(config([{"name": "test-vm", "owners": ["example"]}]))
    assert first == {
        "changed": True,
        "readers": [
            {
                "name": "test-vm",
                "username": "pkg-test-vm",
                "owners": ["example"],
                "repositories": [],
                "state": "present",
                "changed": True,
            }
        ],
    }
    account = state["users"]["pkg-test-vm"]
    assert account["restricted"] and not account["admin"]
    credential = folder / "test-vm" / "password"
    assert stat.S_IMODE(credential.stat().st_mode) == 0o600
    assert credential.read_text(encoding="utf-8") == account["password"]
    (team,) = state["orgs"]["example"]["teams"]
    assert team["units_map"] == {"repo.packages": "read"} and team["members"] == ["pkg-test-vm"]
    assert members(state, "other") == []
    assert ("pkg-test-vm", "example") in state["package_reads"]
    again = READERS.run(config([{"name": "test-vm", "owners": ["example"]}]))
    assert again["changed"] is False and again["readers"][0]["changed"] is False
    assert credential.read_text(encoding="utf-8") == account["password"]


def test_each_client_has_a_different_account_and_password(setup: Any) -> None:
    state, folder, config = setup
    READERS.run(config([{"name": "a", "owners": ["example"]}, {"name": "b", "owners": ["example", "other"]}]))
    assert state["users"]["pkg-a"]["password"] != state["users"]["pkg-b"]["password"]
    assert sorted(members(state, "example")) == ["pkg-a", "pkg-b"]
    assert members(state, "other") == ["pkg-b"]


def test_an_organization_no_longer_listed_is_withdrawn(setup: Any) -> None:
    state, _, config = setup
    READERS.run(config([{"name": "a", "owners": ["example", "other"]}]))
    assert members(state, "other") == ["pkg-a"]
    result = READERS.run(config([{"name": "a", "owners": ["example"]}]))
    assert result["changed"] is True
    assert members(state, "other") == [] and members(state, "example") == ["pkg-a"]


def test_a_client_reads_the_code_of_exactly_the_listed_repositories(setup: Any) -> None:
    state, _, config = setup
    held = state["repositories"]
    both = [{"name": "a", "owners": ["example"], "repositories": ["example/app", "other/config"]}]
    assert READERS.run(config(both))["changed"] is True
    assert held["example/app"] == held["other/config"] == {"pkg-a": "read"}
    # What the packages team shows without its code is left alone, and a repeat changes nothing.
    assert READERS.run(config(both))["changed"] is False
    # More than reading is put right, and a repository that is no longer listed is taken away.
    held["example/app"]["pkg-a"] = "write"
    fewer = [{"name": "a", "owners": ["example"], "repositories": ["example/app"]}]
    assert READERS.run(config(fewer))["changed"] is True
    assert held["example/app"] == {"pkg-a": "read"} and held["other/config"] == {}


def test_a_repository_that_cannot_be_read_stops_the_run(setup: Any) -> None:
    state, _, config = setup
    state["repositories"]["example/app"] = type("Forgets", (dict,), {"__setitem__": lambda *_: None})()
    with pytest.raises(ValueError, match="cannot read the code of example/app"):
        READERS.run(config([{"name": "a", "owners": ["example"], "repositories": ["example/app"]}]))


def test_a_reader_that_cannot_read_stops_the_run(setup: Any) -> None:
    _, _, config = setup
    original = READERS.grant_packages
    READERS.grant_packages = lambda *args: False
    try:
        with pytest.raises(ValueError, match="cannot read the packages of example"):
            READERS.run(config([{"name": "a", "owners": ["example"]}]))
    finally:
        READERS.grant_packages = original


def test_an_absent_client_is_deleted_with_its_file_and_others_stay(setup: Any) -> None:
    state, folder, config = setup
    READERS.run(config([{"name": "a", "owners": ["example"]}, {"name": "b", "owners": ["example"]}]))
    result = READERS.run(config([{"name": "a", "state": "absent"}, {"name": "b", "owners": ["example"]}]))
    assert [item["changed"] for item in result["readers"]] == [True, False]
    assert "pkg-a" not in state["users"] and "pkg-b" in state["users"]
    assert not (folder / "a" / "password").exists() and (folder / "b" / "password").exists()
    assert members(state, "example") == ["pkg-b"]
    again = READERS.run(config([{"name": "a", "state": "absent"}]))
    assert again["changed"] is False


def test_an_account_and_file_that_no_longer_match_are_refused(setup: Any) -> None:
    _, folder, config = setup
    READERS.run(config([{"name": "a", "owners": ["example"]}]))
    (folder / "a" / "password").unlink()
    with pytest.raises(ValueError, match="recover by hand"):
        READERS.run(config([{"name": "a", "owners": ["example"]}]))


def test_the_mirror_reader_and_the_administrator_are_never_a_client(setup: Any) -> None:
    state, _, config = setup
    with pytest.raises(ValueError, match="another account's name"):
        READERS.run(config([{"name": "mirror", "owners": ["example"]}], prefix="forgejo-"))
    with pytest.raises(ValueError, match="another account's name"):
        READERS.run(config([{"name": "admin", "owners": ["example"]}], prefix="site-"))
    with pytest.raises(ValueError, match="another account's name"):
        READERS.run(config([{"name": "admin", "state": "absent"}], prefix="site-"))
    assert list(state["users"]) == [ADMIN[0]]


def test_entries_are_checked(setup: Any) -> None:
    _, _, config = setup
    for readers, message in (
        ([{"name": "a"}], "at least one owner"),
        ([{"name": "a", "owners": ["nobody"]}], "exist"),
        ([{"name": "a", "owners": ["example", "Example"]}], "listed twice"),
        ([{"name": "a b", "owners": ["example"]}], "Invalid reader name"),
        ([{"name": "a", "owners": ["example"], "state": "gone"}], "present or absent"),
        ([{"name": "a", "owners": ["example"], "password": "x"}], "Unknown reader settings"),
        ([{"name": "a", "owners": ["example"], "repositories": ["app"]}], "OWNER/NAME"),
        ([{"name": "a", "owners": ["example"], "repositories": ["example/app", "Example/App"]}], "listed twice"),
        ([{"name": "a", "owners": ["example"]}, {"name": "A", "owners": ["example"]}], "share one name"),
        ([{"name": "x" * 38, "owners": ["example"]}], "longer than 40"),
    ):
        with pytest.raises(ValueError, match=message):
            READERS.run(config(readers))
    with pytest.raises(ValueError, match="Invalid email domain"):
        READERS.run(config([{"name": "a", "owners": ["example"]}], email_domain="bad domain"))


def test_only_an_administrator_may_run_it_and_no_password_is_printed(
    setup: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    state, _, config = setup
    result = READERS.run(config([{"name": "a", "owners": ["example"]}]))
    secrets = {ADMIN[1], state["users"]["pkg-a"]["password"]}
    assert not [secret for secret in secrets if secret in json.dumps(result) + capsys.readouterr().out]
    reader = config([{"name": "b", "owners": ["example"]}]) | {
        "admin_username": "pkg-a",
        "admin_password": state["users"]["pkg-a"]["password"],
    }
    with pytest.raises(ValueError, match="not an administrator"):
        READERS.run(reader)
    assert "pkg-b" not in state["users"]


def test_the_entry_point_is_wired_into_the_role() -> None:
    tasks = yaml.safe_load((ROLE / "tasks/package_reader.yml").read_text(encoding="utf-8"))
    names = [task["name"] for task in tasks]
    assert names.index("Create each reader's own folder (root only)") < names.index("Keep the package reader accounts")
    run = next(task for task in tasks if task["name"] == "Keep the package reader accounts")
    assert run["no_log"] is True and run["become"] is True
    assert run["ansible.builtin.command"]["argv"][-1] == "/opt/cookscodeinc-forgejo-api/package_reader.py"
    assert "forgejo_file_mirror_username" in run["ansible.builtin.command"]["stdin"]
    helpers = (ROLE / "tasks/configure/api_helpers.yml").read_text(encoding="utf-8")
    assert '"package_reader.py"' in helpers
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text(encoding="utf-8"))
    assert defaults["forgejo_package_readers"] == []
    assert defaults["forgejo_package_reader_credential_dir"].startswith("/etc/")
    specs = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text(encoding="utf-8"))["argument_specs"]
    assert "package_reader" in specs
    for name in defaults:
        if name.startswith("forgejo_package_reader"):
            assert name in specs["main"]["options"], name
    assert (ROLE / "docs/package-reader.md").is_file()
