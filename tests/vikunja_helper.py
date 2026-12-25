# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Forgejo and Vikunja behind one port, for the tests of the vikunja role (address_helper.py)."""

import json
import os
from pathlib import Path
from typing import Any, ClassVar

import yaml

from address_helper import Answer, Machine, Run


class Boards(Machine):
    """Both answer from the files the role wrote. As Vikunja 2.8.0 does: a file beside the role's Compose file wins, and
    a sign-in provider is named only when Forgejo has the address it was given."""

    replaced: ClassVar[dict[str, Any]] = {"vikunja_runtime_uid": os.getuid()}

    def __init__(self, top: Path) -> None:
        super().__init__(top)
        self.base = top / "opt/vikunja"
        self.local = f"http://127.0.0.1:{self.port}/"
        self.forgejo_is = self.local.rstrip("/")
        self.applications: list[dict[str, Any]] = []
        self.made = 0

    def environment(self) -> dict[str, str]:
        found: dict[str, str] = {}
        for name in ("compose.yml", "compose.override.yml"):
            if (self.base / name).exists():
                service = yaml.safe_load((self.base / name).read_text())["services"][
                    "vikunja"
                ]
                found.update(service["environment"])
        return found

    def answer(self, method: str, path: str, body: bytes) -> Answer:
        if path == "/.well-known/openid-configuration":
            return 200, {}, json.dumps({"issuer": self.forgejo_is})
        if path.startswith("/api/v1/user/applications/oauth2"):
            return self.forgejo(method, path, body)
        config = yaml.safe_load((self.base / "config.yml").read_text())
        given = config["auth"]["openid"]["providers"]["forgejo"]
        provider = {
            "key": "forgejo",
            "auth_url": f"{self.forgejo_is}/login/oauth/authorize",
        }
        auth = {
            "local": {"registration_enabled": False},
            "openid_connect": {
                "enabled": True,
                "providers": [provider] if given["authurl"] == self.forgejo_is else [],
            },
        }
        address = self.environment()["VIKUNJA_SERVICE_PUBLICURL"]
        return 200, {}, json.dumps({"frontend_url": address, "auth": auth})

    def forgejo(self, method: str, path: str, body: bytes) -> Answer:
        """The OAuth2 applications of the administrator. Forgejo shows a client's secret only when it is made."""
        if method == "DELETE":
            number = int(path.rsplit("/", 1)[1])
            self.applications = [a for a in self.applications if a["id"] != number]
            return 204, {}, ""
        if method == "POST":
            self.made += 1
            client = {"id": self.made, "client_id": f"client-{self.made}"}
            self.applications.append({**client, **json.loads(body)})
            return (
                201,
                {},
                json.dumps({**self.applications[-1], "client_secret": "word"}),
            )
        return 200, {}, json.dumps(self.applications)

    def run(self, *words: str, **variables: Any) -> Run:
        given = {
            "vikunja_base_dir": str(self.base),
            "vikunja_external_port": self.port,
            "vikunja_ready_retries": 2,
            "vikunja_ready_delay": 0,
            "vikunja_forgejo_login_enabled": True,
            "vikunja_host_network": True,
            "vikunja_forgejo_url": self.local,
            "vikunja_forgejo_admin_username": "admin",
            "vikunja_forgejo_admin_password": "one-run",
        }
        return Run(self, words, given | variables)
