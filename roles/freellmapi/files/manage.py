# SPDX-FileCopyrightText: Copyright © 2026, Cook's Code, Inc.
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keep FreeLLMAPI's account, provider keys and client profiles as the settings say. Safe to run again.

Settings as JSON on stdin: url, email, password, keys (platform, label, key, state, account_id), profiles, key_folder,
unified_key, container. Prints JSON: what changed, what to say, and why it stopped; names and counts, never a secret.
A key that the settings do not name is left alone. FreeLLMAPI shows keys masked, so a row is read in full only when its
mask fits a value of the settings.
"""

import http.client
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

Row = dict[str, Any]
SETUP_CODE = re.compile(r"First-run setup code: ([A-Z0-9]{6,})")
RESET_CODE = re.compile(r"Password-reset code: ([A-Za-z0-9-]{6,})")
# How a stored hash starts: scrypt, bcrypt, the crypt(3) forms, argon2 and PBKDF2.
PASSWORD_HASH = re.compile(r"^(scrypt\$|\$2[abxy]\$|\$[156y]\$|\$argon2|pbkdf2)")


class StopError(Exception):
    """A sentence for the reader; nothing more is done."""


class Gateway:
    def __init__(self, url: str, password: str) -> None:
        self.address, self.password, self.token = urlsplit(url), password, ""

    def ask(
        self, method: str, path: str, body: Any = None, reveal: bool = False
    ) -> tuple[int, Any]:
        """One request; FreeLLMAPI allows 60 reveals a minute, so a 429 for one of them is waited out."""
        for pause in (15, 30, 61, 0):
            status, answer = self.once(method, path, body, reveal)
            if status != 429 or not (reveal and pause):
                break
            time.sleep(pause)
        return status, answer

    def once(self, method: str, path: str, body: Any, reveal: bool) -> tuple[int, Any]:
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if reveal:
            headers["X-Reauth-Password"] = self.password
        if body is not None:
            headers["Content-Type"] = "application/json"
        kind = (
            http.client.HTTPSConnection
            if self.address.scheme == "https"
            else http.client.HTTPConnection
        )
        connection = kind(self.address.hostname or "", self.address.port, timeout=60)
        try:
            connection.request(
                method,
                path,
                None if body is None else json.dumps(body),
                headers,
            )
            answer = connection.getresponse()
            text = answer.read()
        finally:
            connection.close()
        try:
            return answer.status, json.loads(text)
        except ValueError:
            return answer.status, None


def need(status: int, expected: tuple[int, ...], what: str) -> None:
    if status not in expected:
        raise StopError(f"{what} (HTTP {status}).")


def mask(key: str) -> str:
    """FreeLLMAPI's own masked form (server/src/lib/crypto.ts)."""
    if len(key) < 5:
        return "****"
    if len(key) <= 8:
        return "****" + key[-2:]
    return key[:4] + "..." + key[-4:]


def logged(container: str, code: re.Pattern[str]) -> list[str]:
    """The one-time codes of one kind that FreeLLMAPI has written to its log."""
    log = subprocess.run(
        ["docker", "logs", container], capture_output=True, text=True, check=False
    )
    return list(code.findall(log.stdout + log.stderr))


def setup_code(container: str) -> str:
    """The one-time code that a FreeLLMAPI without an account writes to its log at every start."""
    found = logged(container, SETUP_CODE)
    return found[-1] if found else ""


def reset_account(app: Gateway, want: dict[str, Any], changed: list[str]) -> None:
    """The settings win: FreeLLMAPI's own reset by a code from its log, once. It asks for no old password."""
    before = logged(want["container"], RESET_CODE)
    status, _ = app.ask("POST", "/api/auth/forgot-password", {})
    if status == 429:
        raise StopError(
            "FreeLLMAPI gave a reset code a moment ago; run again in a minute. Nothing was managed."
        )
    need(status, (200,), "FreeLLMAPI did not give a reset code")
    found = before
    for _ in range(10):
        found = logged(want["container"], RESET_CODE)
        if len(found) > len(before):
            break
        time.sleep(1)
    if len(found) <= len(before):
        raise StopError(
            "The reset code is not in FreeLLMAPI's log. Nothing was managed."
        )
    status, answer = app.ask(
        "POST",
        "/api/auth/reset-password",
        {"resetCode": found[-1], "newPassword": want["password"]},
    )
    if status == 400:
        raise StopError(
            "FreeLLMAPI takes no password shorter than 8 characters. Nothing was managed."
        )
    need(status, (200,), "FreeLLMAPI did not set the password")
    app.token = answer["token"]
    changed.append("account: password set to the one in the settings")
    # FreeLLMAPI keeps addresses in lower case.
    if answer["email"] != want["email"].lower():
        status, _ = app.ask(
            "POST",
            "/api/auth/change-email",
            {"currentPassword": want["password"], "newEmail": want["email"]},
        )
        need(status, (200,), "FreeLLMAPI did not take the address of the settings")
        changed.append("account: address set to the one in the settings")


def sign_in(app: Gateway, want: dict[str, Any], changed: list[str]) -> None:
    """Make the account of a new FreeLLMAPI, or sign in once; a refused sign-in resets the account to the settings."""
    status, state = app.ask("GET", "/api/auth/status")
    need(status, (200,), "FreeLLMAPI's own state cannot be read")
    login = {"email": want["email"], "password": want["password"]}
    if state["needsSetup"]:
        code = setup_code(want["container"])
        status, answer = app.ask("POST", "/api/auth/setup", login | {"setupCode": code})
        need(status, (201,), "FreeLLMAPI did not make the account")
        changed.append("account made")
    else:
        status, answer = app.ask("POST", "/api/auth/login", login)
        if status == 401:
            reset_account(app, want, changed)
            return
        if status == 429:
            raise StopError(
                "FreeLLMAPI has locked this sign-in after wrong tries; wait 15 minutes. Nothing was managed."
            )
        need(status, (200,), "FreeLLMAPI did not accept the sign-in")
    app.token = answer["token"]


def rows(app: Gateway) -> list[Row]:
    status, found = app.ask("GET", "/api/keys")
    need(status, (200,), "The provider keys cannot be read")
    return list(found)


def holds(app: Gateway, row: Row, value: str) -> bool:
    """Whether this row holds this value."""
    if not value or row.get("maskedKey") != mask(value):
        return False
    status, answer = app.ask("POST", f"/api/keys/{row['id']}/reveal", reveal=True)
    if status == 500:  # stored with another encryption key: it can only be replaced
        return False
    need(status, (200,), "A provider key cannot be compared")
    return bool(answer["key"] == value)


def value_of(item: dict[str, Any], notes: list[str]) -> str:
    """The value to store; empty when there is none that FreeLLMAPI could use."""
    name = f"{item['platform']}/{item['label']}"
    value = str(item.get("key") or "").strip()
    if not value:
        notes.append(f"{name}: no value, skipped.")
        return ""
    if item["platform"] == "cloudflare" and ":" not in value:
        account = str(item.get("account_id") or "").strip()
        if not account:
            notes.append(
                f"{name}: skipped, Cloudflare needs the account id: set account_id on this entry, or store "
                "account_id:api_token."
            )
            return ""
        value = f"{account}:{value}"
    return value


def remove(
    app: Gateway, item: dict[str, Any], mine: list[Row], others: list[Row]
) -> list[int]:
    """Delete the rows with this label, and rows typed in by hand that hold the same value."""
    value = str(item.get("key") or "").strip()
    account = str(item.get("account_id") or "").strip()
    if item["platform"] == "cloudflare" and account and value and ":" not in value:
        value = f"{account}:{value}"
    gone = []
    for row in mine + [r for r in others if holds(app, r, value)]:
        status, _ = app.ask("DELETE", f"/api/keys/{row['id']}")
        need(status, (200, 204), f"{item['platform']}/{item['label']} was not removed")
        gone.append(row["id"])
    return gone


def keep(
    app: Gateway, item: dict[str, Any], value: str, mine: list[Row], others: list[Row]
) -> tuple[int, str, int]:
    """Make one row hold this value under this label: the HTTP status (0: already so), what was done, the row."""
    if mine:
        row = mine[0]["id"]
        if holds(app, mine[0], value):
            return 0, "", row
        status, _ = app.ask("PATCH", f"/api/keys/{row}", {"key": value})
        return status, "updated", row
    typed = next((r for r in others if holds(app, r, value)), None)
    if typed:
        status, _ = app.ask(
            "PATCH", f"/api/keys/{typed['id']}", {"label": item["label"]}
        )
        return status, "taken over (it was typed in by hand)", typed["id"]
    body = {"platform": item["platform"], "label": item["label"], "key": value}
    status, answer = app.ask("POST", "/api/keys", body)
    return status, "added", answer["id"] if status in (200, 201) else 0


def keys(
    app: Gateway, wanted: list[dict[str, Any]], changed: list[str], notes: list[str]
) -> None:
    found = rows(app)
    claimed: set[int] = set()
    labels = {(one["platform"], one["label"]) for one in wanted}
    for item in wanted:
        platform, label = item["platform"], item["label"]
        name = f"{platform}/{label}"
        same = [
            r for r in found if r["platform"] == platform and r["id"] not in claimed
        ]
        mine = [r for r in same if r.get("label") == label]
        others = [r for r in same if (platform, r.get("label")) not in labels]
        if item.get("state", "present") == "absent":
            gone = remove(app, item, mine, others)
            claimed.update(gone)
            changed.extend(f"{name} removed" for _ in gone)
            continue
        value = value_of(item, notes)
        if not value:
            claimed.update(r["id"] for r in mine)
            continue
        status, done, row = keep(app, item, value, mine, others)
        claimed.add(row)
        if status in (200, 201):
            changed.append(f"{name} {done}")
        elif status:
            notes.append(
                f"{name}: FreeLLMAPI refuses this key (HTTP {status}), skipped."
            )
    left: dict[str, int] = {}
    for row in found:
        if row["id"] not in claimed:
            left[row["platform"]] = left.get(row["platform"], 0) + 1
    if left:
        listed = ", ".join(
            f"{platform} {count}" for platform, count in sorted(left.items())
        )
        notes.append(f"Keys that the settings do not name are left alone: {listed}.")


def write_key(path: Path, key: str) -> None:
    path.parent.mkdir(mode=0o700, exist_ok=True)
    temporary = path.with_name(f".{path.name}.new")
    temporary.unlink(missing_ok=True)
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle, "w") as stream:
        stream.write(key)
    os.replace(temporary, path)


def profiles(app: Gateway, names: list[str], folder: Path, changed: list[str]) -> None:
    """A client profile's key is shown once, when the profile is made: it is kept on this host, root only."""
    if not names:
        return
    status, found = app.ask("GET", "/api/client-profiles")
    need(status, (200,), "The client profiles cannot be read")
    known = {one["name"]: one for one in found}
    lost = []
    for name in names:
        path = folder / f"{name}.key"
        if name not in known:
            status, answer = app.ask("POST", "/api/client-profiles", {"name": name})
            need(status, (201,), f"The client profile {name} was not made")
            write_key(path, answer["key"])
            changed.append(f"client profile {name} made")
        elif (
            not path.is_file()
            or mask(path.read_text().strip()) != known[name]["maskedKey"]
        ):
            lost.append(name)
    if lost:
        raise StopError(
            f"This host has no key for the client profile {', '.join(lost)}, and FreeLLMAPI shows a key only once: "
            "remove that profile in FreeLLMAPI (Keys, Client Profiles) and run again."
        )


def chains(app: Gateway, wanted: list[dict[str, Any]], changed: list[str]) -> None:
    """A chain holds the models of its classes that can use tools; a client that asks for auto:NAME gets no other one."""
    if not wanted:
        return
    status, models = app.ask("GET", "/api/models")
    need(status, (200,), "The models cannot be read")
    status, found = app.ask("GET", "/api/profiles")
    need(status, (200,), "The model chains cannot be read")
    known = {one["name"].lower(): one for one in found}
    for chain in wanted:
        name, sizes = chain["name"], chain["sizes"]
        fits = [
            m
            for m in models
            if m["enabled"] and m["supportsTools"] and m["sizeLabel"] in sizes
        ]
        if not any(m["keyCount"] for m in fits):
            raise StopError(
                f"The model chain {name} would be empty: no provider with a key has a model of the classes "
                f"{', '.join(sizes)} that is switched on and can use tools. The chain was not changed."
            )
        fits.sort(
            key=lambda m: (sizes.index(m["sizeLabel"]), m["intelligenceRank"], m["id"])
        )
        done = "changed"
        if name not in known:
            status, answer = app.ask(
                "POST", "/api/profiles", {"name": name, "empty": True}
            )
            need(status, (201,), f"The model chain {name} was not made")
            known[name], done = answer, "made"
        one = known[name]
        if one["type"] != "custom":
            raise StopError(
                f"FreeLLMAPI has a chain {name} of its own: give yours another name."
            )
        path = f"/api/profiles/{one['id']}"
        status, there = app.ask("GET", f"{path}/models")
        need(status, (200,), f"The models of the chain {name} cannot be read")
        steps: list[tuple[str, Any]] = []
        # A model that FreeLLMAPI gets later would otherwise join the chain, whatever its class.
        settings = {
            "routing_strategy": chain.get("strategy", "balanced"),
            "auto_include_new_models": 0,
        }
        if any(one.get(word) != value for word, value in settings.items()):
            steps.append((path, settings | {"auto_include_new_models": False}))
        if [(m["model_db_id"], m["enabled"]) for m in there] != [
            (m["id"], True) for m in fits
        ]:
            steps.append(
                (
                    f"{path}/reorder",
                    [
                        {"modelDbId": m["id"], "priority": place, "enabled": True}
                        for place, m in enumerate(fits, 1)
                    ],
                )
            )
        for where, body in steps:
            status, _ = app.ask("PUT", where, body)
            need(status, (200,), f"The model chain {name} was not changed")
        if steps:
            changed.append(f"model chain {name} {done}: {len(fits)} models")


def unified(app: Gateway, expected: str, notes: list[str]) -> None:
    """FreeLLMAPI makes its unified key itself and takes none: the settings can only be compared with it."""
    if not expected:
        return
    status, answer = app.ask("GET", "/api/settings/api-key")
    need(status, (200,), "The unified key cannot be read")
    if answer["apiKey"] != expected:
        notes.append(
            "FreeLLMAPI's unified key is not freellmapi_unified_api_key: copy the key from FreeLLMAPI's Keys page "
            "into vault_freellmapi_unified_api_key."
        )


def manage(want: dict[str, Any]) -> dict[str, Any]:
    changed: list[str] = []
    notes: list[str] = []
    result: dict[str, Any] = {"changed": changed, "notes": notes, "error": ""}
    want = want | {"email": want["email"].strip()}
    app = Gateway(want["url"], want["password"])
    if PASSWORD_HASH.match(want["password"]):
        notes.append(
            "freellmapi_admin_password looks like a password hash: FreeLLMAPI needs the password itself, because it "
            "makes its own hash."
        )
    try:
        sign_in(app, want, changed)
        try:
            keys(app, want["keys"], changed, notes)
            chains(app, want["chains"], changed)
            unified(app, want["unified_key"], notes)
            profiles(app, want["profiles"], Path(want["key_folder"]), changed)
        finally:
            app.ask("POST", "/api/auth/logout", {})
    except StopError as error:
        result["error"] = str(error)
    except (OSError, http.client.HTTPException) as error:
        result["error"] = f"FreeLLMAPI did not answer: {type(error).__name__}"
    return result


if __name__ == "__main__":
    print(json.dumps(manage(json.load(sys.stdin))))
