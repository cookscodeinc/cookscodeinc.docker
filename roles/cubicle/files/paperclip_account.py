# SPDX-FileCopyrightText: Copyright © 2026, Cook's Code, Inc.
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Give the office its viewer account in Paperclip and that account's key, or take both away. Safe to run again.

Paperclip's own way: the owner invites, the new account accepts, the owner approves. A viewer reads and cannot write.
Settings as JSON on stdin: state, url, owner_email, owner_password, reader_email, reader_password, key_file, company.
Prints what it made or removed, never a secret. A Paperclip that does not answer while the access is taken away
is reported as "left": the key file stays (root only) and a later run takes the access away.
The key file is there, empty at first, for as long as the account may hold access.
"""

import http.client
import json
import os
import sys
import time
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

KEY_NAME = "cubicle office"


class Paperclip:
    def __init__(self, url: str) -> None:
        self.url, self.cookies = url.rstrip("/"), {}

    def ask(
        self, method: str, path: str, body: Any = None, key: str = ""
    ) -> tuple[int, Any]:
        """One request; when somebody just tried to sign in several times, Paperclip wants a pause (HTTP 429)."""
        for pause in (11, 30, 0):
            status, answer = self.once(method, path, body, key)
            if status != 429 or not pause:
                break
            time.sleep(pause)
        return status, answer

    def once(self, method: str, path: str, body: Any, key: str) -> tuple[int, Any]:
        address = urlsplit(self.url)
        headers = {"Origin": self.url, "Accept": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        elif self.cookies:
            headers["Cookie"] = "; ".join(
                f"{name}={value}" for name, value in self.cookies.items()
            )
        if body is not None:
            headers["Content-Type"] = "application/json"
        kind = (
            http.client.HTTPSConnection
            if address.scheme == "https"
            else http.client.HTTPConnection
        )
        connection = kind(address.hostname or "", address.port, timeout=60)
        try:
            connection.request(
                method, path, None if body is None else json.dumps(body), headers
            )
            answer = connection.getresponse()
            text = answer.read()
            for line in answer.headers.get_all("Set-Cookie") or []:
                for name, morsel in SimpleCookie(line).items():
                    self.cookies[name] = morsel.coded_value
        finally:
            connection.close()
        try:
            return answer.status, json.loads(text)
        except ValueError:
            return answer.status, None


def stop(message: str) -> None:
    sys.exit(message)


def need(status: int, expected: tuple[int, ...], what: str) -> None:
    if status not in expected:
        stop(f"{what} (HTTP {status}).")


def sign_in(url: str, email: str, password: str) -> tuple[Paperclip, int]:
    session = Paperclip(url)
    status, _ = session.ask(
        "POST", "/api/auth/sign-in/email", {"email": email, "password": password}
    )
    return session, status


def owner_session(want: dict[str, Any]) -> Paperclip:
    if not want["owner_email"] or not want["owner_password"]:
        stop("The office needs the Paperclip owner's email and password.")
    owner, status = sign_in(want["url"], want["owner_email"], want["owner_password"])
    need(status, (200,), "Paperclip refuses the owner's sign-in")
    return owner


def companies(owner: Paperclip, name: str) -> list[dict[str, Any]]:
    status, found = owner.ask("GET", "/api/companies")
    need(status, (200,), "The companies cannot be read")
    chosen = [one for one in found if not name or one.get("name") == name]
    if not chosen:
        stop("Paperclip has no company for the office to show.")
    return chosen


def member(owner: Paperclip, company: str, email: str) -> dict[str, Any] | None:
    """The office's active membership of a company, or nothing."""
    status, answer = owner.ask("GET", f"/api/companies/{company}/members")
    need(status, (200,), "The members cannot be read")
    rows = answer.get("members", []) if isinstance(answer, dict) else answer
    for row in rows:
        if (row.get("user") or {}).get("email") == email:
            if row.get("status") == "active":
                return row
    return None


def key_reads(url: str, key: str) -> bool:
    status, found = Paperclip(url).ask("GET", "/api/companies", key=key)
    return status == 200 and bool(found)


def write_key(path: Path, key: str) -> None:
    path.unlink(missing_ok=True)
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle, "w") as stream:
        stream.write(key)


def give(want: dict[str, Any]) -> list[str]:
    path = Path(want["key_file"])
    if path.exists() and key_reads(want["url"], path.read_text().strip()):
        return []
    made: list[str] = []
    email, password = want["reader_email"], want["reader_password"]
    reader, status = sign_in(want["url"], email, password)
    if status != 200:
        reader = Paperclip(want["url"])
        status, _ = reader.ask(
            "POST",
            "/api/auth/sign-up/email",
            {"email": email, "password": password, "name": "Office viewer"},
        )
        if status == 422:
            stop(
                f"{email} is an account in Paperclip already and this server does not know its password; set "
                "another cubicle_paperclip_reader_email."
            )
        need(status, (200,), f"Paperclip did not make the account {email}")
        made.append("account")
    # From here on the account may hold access: say so on disk, so that "absent" looks.
    if not path.exists():
        write_key(path, "")
    owner = owner_session(want)
    for company in companies(owner, want["company"]):
        row = member(owner, company["id"], email)
        if row:
            if row.get("membershipRole") != "viewer":
                stop(
                    f"{email} is more than a viewer in Paperclip; nothing was changed."
                )
            continue
        base = f"/api/companies/{company['id']}"
        status, invite = owner.ask(
            "POST",
            f"{base}/invites",
            {"allowedJoinTypes": "human", "humanRole": "viewer"},
        )
        need(status, (201,), "Paperclip did not make the invitation")
        status, joined = reader.ask(
            "POST", f"/api/invites/{invite['token']}/accept", {"requestType": "human"}
        )
        need(status, (200, 201, 202), "The invitation was not accepted")
        if joined.get("status") != "approved":
            status, _ = owner.ask(
                "POST", f"{base}/join-requests/{joined['id']}/approve", {}
            )
            need(status, (200,), "The office's account was not approved")
        made.append("membership")
    status, key = reader.ask(
        "POST", "/api/board-api-keys", {"name": KEY_NAME, "expiresAt": None}
    )
    need(status, (201,), "Paperclip did not make the key")
    write_key(path, key["token"])
    made.append("key")
    if not key_reads(want["url"], key["token"]):
        stop("Paperclip does not let the office's key read.")
    for session in (owner, reader):
        session.ask("POST", "/api/auth/sign-out", {})
    return made


def answers(url: str) -> bool:
    try:
        status, _ = Paperclip(url).ask("GET", "/api/health")
    except (OSError, http.client.HTTPException):
        return False
    return status == 200


def take(want: dict[str, Any]) -> list[str]:
    """Revoke the account's keys, end its memberships, remove the key file."""
    removed: list[str] = []
    path, email = Path(want["key_file"]), want["reader_email"]
    if not want["reader_password"]:
        path.unlink(missing_ok=True)
        return removed
    reader, status = sign_in(want["url"], email, want["reader_password"])
    if status == 200:
        status, keys = reader.ask("GET", "/api/board-api-keys")
        need(status, (200,), "The office's keys cannot be read")
        for key in keys:
            status, _ = reader.ask("DELETE", f"/api/board-api-keys/{key['id']}")
            need(status, (200, 204), "A key of the office was not revoked")
            removed.append("key")
        reader.ask("POST", "/api/auth/sign-out", {})
    owner = owner_session(want)
    for company in companies(owner, ""):
        row = member(owner, company["id"], email)
        if row:
            status, _ = owner.ask(
                "POST",
                f"/api/companies/{company['id']}/members/{row['id']}/archive",
                {},
            )
            need(status, (200,), "The office's membership was not ended")
            removed.append("membership")
    owner.ask("POST", "/api/auth/sign-out", {})
    path.unlink(missing_ok=True)
    return removed


if __name__ == "__main__":
    try:
        settings = json.load(sys.stdin)
        if settings["state"] == "present":
            print(json.dumps({"changed": give(settings), "left": False}))
        elif answers(settings["url"]):
            print(json.dumps({"changed": take(settings), "left": False}))
        else:
            print(json.dumps({"changed": [], "left": True}))
    except (OSError, http.client.HTTPException) as error:
        sys.exit(f"Paperclip did not answer: {type(error).__name__}")
