# SPDX-FileCopyrightText: Copyright © 2026, Cook's Code, Inc.
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The paperclip role sets an old installation aside whole and never its own, and makes the owner's account and company
once. Docker and Paperclip are stand-ins; the programs are the role's own."""

import importlib.util
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

FILES = Path(__file__).resolve().parents[1] / "roles/paperclip/files"
PROJECT = "cookscodeinc-paperclip"


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        f"paperclip_{name}", FILES / f"{name}.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Machine:
    """A stand-in for Docker and systemd: it holds containers and notes every command that changes something."""

    def __init__(self, module: ModuleType, base: Path) -> None:
        self.base, self.containers, self.done = base, {}, []
        self.cut_at = ""
        module.run = self.run  # type: ignore[attr-defined]

    def add(
        self,
        name: str,
        service: str,
        project: str = PROJECT,
        files: str = "",
        **more: Any,
    ) -> None:
        labels = {
            "com.docker.compose.project": project,
            "com.docker.compose.service": service,
            "com.docker.compose.project.config_files": files
            or f"{self.base}/compose.yml",
        }
        self.containers[name] = {
            "Id": f"id-{name}",
            "Name": f"/{name}",
            "Config": {"Labels": labels},
            "Mounts": more.get("mounts", []),
            "HostConfig": {"NetworkMode": more.get("mode", "bridge")},
            "NetworkSettings": {
                "Networks": dict.fromkeys(more.get("networks", []), {})
            },
        }

    def run(self, *command: str) -> str:
        if command[:2] == ("docker", "ps"):
            label = next((c for c in command if c.startswith("label=")), "")
            return "\n".join(
                name
                for name, one in self.containers.items()
                if not label
                or one["Config"]["Labels"]["com.docker.compose.project"]
                == label.rpartition("=")[2]
            )
        if command[:2] == ("docker", "inspect"):
            return json.dumps([self.containers[name] for name in command[2:]])
        if self.cut_at and self.cut_at in " ".join(command):
            raise KeyboardInterrupt
        self.done.append(" ".join(command))
        if command[0] == "mv":
            Path(command[2]).rename(command[3])
        if command[:2] == ("docker", "rm"):
            for name in command[2:]:
                del self.containers[name]
        return ""


@pytest.fixture
def place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[ModuleType, Machine, dict[str, Any]]:
    module = load("existing")
    base = tmp_path / "opt/paperclip"
    (base / "data").mkdir(parents=True)
    (base / "data/kept").write_text("work")
    (tmp_path / "units").mkdir()
    monkeypatch.setattr(module, "UNITS", tmp_path / "units")
    monkeypatch.setattr(module, "real_folder", lambda path: path.exists())
    machine = Machine(module, base)
    machine.add(
        f"{PROJECT}-paperclip-1", "paperclip", networks=[f"{PROJECT}_paperclip"]
    )
    machine.add(
        f"{PROJECT}-ingress-1",
        "ingress",
        networks=[f"{PROJECT}_paperclip", f"{PROJECT}_ingress"],
    )
    want = {
        "base": str(base),
        "project": PROJECT,
        "services": ["paperclip", "ingress", "model"],
        "networks": [],
        "units": [],
        "folders": [],
    }
    return module, machine, want


def by_hand(machine: Machine) -> None:
    """What was added by hand: a second file with a mount, a bridge, and a sidecar in Paperclip's network."""
    both = f"{machine.base}/compose.yml,/opt/more/compose.more.yml"
    mount = {
        "Type": "bind",
        "Source": "/opt/more/adapter",
        "Destination": "/opt/adapter",
    }
    machine.add(
        f"{PROJECT}-paperclip-1",
        "paperclip",
        files=both,
        mounts=[mount],
        networks=[f"{PROJECT}_paperclip"],
    )
    machine.add(f"{PROJECT}-bridge-1", "bridge", files=both)
    machine.add(
        "sidecar",
        "loopback",
        project="another",
        mode=f"container:id-{PROJECT}-paperclip-1",
    )


def test_a_plain_one_is_told_from_a_changed_one(place: Any) -> None:
    module, machine, want = place
    assert module.look(want)["state"] == "plain"
    by_hand(machine)
    found = module.look(want)
    assert found["state"] == "other"
    said = "; ".join(found["more"])
    for word in ("compose.more.yml", "/opt/adapter", f"{PROJECT}-bridge-1", "sidecar"):
        assert word in said
    assert machine.done == []


def test_a_network_that_is_allowed_is_nothing_foreign(place: Any) -> None:
    module, machine, want = place
    machine.add(
        f"{PROJECT}-ingress-1", "ingress", networks=[f"{PROJECT}_ingress", "proxy"]
    )
    assert module.look(want)["state"] == "other"
    assert module.look(want | {"networks": ["proxy"]})["state"] == "plain"


def test_the_old_one_is_kept_whole_and_the_next_run_leaves_the_new_one_alone(
    place: Any, tmp_path: Path
) -> None:
    module, machine, want = place
    by_hand(machine)
    more = tmp_path / "opt/more"
    more.mkdir()
    (tmp_path / "units/relay.service").write_text("[Unit]")
    want |= {
        "units": ["relay.service", "absent.service"],
        "folders": [str(more), str(tmp_path / "none")],
    }
    aside = Path(module.replace(want)["aside"])
    assert aside.parent == machine.base.parent and aside.name.startswith(
        "paperclip.replaced-"
    )
    assert aside.stat().st_mode & 0o777 == 0o700
    assert (aside / "paperclip/data/kept").read_text() == "work"
    assert (aside / "units/relay.service").exists() and len(
        list((aside / "folders").iterdir())
    ) == 1
    assert not machine.base.exists() and machine.containers == {}
    assert machine.done[0].startswith("docker stop") and machine.done[-1].startswith(
        "docker rm"
    )
    machine.base.mkdir()
    (machine.base / ".cookscodeinc-paperclip").write_text(module.MARKER_TEXT)
    machine.done.clear()
    assert module.look(want)["state"] == "fresh"
    assert module.replace(want) == {"aside": ""} and machine.done == []


def test_a_run_that_was_cut_off_is_finished_by_the_next(place: Any) -> None:
    module, machine, want = place
    by_hand(machine)
    machine.cut_at = "docker rm"
    with pytest.raises(KeyboardInterrupt):
        module.replace(want)
    assert not machine.base.exists() and machine.containers
    machine.cut_at = ""
    assert module.look(want)["state"] == "other"
    module.replace(want)
    assert machine.containers == {}
    kept = [
        path
        for path in machine.base.parent.glob("paperclip.replaced-*")
        if (path / "paperclip/data/kept").exists()
    ]
    assert len(kept) == 1


class App(BaseHTTPRequestHandler):
    """Paperclip's answers, as release 2026.1117.0 gives them."""

    accounts: dict[str, str] = {}
    admin = ""
    companies: list[str] = []
    seen: list[str] = []
    busy = 0

    def log_message(self, *_: Any) -> None:
        return

    def answer(self, code: int, body: Any, cookie: str = "") -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        if cookie:
            self.send_header(
                "Set-Cookie", f"__Secure-session={cookie}; Path=/; Secure; HttpOnly"
            )
        self.end_headers()
        self.wfile.write(data)

    def who(self) -> str:
        return (self.headers.get("Cookie") or "").rpartition("=")[2]

    def do_GET(self) -> None:
        assert self.headers["Host"] == "paperclip.example.invalid"
        if self.path == "/api/health":
            return self.answer(
                200, {"bootstrapStatus": "ready" if App.admin else "bootstrap_pending"}
            )
        return (
            self.answer(200, [{"name": name} for name in App.companies])
            if self.who() == App.admin
            else self.answer(403, {})
        )

    def do_POST(self) -> None:
        assert self.headers["Origin"] == "https://paperclip.example.invalid"
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        App.seen.append(self.path)
        if App.busy:
            App.busy -= 1
            return self.answer(429, {})
        if self.path == "/api/auth/sign-in/email":
            right = App.accounts.get(body["email"]) == body["password"]
            return (
                self.answer(200, {}, body["email"]) if right else self.answer(401, {})
            )
        if self.path == "/api/auth/sign-up/email":
            App.accounts[body["email"]] = body["password"]
            return self.answer(200, {}, body["email"])
        if self.path == "/api/bootstrap/claim":
            App.admin = self.who()
            return self.answer(200, {"claimed": True})
        if self.path == "/api/companies":
            App.companies.append(body["name"])
            return self.answer(201, {})
        return self.answer(200, {})


@pytest.fixture
def app() -> Iterator[dict[str, Any]]:
    App.accounts, App.admin, App.companies, App.seen = {}, "", [], []
    server = HTTPServer(("127.0.0.1", 0), App)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield {
        "address": "127.0.0.1",
        "port": server.server_port,
        "url": "https://paperclip.example.invalid",
        "email": "owner@example.invalid",
        "name": "Owner",
        "password": "p" * 20,
        "company": "Example",
    }
    server.shutdown()


def test_account_administrator_and_company_are_made_once(app: dict[str, Any]) -> None:
    module = load("first_start")
    assert module.main(app) == ["account", "administrator", "company"]
    assert App.admin == "owner@example.invalid" and App.companies == ["Example"]
    App.seen.clear()
    assert module.main(app) == []
    assert App.seen == ["/api/auth/sign-in/email", "/api/auth/sign-out"]


def test_cut_off_before_the_claim_the_next_run_claims(app: dict[str, Any]) -> None:
    App.accounts = {app["email"]: app["password"]}
    assert load("first_start").main(app) == ["administrator", "company"]


def test_another_administrator_is_never_replaced(app: dict[str, Any]) -> None:
    App.accounts, App.admin = {
        "other@example.invalid": "q" * 20
    }, "other@example.invalid"
    with pytest.raises(SystemExit) as stopped:
        load("first_start").main(app)
    assert "has an administrator already" in str(stopped.value) and app[
        "password"
    ] not in str(stopped.value)
    assert App.companies == [] and list(App.accounts) == ["other@example.invalid"]


def test_a_busy_sign_in_is_tried_again(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    module = load("first_start")
    App.accounts, App.admin = {app["email"]: app["password"]}, app["email"]
    App.companies, App.busy = ["Example"], 2
    waited: list[int] = []
    monkeypatch.setattr(module.time, "sleep", waited.append)
    assert module.main(app) == [] and waited == [11, 30]
