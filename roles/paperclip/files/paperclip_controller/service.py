# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Loopback-only authenticated controller acceptance service.

Only a fixed controller-integrity probe is implemented. This module never
dispatches an agent, executes caller-supplied code, or accepts real work.
"""

import argparse
import fcntl
import hmac
import json
import os
import re
import secrets
import sqlite3
import stat
import time
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from .controller_run_contract import (
    TERMINAL,
    Admission,
    State,
    identity,
    require,
    terminal_http_result,
)
from .controller_run_store import Store
from .office_status import OfficeStatus

MAX_REQUEST = 16384
PROBE = "/v1/controller-probe"


def decode_object(data: bytes) -> dict[str, Any]:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            require(key not in result, "Duplicate JSON key")
            result[key] = value
        return result

    obj = json.loads(data.decode("utf-8"), object_pairs_hook=pairs)
    if not isinstance(obj, dict):
        raise ValueError("Require JSON object")
    return obj


def private_bytes(path: Path, limit: int) -> bytes:
    require(
        path.is_absolute() and path.resolve() == path, "Require canonical private file"
    )
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600,
            "Require owner-only regular file",
        )
        data = stream.read(limit + 1)
        require(len(data) <= limit, "Private file too large")
        return data


def load_registry(path: Path) -> dict[str, str]:
    obj = decode_object(private_bytes(path, MAX_REQUEST))
    require(0 < len(obj) <= 128, "Invalid registry size")
    require(
        all(identity(key) and identity(value) for key, value in obj.items()),
        "Invalid registry identity",
    )
    return obj


def load_token(path: Path) -> str:
    token = private_bytes(path, 65).decode("ascii").rstrip("\n")
    require(
        re.fullmatch(r"[0-9a-f]{64}", token) is not None, "Invalid controller token"
    )
    return token


def tick() -> int:
    return int(time.monotonic())


class Controller:
    """One process owns the durable state; pending prior runs expire on restart."""

    def __init__(
        self,
        directory: Path,
        registry: dict[str, str],
        token: str,
        office: OfficeStatus | None = None,
    ) -> None:
        require(
            directory.is_absolute() and directory.resolve() == directory,
            "Noncanonical state directory",
        )
        info = directory.lstat()
        require(
            stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o700,
            "Require private state directory",
        )
        require(
            0 < len(registry) <= 128
            and all(identity(k) and identity(v) for k, v in registry.items()),
            "Invalid registry",
        )
        require(re.fullmatch(r"[0-9a-f]{64}", token) is not None, "Invalid token")
        self.registry = dict(registry)
        self.token = token
        require(
            office is None or set(office.aliases) <= set(registry),
            "Office alias not in controller registry",
        )
        self.office = office
        self.lock_fd = os.open(
            directory / "controller.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        try:
            lock = os.fstat(self.lock_fd)
            require(
                stat.S_ISREG(lock.st_mode)
                and lock.st_uid == os.getuid()
                and lock.st_nlink == 1
                and stat.S_IMODE(lock.st_mode) == 0o600,
                "Unsafe controller lock",
            )
            fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.store = Store(directory, secrets.token_hex(16))
            self.store.recover(tick())
            if self.office is not None:
                self.office.open()
        except BaseException:
            os.close(self.lock_fd)
            raise

    def close(self) -> None:
        if self.office is not None:
            self.office.close()
        os.close(self.lock_fd)

    def authorize(self, headers: list[str]) -> bool:
        return len(headers) == 1 and hmac.compare_digest(
            headers[0].encode("utf-8"), ("Bearer " + self.token).encode("ascii")
        )

    def probe(self, request: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        require(
            set(request) == {"agentId", "runId", "fixture"}, "Unknown request fields"
        )
        agent, run_id = request["agentId"], request["runId"]
        require(
            identity(agent) and identity(run_id) and request["fixture"] == "synthetic",
            "Only registered controller probes are supported",
        )
        require(agent in self.registry, "Unknown registered agent")
        now = tick()
        previous = self.store.get(run_id, now, agent)
        deadline = previous.deadline if previous is not None else now + 30
        run = self.store.admit(
            self.registry,
            Admission(agent, run_id, {"fixture": "synthetic"}),
            now,
            deadline,
        )
        if run.state not in TERMINAL:
            if self.office is not None:
                self.office.publish(run)
            # Never resume a partially executed job, even in the same process.
            if run.state == State.RUNNING:
                run = self.store.advance(run_id, agent, State.FAILED, tick())
            else:
                run = self.store.advance(run_id, agent, State.RUNNING, tick())
                if run.state == State.RUNNING:
                    if self.office is not None:
                        self.office.publish(run)
                    try:
                        self.store.check_health()
                        digest = sha256(
                            (
                                "controller-integrity:"
                                + run.run_id
                                + ":"
                                + run.request_digest
                            ).encode()
                        ).hexdigest()
                    except (ValueError, OSError, sqlite3.Error):
                        run = self.store.advance(run_id, agent, State.FAILED, tick())
                    else:
                        run = self.store.advance(
                            run_id, agent, State.SUCCEEDED, tick(), digest
                        )
        # Return a success code only after the terminal result is committed.
        verified = self.store.get(run_id, tick(), agent)
        require(
            verified is not None and verified == run, "Terminal result not verified"
        )
        if self.office is not None and (
            previous is None or previous.state not in TERMINAL
        ):
            self.office.publish(run)
        status = terminal_http_result(run)
        return status, {
            "runId": run.run_id,
            "state": run.state.value,
            "probe": "controller-integrity",
            "workerAuthorized": False,
        }


class ProbeServer(HTTPServer):
    def __init__(self, address: tuple[str, int], controller: Controller) -> None:
        require(address[0] == "127.0.0.1", "Only IPv4 loopback is supported")
        self.controller = controller
        super().__init__(address, Handler)

    def get_request(self) -> Any:
        request, address = super().get_request()
        request.settimeout(5)
        return request, address


class Handler(BaseHTTPRequestHandler):
    server: ProbeServer
    protocol_version = "HTTP/1.0"

    def log_message(self, message_format: str, *args: Any) -> None:
        # No URLs, caller input, credentials or request headers in logs.
        return

    def reply(self, status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
        self.close_connection = True

    def do_POST(self) -> None:
        if self.path != PROBE:
            self.reply(404, {"error": "unsupported endpoint"})
            return
        if not self.server.controller.authorize(
            self.headers.get_all("Authorization") or []
        ):
            self.reply(401, {"error": "unauthorized"})
            return
        lengths = self.headers.get_all("Content-Length") or []
        if (
            self.headers.get_all("Transfer-Encoding")
            or len(lengths) != 1
            or re.fullmatch(r"[0-9]{1,5}", lengths[0]) is None
            or not 0 < int(lengths[0]) <= MAX_REQUEST
            or self.headers.get_all("Content-Type") != ["application/json"]
        ):
            self.reply(400, {"error": "invalid request framing"})
            return
        try:
            size = int(lengths[0])
            data = self.rfile.read(size)
            require(len(data) == size, "Incomplete request")
            request = decode_object(data)
            status, body = self.server.controller.probe(request)
        except (ValueError, UnicodeError, RecursionError):
            status, body = 400, {"error": "rejected request"}
        except (OSError, sqlite3.Error):
            status, body = 503, {"error": "controller unavailable"}
        self.reply(status, body)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--port", type=int, default=3190)
    parser.add_argument("--accept-local-probe-only", action="store_true")
    args = parser.parse_args()
    require(args.accept_local_probe_only, "Explicit local probe approval required")
    require(os.getuid() != 0, "Run as an unprivileged user")
    require(1024 <= args.port <= 65535, "Invalid unprivileged port")
    os.umask(0o077)
    controller = Controller(
        args.state_dir, load_registry(args.registry), load_token(args.token_file)
    )
    try:
        with ProbeServer(("127.0.0.1", args.port), controller) as server:
            server.serve_forever()
    finally:
        controller.close()


if __name__ == "__main__":
    main()
