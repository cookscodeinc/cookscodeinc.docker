# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exercise authenticated MCP discovery and cross-session memory acceptance."""

from __future__ import annotations

import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

SOURCE = (
    Path(__file__).resolve().parents[1]
    / "roles/docker_mcp_gateway/files/longmemory_acceptance.py"
)
SPEC = importlib.util.spec_from_file_location("longmemory_acceptance", SOURCE)
assert SPEC is not None and SPEC.loader is not None
MEMORY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MEMORY)
TOKEN = "synthetic-token-for-memory-acceptance"
PROJECT = "ai-stack-acceptance"


class Fixture:
    def __init__(self, *, deny_auth: bool = True, lose_memory: bool = False) -> None:
        self.deny_auth = deny_auth
        self.lose_memory = lose_memory
        self.sessions = 0
        self.active: set[str] = set()
        self.store: dict[str, str] = {}
        self.ingests = 0
        self.calls: list[tuple[str, str]] = []

        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_: object) -> None:
                pass

            def reply(self, status: int, value: object = None, sid: str = "") -> None:
                self.send_response(status)
                if sid:
                    self.send_header("Mcp-Session-Id", sid)
                if value is not None:
                    self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                if value is not None:
                    self.wfile.write(b"data: " + json.dumps(value).encode() + b"\n\n")

            def do_DELETE(self) -> None:
                fixture.active.discard(self.headers.get("Mcp-Session-Id", ""))
                self.reply(204)

            def do_POST(self) -> None:
                assert self.path == "/mcp"
                if (
                    fixture.deny_auth
                    and self.headers.get("Authorization") != "Bearer " + TOKEN
                ):
                    self.reply(401)
                    return
                message = json.loads(
                    self.rfile.read(int(self.headers["Content-Length"]))
                )
                method = message["method"]
                sid = self.headers.get("Mcp-Session-Id", "")
                if method == "initialize":
                    fixture.sessions += 1
                    sid = f"session-{fixture.sessions}"
                    fixture.active.add(sid)
                    result: Any = {"protocolVersion": "2025-03-26"}
                elif sid not in fixture.active:
                    self.reply(400)
                    return
                elif method == "notifications/initialized":
                    self.reply(202)
                    return
                elif method == "tools/list":
                    result = {
                        "tools": [
                            {"name": tool} for tool in sorted(MEMORY.REQUIRED_TOOLS)
                        ],
                    }
                else:
                    assert method == "tools/call"
                    name = message["params"]["name"]
                    arguments = message["params"]["arguments"]
                    assert arguments["project_id"] == PROJECT
                    fixture.calls.append((sid, name))
                    if name == "longmemory_ingest":
                        fixture.ingests += 1
                        fixture.store[PROJECT] = arguments["text"]
                        value: dict[str, Any] = {
                            "project_id": PROJECT,
                            "memory_id": "synthetic-id",
                        }
                    elif name == "longmemory_recall":
                        text = fixture.store.get(PROJECT, "")
                        if fixture.lose_memory and fixture.sessions > 1:
                            text = ""
                        value = {
                            "context": {"text": text},
                            "items": [{"node": {"id": "synthetic-id"}}] if text else [],
                        }
                    else:
                        value = {"project_id": PROJECT}
                    result = {"content": [{"type": "text", "text": json.dumps(value)}]}
                self.reply(
                    200, {"jsonrpc": "2.0", "id": message["id"], "result": result}, sid
                )

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def __enter__(self) -> Fixture:
        return self

    def __exit__(self, *_: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    @property
    def port(self) -> int:
        return self.server.server_address[1]


def test_fresh_and_repeat_acceptance() -> None:
    with Fixture() as fixture:
        first = MEMORY.verify(fixture.port, TOKEN, PROJECT)
        second = MEMORY.verify(fixture.port, TOKEN, PROJECT)
        assert first["cross_session_recall"] is True
        assert first["changed"] is True
        assert second["changed"] is False
        assert fixture.ingests == 1
        assert (
            len({sid for sid, name in fixture.calls if name == "longmemory_recall"})
            == 4
        )
        assert not fixture.active
        assert TOKEN not in json.dumps(first)


def test_rejects_unauthenticated_gateway() -> None:
    with Fixture(deny_auth=False) as fixture:
        with pytest.raises(MEMORY.AcceptanceError, match="Unauthenticated"):
            MEMORY.verify(fixture.port, TOKEN, PROJECT)
        assert fixture.ingests == 0


def test_rejects_missing_cross_session_memory() -> None:
    with Fixture(lose_memory=True) as fixture:
        with pytest.raises(MEMORY.AcceptanceError, match="not recalled"):
            MEMORY.verify(fixture.port, TOKEN, PROJECT)


def test_rejects_noncanonical_project_before_network() -> None:
    with pytest.raises(MEMORY.AcceptanceError, match="Invalid canary project"):
        MEMORY.verify(1, TOKEN, "../private")
