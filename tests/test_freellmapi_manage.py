# SPDX-FileCopyrightText: Copyright © 2026, Cook's Code, Inc.
# SPDX-License-Identifier: AGPL-3.0-or-later
"""FreeLLMAPI managed from the settings, against a stand-in FreeLLMAPI in this process."""

import json
import re
import runpy
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml
from jinja2 import Environment

ROLE = Path(__file__).resolve().parents[1] / "roles/freellmapi"
M = runpy.run_path(str(ROLE / "files/manage.py"))
PASSWORD = "admin-password-secret"
EMAIL = "owner@example.com"
UNIFIED = "freellmapi-unified-secret"


class Fake(HTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.users: dict[str, str] = {}
        self.keys: dict[int, dict[str, str]] = {}
        self.profiles: dict[str, str] = {}
        self.models: list[dict[str, Any]] = []
        self.chains: dict[int, dict[str, Any]] = {}
        self.chain_models: dict[int, list[dict[str, Any]]] = {}
        self.writes: list[str] = []
        self.next_id = 1
        self.logins = 0
        self.resets = 0
        self.code = ""
        self.log: list[str] = []

    def add(self, platform: str, label: str, key: str) -> int:
        number, self.next_id = self.next_id, self.next_id + 1
        self.keys[number] = {"platform": platform, "label": label, "key": key}
        return number

    def values(self) -> set[tuple[str, str, str]]:
        return {(r["platform"], r["label"], r["key"]) for r in self.keys.values()}


class Handler(BaseHTTPRequestHandler):
    server: Fake

    def log_message(self, message_format: str, *args: Any) -> None:
        return

    def answer(self, status: int, value: Any) -> None:
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body(self) -> Any:
        return json.loads(
            self.rfile.read(int(self.headers["Content-Length"] or 0)) or b"{}"
        )

    def signed_in(self) -> bool:
        if self.headers.get("Authorization") == "Bearer session":
            return True
        self.answer(401, {})
        return False

    def do_GET(self) -> None:
        fake = self.server
        if self.path == "/api/ping":
            self.answer(200, {})
        elif self.path == "/api/auth/status":
            self.answer(200, {"needsSetup": not fake.users})
        elif not self.signed_in():
            return
        elif self.path == "/api/keys":
            self.answer(
                200,
                [
                    {
                        "id": number,
                        "platform": row["platform"],
                        "label": row["label"],
                        "maskedKey": M["mask"](row["key"]),
                    }
                    for number, row in fake.keys.items()
                ],
            )
        elif self.path == "/api/client-profiles":
            self.answer(
                200,
                [
                    {"name": name, "maskedKey": M["mask"](key)}
                    for name, key in fake.profiles.items()
                ],
            )
        elif self.path == "/api/models":
            self.answer(200, fake.models)
        elif self.path == "/api/profiles":
            self.answer(200, list(fake.chains.values()))
        elif self.path.startswith("/api/profiles/"):
            on = {m["id"] for m in fake.models if m["enabled"]}
            rows = fake.chain_models[int(self.path.split("/")[3])]
            self.answer(200, [r for r in rows if r["model_db_id"] in on])
        elif self.path == "/api/settings/api-key":
            self.answer(200, {"apiKey": UNIFIED})

    def do_POST(
        self,
    ) -> None:  # noqa: PLR0912, PLR0915 - one stand-in answers every route
        fake, body = self.server, self.body()
        if self.path == "/api/auth/setup":
            assert body["setupCode"] == "CODE234567"
            fake.users[body["email"]] = body["password"]
            fake.writes.append(self.path)
            self.answer(201, {"token": "session"})
        elif self.path == "/api/auth/forgot-password":
            fake.resets += 1
            fake.code = f"RESET{fake.resets:05d}"
            fake.log.append(f"  Password-reset code: {fake.code}")
            self.answer(200, {"success": True})
        elif self.path == "/api/auth/reset-password":
            if body["resetCode"] != fake.code or len(body["newPassword"]) < 8:
                self.answer(400 if len(body["newPassword"]) < 8 else 403, {})
                return
            (email,) = fake.users
            fake.users[email] = body["newPassword"]
            self.answer(200, {"token": "session", "email": email})
        elif self.path == "/api/auth/change-email":
            (email,) = fake.users
            assert body["currentPassword"] == fake.users[email]
            fake.users = {body["newEmail"].lower(): fake.users[email]}
            self.answer(200, {})
        elif self.path == "/api/auth/login":
            fake.logins += 1
            good = fake.users.get(body["email"]) == body["password"]
            self.answer(200 if good else 401, {"token": "session"})
        elif not self.signed_in():
            return
        elif self.path.endswith("/reveal"):
            assert self.headers["X-Reauth-Password"] == PASSWORD
            self.answer(200, {"key": fake.keys[int(self.path.split("/")[3])]["key"]})
        elif self.path == "/api/keys":
            fake.writes.append(self.path)
            if body["platform"] == "nosuch":
                self.answer(400, {"error": {"message": body["key"]}})
            else:
                number = fake.add(body["platform"], body["label"], body["key"])
                self.answer(201, {"id": number})
        elif self.path == "/api/profiles":
            fake.writes.append(self.path)
            assert body["empty"] is True
            number = 10 + len(fake.chains)
            fake.chains[number] = chain_row(number, body["name"])
            fake.chain_models[number] = []
            self.answer(201, fake.chains[number])
        elif self.path == "/api/client-profiles":
            fake.writes.append(self.path)
            key = f"sk-cp-{body['name']}-{len(fake.writes):04d}abcdef"
            fake.profiles[body["name"]] = key
            self.answer(201, {"key": key})
        else:
            self.answer(200, {})

    def do_PUT(self) -> None:
        fake, body = self.server, self.body()
        if not self.signed_in():
            return
        fake.writes.append(self.path)
        number = int(self.path.split("/")[3])
        if self.path.endswith("/reorder"):
            fake.chain_models[number] = [
                {"model_db_id": r["modelDbId"], "enabled": r["enabled"]}
                for r in sorted(body, key=lambda r: r["priority"])
            ]
        else:
            fake.chains[number] |= {
                word: int(value) if isinstance(value, bool) else value
                for word, value in body.items()
            }
        self.answer(200, {"success": True})

    def do_PATCH(self) -> None:
        body = self.body()
        if self.signed_in():
            self.server.writes.append(self.path)
            self.server.keys[int(self.path.rsplit("/", 1)[1])].update(body)
            self.answer(200, {})

    def do_DELETE(self) -> None:
        if self.signed_in():
            self.server.writes.append(self.path)
            del self.server.keys[int(self.path.rsplit("/", 1)[1])]
            self.answer(200, {})


def chain_row(number: int, name: str, **more: Any) -> dict[str, Any]:
    """A chain as FreeLLMAPI v0.16.42 lists it; it keeps yes and no as 1 and 0."""
    row = {"id": number, "name": name, "type": "custom"}
    return row | {"routing_strategy": None, "auto_include_new_models": 0} | more


def model(number: int, size: str, rank: int, **more: Any) -> dict[str, Any]:
    row = {"id": number, "sizeLabel": size, "intelligenceRank": rank}
    return row | {"enabled": True, "supportsTools": True, "keyCount": 1} | more


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> Iterator[Fake]:
    server = Fake()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setitem(
        M["sign_in"].__globals__, "setup_code", lambda container: "CODE234567"
    )
    monkeypatch.setitem(
        M["sign_in"].__globals__,
        "logged",
        lambda container, code: code.findall("\n".join(server.log)),
    )
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def entry(platform: str, key: str, **more: str) -> dict[str, str]:
    return {"platform": platform, "label": "vault", "key": key, **more}


def run(gateway: Fake, tmp_path: Path, **settings: Any) -> dict[str, Any]:
    want = {
        "url": f"http://127.0.0.1:{gateway.server_address[1]}",
        "email": EMAIL,
        "password": PASSWORD,
        "keys": [],
        "chains": [],
        "profiles": [],
        "unified_key": "",
        "key_folder": str(tmp_path / "client-keys"),
        "container": "freellmapi",
    } | settings
    result = M["manage"](want)
    said = json.dumps(result)
    secrets = [PASSWORD, UNIFIED, *(one.get("key", "") for one in want["keys"])]
    secrets += gateway.profiles.values()
    assert not [s for s in secrets if s and s in said]
    return result


def test_a_new_installation_and_a_second_run(gateway: Fake, tmp_path: Path) -> None:
    wanted = [entry("groq", "gsk_aaaaaaaaaaaa"), entry("google", "AIzaBBBBBBBBBB")]
    first = run(gateway, tmp_path, keys=wanted, profiles=["worker"])
    assert first["error"] == ""
    assert first["changed"] == [
        "account made",
        "groq/vault added",
        "google/vault added",
        "client profile worker made",
    ]
    path = tmp_path / "client-keys/worker.key"
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.read_text() == gateway.profiles["worker"]
    writes = len(gateway.writes)
    second = run(gateway, tmp_path, keys=wanted, profiles=["worker"])
    assert second == {"changed": [], "notes": [], "error": ""}
    assert len(gateway.writes) == writes


@pytest.mark.parametrize(
    ("email", "password"),
    [
        (EMAIL, "another-password"),
        ("old@example.com", PASSWORD),
        ("old@example.com", "another-password"),
    ],
)
def test_a_refused_sign_in_brings_the_account_to_the_settings(
    gateway: Fake, tmp_path: Path, email: str, password: str
) -> None:
    gateway.users[email] = password
    first = run(gateway, tmp_path, keys=[entry("groq", "gsk_aaaaaaaaaaaa")])
    assert first["error"] == ""
    said = ["account: password set to the one in the settings"]
    if email != EMAIL:
        said.append("account: address set to the one in the settings")
    assert first["changed"] == [*said, "groq/vault added"]
    assert gateway.users == {EMAIL: PASSWORD}
    second = run(gateway, tmp_path, keys=[entry("groq", "gsk_aaaaaaaaaaaa")])
    assert second == {"changed": [], "notes": [], "error": ""}
    # One refused sign-in, one code, and the second run signs in.
    assert (gateway.logins, gateway.resets) == (2, 1)


def test_the_address_is_trimmed_and_a_hash_is_said(
    gateway: Fake, tmp_path: Path
) -> None:
    gateway.users[EMAIL] = PASSWORD
    assert run(gateway, tmp_path, email=f" {EMAIL}\n")["error"] == ""
    assert gateway.resets == 0
    value = "$2b$12$abcdefghijklmnopqrstuv"
    result = run(gateway, tmp_path, password=value)
    assert result["error"] == "" and value not in json.dumps(result)
    assert "needs the password itself" in result["notes"][0]


def test_a_short_password_stops_with_a_sentence(gateway: Fake, tmp_path: Path) -> None:
    gateway.users[EMAIL] = PASSWORD
    result = run(gateway, tmp_path, password="short")
    assert "8 characters" in result["error"] and result["changed"] == []
    assert gateway.users == {EMAIL: PASSWORD} and gateway.writes == []


def test_a_password_with_a_line_break_at_its_end_is_refused() -> None:
    main = yaml.safe_load((ROLE / "tasks/main.yml").read_text(encoding="utf-8"))
    (line,) = [
        one
        for task in main
        for one in task.get("ansible.builtin.assert", {}).get("that", [])
        if one.startswith("freellmapi_admin_password is match")
    ]
    written = line.split('match("')[1].rsplit('")', 1)[0]
    pattern = re.compile(written.replace("\\\\", "\\"))
    assert pattern.match("a password ") and not pattern.match("a password\n")


def test_change_take_over_leave_alone_and_remove(gateway: Fake, tmp_path: Path) -> None:
    gateway.users[EMAIL] = PASSWORD
    gateway.add("groq", "vault", "gsk_old_old_old_")
    typed = gateway.add("google", "", "AIzaTYPEDBYHAND")
    gateway.add("google", "second", "AIzaOTHERONEOWN")
    gateway.add("mistral", "", "mistral-typed-key")
    gone = gateway.add("cohere", "vault", "cohere-key-value")
    result = run(
        gateway,
        tmp_path,
        keys=[
            entry("groq", "gsk_new_new_new_"),
            entry("google", "AIzaTYPEDBYHAND"),
            entry("cohere", "", state="absent"),
        ],
    )
    assert result["changed"] == [
        "groq/vault updated",
        "google/vault taken over (it was typed in by hand)",
        "cohere/vault removed",
    ]
    assert result["notes"] == [
        "Keys that the settings do not name are left alone: google 1, mistral 1."
    ]
    assert gateway.keys[typed]["label"] == "vault" and gone not in gateway.keys
    assert ("groq", "vault", "gsk_new_new_new_") in gateway.values()


def test_cloudflare_forms_empty_values_and_a_refused_key(
    gateway: Fake, tmp_path: Path
) -> None:
    result = run(
        gateway,
        tmp_path,
        keys=[
            entry("cloudflare", "token-only-value"),
            entry("cerebras", ""),
            entry("nosuch", "refused-key-value"),
            entry("groq", "gsk_aaaaaaaaaaaa"),
        ],
    )
    assert result["error"] == ""
    assert result["changed"] == ["account made", "groq/vault added"]
    assert len(result["notes"]) == 3
    assert "account_id" in result["notes"][0]
    assert "no value" in result["notes"][1] and "HTTP 400" in result["notes"][2]
    for given, stored in (
        (
            entry("cloudflare", "token-only-value", account_id="acc1"),
            "acc1:token-only-value",
        ),
        (entry("cloudflare", "acc2:whole-value"), "acc2:whole-value"),
    ):
        run(gateway, tmp_path, keys=[given])
        assert ("cloudflare", "vault", stored) in gateway.values()


STRONG = {"name": "strong", "sizes": ["Frontier", "Large"], "strategy": "smartest"}


def test_a_chain_holds_its_classes_and_follows_the_catalog(
    gateway: Fake, tmp_path: Path
) -> None:
    gateway.models = [
        model(1, "Small", 1),
        model(2, "Large", 5),
        model(3, "Large", 4, keyCount=0),
        model(4, "Frontier", 9),
        model(5, "Frontier", 1, supportsTools=False),
        model(6, "Frontier", 2, enabled=False),
    ]
    gateway.chains[1] = chain_row(1, "Default", type="default")
    gateway.chains[2] = chain_row(2, "mine")
    gateway.chain_models = {1: [], 2: [{"model_db_id": 1, "enabled": True}]}
    first = run(gateway, tmp_path, chains=[STRONG])
    assert first["error"] == ""
    assert first["changed"][1:] == ["model chain strong made: 3 models"]
    (number,) = [n for n, one in gateway.chains.items() if one["name"] == "strong"]
    assert [r["model_db_id"] for r in gateway.chain_models[number]] == [4, 3, 2]
    assert gateway.chains[number]["routing_strategy"] == "smartest"
    writes = len(gateway.writes)
    second = run(gateway, tmp_path, chains=[STRONG])
    assert second == {"changed": [], "notes": [], "error": ""}
    assert len(gateway.writes) == writes

    # Another catalog, and a chain that somebody opened for every new model: both are put right.
    gateway.models[5]["enabled"] = True
    gateway.chains[number]["auto_include_new_models"] = 1
    third = run(gateway, tmp_path, chains=[STRONG])
    assert third["changed"] == ["model chain strong changed: 4 models"]
    assert [r["model_db_id"] for r in gateway.chain_models[number]] == [6, 4, 3, 2]
    assert gateway.chains[number]["auto_include_new_models"] == 0
    # Chains that no entry names are left alone.
    assert run(gateway, tmp_path)["changed"] == [] and len(gateway.chains) == 3
    assert gateway.chain_models[2] == [{"model_db_id": 1, "enabled": True}]


def test_an_entry_without_an_order_is_balanced(gateway: Fake, tmp_path: Path) -> None:
    """The default in the argument spec of a list's entry is documentation: Ansible does not fill it in."""
    gateway.models = [model(2, "Large", 5)]
    plain = {word: STRONG[word] for word in ("name", "sizes")}
    assert run(gateway, tmp_path, chains=[plain])["error"] == ""
    assert [c["routing_strategy"] for c in gateway.chains.values()] == ["balanced"]


def test_chains_alone_are_managed_too() -> None:
    tasks = yaml.safe_load((ROLE / "tasks/state/install.yml").read_text())
    (step,) = [
        t for t in tasks if "02_manage" in str(t.get("ansible.builtin.include_tasks"))
    ]
    assert "freellmapi_model_chains | length > 0" in " ".join(step["when"])


@pytest.mark.parametrize(
    "models", [[], [model(1, "Small", 1)], [model(2, "Large", 1, keyCount=0)]]
)
def test_a_chain_that_would_be_empty_stops_with_a_sentence(
    gateway: Fake, tmp_path: Path, models: list[dict[str, Any]]
) -> None:
    gateway.models = models
    result = run(gateway, tmp_path, chains=[STRONG])
    assert "The model chain strong would be empty" in result["error"]
    assert "Frontier, Large" in result["error"] and not gateway.chains


def test_a_chain_of_freellmapi_itself_is_not_taken(
    gateway: Fake, tmp_path: Path
) -> None:
    gateway.models = [model(1, "Large", 1)]
    gateway.chains[1] = chain_row(1, "strong", type="builtin")
    result = run(gateway, tmp_path, chains=[STRONG])
    assert "give yours another name" in result["error"]
    assert "/api/profiles/1" not in gateway.writes


def test_a_profile_without_its_key_file_stops_with_what_to_do(
    gateway: Fake, tmp_path: Path
) -> None:
    gateway.users[EMAIL] = PASSWORD
    gateway.profiles["worker"] = "sk-cp-made-by-hand-before"
    result = run(
        gateway,
        tmp_path,
        keys=[entry("groq", "gsk_aaaaaaaaaaaa")],
        profiles=["worker"],
    )
    assert "remove that profile" in result["error"]
    assert result["changed"] == ["groq/vault added"]
    assert not (tmp_path / "client-keys/worker.key").exists()


def test_another_unified_key_is_said_and_stops_nothing(
    gateway: Fake, tmp_path: Path
) -> None:
    result = run(gateway, tmp_path, unified_key="freellmapi-stale")
    assert result["error"] == "" and "vault_freellmapi_unified_api_key" in str(
        result["notes"]
    )
    assert run(gateway, tmp_path, unified_key=UNIFIED)["notes"] == []


def test_the_role_passes_secrets_only_on_stdin() -> None:
    tasks = yaml.safe_load((ROLE / "tasks/configure/02_manage.yml").read_text())
    step = tasks[1]["block"][1]
    assert step["no_log"] is True and "stdin" in step["ansible.builtin.command"]
    assert "freellmapi_admin_password" not in str(
        step["ansible.builtin.command"]["argv"]
    )
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
    assert defaults["freellmapi_provider_keys"] == []
    assert defaults["freellmapi_admin_password"] == ""


@pytest.mark.parametrize(
    ("changed", "runs"),
    [
        ({}, False),
        ({"freellmapi_admin_email": "a@example.com"}, False),
        (
            {
                "freellmapi_admin_email": "a@example.com",
                "freellmapi_admin_password": "p",
            },
            True,
        ),
        ({"freellmapi_provider_keys": [{"platform": "example"}]}, True),
    ],
)
def test_the_account_alone_is_a_reason_to_manage(
    changed: dict[str, object], runs: bool
) -> None:
    """The account was not made when only its email address and password were set."""
    tasks = yaml.safe_load((ROLE / "tasks/state/install.yml").read_text())
    task = next(t for t in tasks if "02_manage.yml" in str(t))
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
    condition = Environment().compile_expression(task["when"][1])
    assert bool(condition(**{**defaults, **changed})) is runs
