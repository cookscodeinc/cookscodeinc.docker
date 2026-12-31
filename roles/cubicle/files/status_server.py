# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only presentation of a trusted controller's public status aliases."""

import argparse
import json
import os
import re
import stat
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

MAX_JSON = 65536
MAX_ASSET = 2097152
STATUS = {
    "queued": "waiting",
    "running": "running",
    "succeeded": "idle",
    "failed": "error",
    "cancelled": "paused",
    "expired": "error",
    "awaiting_approval": "waiting",
    "offline": "paused",
    "idle": "idle",
}
ROLES = {
    "engineering": "Engineering",
    "security": "Security",
    "operations": "Operations",
}
ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .,'-]{0,63}")
IDENTITY = re.compile(r"[a-z0-9-]{1,64}")
ASSETS = {
    "/": "public/index.html",
    "/index.html": "public/index.html",
    "/LICENSE": "LICENSE",
    "/themes/index.json": "public/themes/index.json",
    **{
        f"/themes/{theme}.js": f"public/themes/{theme}.js"
        for theme in (
            "factory",
            "holding",
            "kit",
            "military",
            "plaza",
            "space",
            "warehouse",
        )
    },
}
CSP = (
    "default-src 'none'; script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "connect-src 'self'; font-src 'self' data:; media-src 'self' data:; "
    "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def read_file(path: Path, limit: int) -> bytes:
    require(path.parent.resolve() == path.parent, "Noncanonical file parent")
    parent = path.parent.lstat()
    require(
        stat.S_ISDIR(parent.st_mode) and not parent.st_mode & 0o022,
        "Unsafe file parent",
    )
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and info.st_uid == parent.st_uid
            and not info.st_mode & 0o022,
            "Unsafe status or asset file",
        )
        data = stream.read(limit + 1)
        require(len(data) <= limit, "File exceeds reviewed bounds")
        return data


def read_object(path: Path) -> dict[str, Any]:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            require(key not in result, "Duplicate JSON key")
            result[key] = value
        return result

    obj = json.loads(read_file(path, MAX_JSON), object_pairs_hook=pairs)
    if not isinstance(obj, dict):
        raise ValueError("Expected JSON object")
    return obj


def validate_registry(data: dict[str, Any]) -> None:
    require(set(data) == {"company", "agents"}, "Unexpected registry fields")
    require(
        isinstance(data["company"], str)
        and ALIAS.fullmatch(data["company"]) is not None,
        "Unsafe company alias",
    )
    agents = data["agents"]
    require(isinstance(agents, dict) and len(agents) <= 128, "Invalid registry size")
    for key, value in agents.items():
        require(IDENTITY.fullmatch(key) is not None, "Invalid public identity")
        require(
            isinstance(value, dict) and set(value) == {"name", "role"},
            "Unexpected agent fields",
        )
        require(
            isinstance(value["name"], str)
            and ALIAS.fullmatch(value["name"]) is not None,
            "Unsafe agent alias",
        )
        require(
            isinstance(value["role"], str) and value["role"] in ROLES, "Unknown role"
        )


def build_feed(
    registry: dict[str, Any], observations: dict[str, Any], now: int
) -> dict[str, Any]:
    validate_registry(registry)
    require(type(now) is int and now >= 0, "Invalid observation clock")
    agents = registry["agents"]
    require(set(observations) <= set(agents), "Unregistered observation")
    result = []
    for identity, entry in sorted(agents.items()):
        observation = observations.get(identity, {})
        if not isinstance(observation, dict):
            observation = {}
        stamp = observation.get("observed_at")
        state = observation.get("state")
        current = type(stamp) is int and 0 <= stamp <= now and now - stamp <= 30
        status = (
            STATUS.get(state, "paused")
            if current and isinstance(state, str)
            else "paused"
        )
        result.append(
            {
                "id": identity,
                "name": entry["name"],
                "role": ROLES[entry["role"]],
                "status": status,
            }
        )
    return {"company": registry["company"], "agents": result}


class OfficeServer(HTTPServer):
    def __init__(
        self,
        address: tuple[str, int],
        assets: Path,
        status: Path,
        public_port: int,
        allowed_hosts: tuple[str, ...] = (),
    ) -> None:
        self.assets = assets
        self.status = status
        self.hosts = {f"localhost:{public_port}", f"127.0.0.1:{public_port}"}
        self.registry = read_object(status / "registry.json")
        validate_registry(self.registry)
        # Read exact reviewed static paths before exposing a listener.
        self.static = {
            path: read_file(assets / filename, MAX_ASSET)
            for path, filename in ASSETS.items()
        }
        super().__init__(address, Handler)
        if public_port == 0:
            bound_port = self.server_address[1]
            self.hosts = {f"localhost:{bound_port}", f"127.0.0.1:{bound_port}"}
        # Names a TLS proxy passes on: a browser sends them without the default port.
        self.hosts |= set(allowed_hosts)

    def get_request(self) -> Any:
        conn, address = super().get_request()
        conn.settimeout(5)
        return conn, address

    def feed(self) -> dict[str, Any]:
        now = int(time.time())
        try:
            registry = read_object(self.status / "registry.json")
            validate_registry(registry)
            self.registry = registry
        except (OSError, ValueError, RecursionError):
            pass
        try:
            observations = read_object(self.status / "observations.json")
            return build_feed(self.registry, observations, now)
        except (OSError, ValueError, RecursionError):
            return build_feed(self.registry, {}, now)


class Handler(BaseHTTPRequestHandler):
    server: OfficeServer
    protocol_version = "HTTP/1.0"

    def log_message(self, message_format: str, *args: Any) -> None:
        return

    def reply(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        self.close_connection = True

    def json_reply(self, status: int, value: dict[str, Any]) -> None:
        self.reply(
            status,
            json.dumps(value, ensure_ascii=True, allow_nan=False).encode(),
            "application/json",
        )

    def do_GET(self) -> None:
        if (
            len(self.headers.get_all("Host") or []) != 1
            or self.headers.get("Host") not in self.server.hosts
        ):
            self.json_reply(403, {"error": "private office"})
            return
        try:
            url = urlsplit(self.path)
        except ValueError:
            self.json_reply(400, {"error": "invalid path"})
            return
        if (
            url.scheme
            or url.netloc
            or url.fragment
            or (url.query and url.path in ("/", "/index.html"))
        ):
            self.json_reply(404, {"error": "not found"})
            return
        if url.path == "/config.json":
            self.json_reply(
                200,
                {
                    "sources": [
                        {"kind": "feed", "label": "Agents", "path": "/api/feed/0"}
                    ],
                    "source": "feed",
                    "redact": True,
                    "version": "0.38.2",
                },
            )
        elif url.path in ("/api/feed", "/api/feed/0"):
            self.json_reply(200, self.server.feed())
        elif url.path in self.server.static:
            name = ASSETS[url.path]
            kind = (
                "text/html; charset=utf-8"
                if name.endswith(".html")
                else (
                    "text/javascript; charset=utf-8"
                    if name.endswith(".js")
                    else (
                        "application/json"
                        if name.endswith(".json")
                        else "text/plain; charset=utf-8"
                    )
                )
            )
            self.reply(200, self.server.static[url.path], kind)
        else:
            self.json_reply(404, {"error": "unsupported endpoint"})

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_POST(self) -> None:
        self.json_reply(405, {"error": "read-only office"})

    def do_PUT(self) -> None:
        self.do_POST()

    def do_PATCH(self) -> None:
        self.do_POST()

    def do_DELETE(self) -> None:
        self.do_POST()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--status", type=Path, required=True)
    parser.add_argument("--public-port", type=int, default=3200)
    parser.add_argument("--listen-port", type=int, default=8080)
    parser.add_argument("--allowed-host", action="append", default=[])
    args = parser.parse_args()
    require(os.getuid() != 0, "Require unprivileged renderer")
    require(
        1024 <= args.public_port <= 65535 and 1024 <= args.listen_port <= 65535,
        "Invalid port",
    )
    with OfficeServer(
        ("0.0.0.0", args.listen_port),
        args.assets,
        args.status,
        args.public_port,
        tuple(args.allowed_host),
    ) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
