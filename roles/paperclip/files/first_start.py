# SPDX-FileCopyrightText: Copyright © 2026, Cook's Code, Inc.
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Make the owner's account, the first administrator and the company in a new Paperclip. Safe to run again.

Paperclip gives the administration to the first account that claims it, so the role claims it right after the start.
Settings as JSON on stdin: port, url, email, name, password, company. Prints what it made, never a secret.
"""

import http.client
import json
import sys
import time
from http.cookies import SimpleCookie
from typing import Any
from urllib.parse import urlsplit


class Paperclip:
    def __init__(self, address: str, port: int, url: str) -> None:
        self.address, self.port, self.url, self.cookies = address, port, url, {}

    def ask(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        """One request; when somebody just tried to sign in several times, Paperclip wants a pause (HTTP 429)."""
        for pause in (11, 30, 0):
            status, answer = self.once(method, path, body)
            if status != 429 or not pause:
                break
            time.sleep(pause)
        return status, answer

    def once(self, method: str, path: str, body: Any) -> tuple[int, Any]:
        """One request through the role's own front, as a browser that opened the public address sends it."""
        headers = {
            "Host": urlsplit(self.url).netloc,
            "Origin": self.url,
            "Accept": "application/json",
        }
        if self.cookies:
            headers["Cookie"] = "; ".join(
                f"{name}={value}" for name, value in self.cookies.items()
            )
        if body is not None:
            headers["Content-Type"] = "application/json"
        connection = http.client.HTTPConnection(self.address, self.port, timeout=60)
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


def main(want: dict[str, Any]) -> list[str]:
    made: list[str] = []
    app = Paperclip(want["address"], int(want["port"]), want["url"].rstrip("/"))
    login = {"email": want["email"], "password": want["password"]}
    status, health = app.ask("GET", "/api/health")
    if status != 200 or not isinstance(health, dict):
        stop(f"Paperclip's own state cannot be read (HTTP {status}).")
    pending = health.get("bootstrapStatus") == "bootstrap_pending"
    status, _ = app.ask("POST", "/api/auth/sign-in/email", login)
    if status != 200:
        if not pending:
            stop(
                f"Paperclip has an administrator already and refuses the sign-in of {want['email']} with the password "
                f"in the settings (HTTP {status}). Nothing was changed."
            )
        app.cookies.clear()
        status, _ = app.ask(
            "POST", "/api/auth/sign-up/email", login | {"name": want["name"]}
        )
        if status != 200:
            stop(
                f"Paperclip did not make the account of {want['email']} (HTTP {status})."
            )
        made.append("account")
    if pending:
        status, _ = app.ask("POST", "/api/bootstrap/claim", {})
        if status != 200:
            stop(f"{want['email']} could not become the administrator (HTTP {status}).")
        made.append("administrator")
    if want["company"]:
        status, companies = app.ask("GET", "/api/companies")
        if status != 200 or not isinstance(companies, list):
            stop(f"The companies cannot be read (HTTP {status}).")
        if want["company"] not in [one.get("name") for one in companies]:
            status, _ = app.ask("POST", "/api/companies", {"name": want["company"]})
            if status != 201:
                stop(f"The company {want['company']} was not made (HTTP {status}).")
            made.append("company")
    app.ask("POST", "/api/auth/sign-out", {})
    return made


if __name__ == "__main__":
    try:
        print(json.dumps({"made": main(json.load(sys.stdin))}))
    except (OSError, http.client.HTTPException) as error:
        sys.exit(f"Paperclip did not answer: {type(error).__name__}")
