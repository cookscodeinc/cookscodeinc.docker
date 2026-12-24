# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Small loopback-only Forgejo API client shared by the organizations and file_mirror entry points.

Requests go to 127.0.0.1 on the given port only, never follow redirects and never log credentials. JSON calls are
limited to /api/v1/; package uploads stream a file to /api/packages/ without reading it into memory.
"""

import base64
import hashlib
import http.client
import json
import re
from pathlib import Path
from typing import Any

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
CHUNK = 1024 * 1024


class ApiError(ValueError):
    """A refused or unexpected API answer."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ApiError(message)


def validate_name(name: Any, what: str = "name") -> str:
    require(
        isinstance(name, str)
        and NAME.fullmatch(name) is not None
        and name not in (".", ".."),
        f"Invalid {what}: {name!r}",
    )
    return name


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


class Api:
    """Basic-authenticated requests to the local Forgejo."""

    def __init__(
        self, port: int, username: str, password: str, timeout: int = 30
    ) -> None:
        require(isinstance(port, int) and 1 <= port <= 65535, "Invalid local port")
        require(bool(username) and bool(password), "Missing credentials")
        self.port = port
        self.timeout = timeout
        self.auth = (
            "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
        )

    def _connection(self, timeout: int | None = None) -> http.client.HTTPConnection:
        return http.client.HTTPConnection(
            "127.0.0.1", self.port, timeout=timeout or self.timeout
        )

    def json(
        self,
        method: str,
        path: str,
        expected: set[int],
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, Any]:
        require(
            path.startswith("/api/v1/") and not any(c in path for c in "\r\n "),
            "Invalid API path",
        )
        conn = self._connection()
        try:
            conn.request(
                method,
                path,
                body=None if payload is None else json.dumps(payload),
                headers={
                    "Authorization": self.auth,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "Connection": "close",
                },
            )
            response = conn.getresponse()
            raw = response.read(1048577)
            require(
                response.status in expected,
                f"Unexpected answer {response.status} for {method} {path}",
            )
            require(len(raw) <= 1048576, "Answer too large")
            return response.status, json.loads(raw) if raw else None
        finally:
            conn.close()

    def upload(self, path: str, source: Path, timeout: int) -> int:
        """PUT a file to a package path, streamed; returns the HTTP status."""
        require(
            path.startswith("/api/packages/") and not any(c in path for c in "\r\n "),
            "Invalid package path",
        )
        size = source.stat().st_size
        conn = self._connection(timeout)
        try:
            conn.putrequest("PUT", path)
            conn.putheader("Authorization", self.auth)
            conn.putheader("Content-Type", "application/octet-stream")
            conn.putheader("Content-Length", str(size))
            conn.putheader("Connection", "close")
            conn.endheaders()
            with source.open("rb") as stream:
                for block in iter(lambda: stream.read(CHUNK), b""):
                    conn.send(block)
            response = conn.getresponse()
            response.read(65536)
            return response.status
        finally:
            conn.close()
