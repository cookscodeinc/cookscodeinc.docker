#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Verify the real authenticated LongMemory relay without exposing credentials."""

from __future__ import annotations

import fcntl
import hashlib
import http.client
import json
import os
import re
import stat
import sys
import time
from pathlib import Path
from typing import Any, cast

MAX_RESPONSE = 1024 * 1024
PROJECT = re.compile(r"[a-z0-9][a-z0-9_.-]{0,95}")
TOKEN = re.compile(r"[A-Za-z0-9_.~+/=-]{16,512}")
REQUIRED_TOOLS = {
    "longmemory_project_context",
    "longmemory_recall",
    "longmemory_ingest",
    "longmemory_remember_decision",
    "longmemory_update_task_state",
}
CANARY = "LongMemory AI stack acceptance canary: verified local semantic memory."


class AcceptanceError(RuntimeError):
    """A bounded, non-secret acceptance failure."""


def require(condition: object, reason: str) -> None:
    if not condition:
        raise AcceptanceError(reason)


def read_token(path: Path) -> str:
    """Read only the protected gateway token file."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "r", encoding="ascii") as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 0
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_nlink == 1
            and info.st_size <= 4096,
            "Unsafe gateway token file",
        )
        values = [
            line.removeprefix("MCP_GATEWAY_AUTH_TOKEN=")
            for line in stream.read(4097).splitlines()
            if line.startswith("MCP_GATEWAY_AUTH_TOKEN=")
        ]
    require(len(values) == 1 and TOKEN.fullmatch(values[0]), "Invalid gateway token")
    return values[0]


def read_reply(response: http.client.HTTPResponse, request_id: int) -> dict[str, Any]:
    """Read one matching JSON-RPC response, including bounded SSE."""
    if response.getheader("Content-Type", "").split(";", 1)[0] == "text/event-stream":
        remaining = MAX_RESPONSE
        event: list[bytes] = []
        while remaining > 0:
            line = response.readline(remaining + 1)
            remaining -= len(line)
            require(line and remaining >= 0, "Incomplete MCP event")
            if line.startswith(b"data:"):
                event.append(line[5:].removeprefix(b" ").rstrip(b"\r\n"))
            elif line in {b"\r\n", b"\n"} and event:
                result = json.loads(b"\n".join(event))
                if isinstance(result, dict) and result.get("id") == request_id:
                    return result
                event.clear()
        raise AcceptanceError("MCP event exceeded response limit")
    raw = response.read(MAX_RESPONSE + 1)
    require(len(raw) <= MAX_RESPONSE, "MCP response exceeded limit")
    result = json.loads(raw)
    require(
        isinstance(result, dict) and result.get("id") == request_id,
        "Invalid MCP response identity",
    )
    return cast(dict[str, Any], result)


class McpClient:
    """A fixed loopback-only client; never follow redirects or expose raw errors."""

    def __init__(self, port: int, token: str) -> None:
        require(type(port) is int and 1 <= port <= 65535, "Invalid MCP port")
        require(isinstance(token, str) and TOKEN.fullmatch(token), "Invalid MCP token")
        self.port = port
        self.token = token
        self.session: str | None = None
        self.protocol = "2025-03-26"
        self.ident = 0

    def request(
        self,
        message: dict[str, Any] | None,
        *,
        token: str | None,
        method: str = "POST",
    ) -> tuple[int, dict[str, Any] | None]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "MCP-Protocol-Version": self.protocol,
        }
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        try:
            connection.request(
                method,
                "/mcp",
                body=json.dumps(message).encode() if message is not None else None,
                headers=headers,
            )
            response = connection.getresponse()
            session = response.getheader("Mcp-Session-Id")
            if response.status == 200 and session:
                require(
                    re.fullmatch(r"[A-Za-z0-9_.:-]{1,256}", session),
                    "Invalid MCP session header",
                )
                self.session = session
            if response.status == 200 and message is not None and "id" in message:
                return response.status, read_reply(response, message["id"])
            return response.status, None
        finally:
            connection.close()

    def rpc(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.ident += 1
        status, reply = self.request(
            {
                "jsonrpc": "2.0",
                "id": self.ident,
                "method": method,
                "params": params,
            },
            token=self.token,
        )
        require(status == 200 and isinstance(reply, dict), "MCP request rejected")
        body = cast(dict[str, Any], reply)
        require("error" not in body, "MCP operation returned an error")
        result = body.get("result")
        require(isinstance(result, dict), "Invalid MCP result")
        return cast(dict[str, Any], result)

    def initialize(self, *, verify_auth: bool = False) -> None:
        params = {
            "protocolVersion": self.protocol,
            "capabilities": {},
            "clientInfo": {"name": "longmemory-ai-stack-acceptance", "version": "1.0"},
        }
        if verify_auth:
            message = {
                "jsonrpc": "2.0",
                "id": 0,
                "method": "initialize",
                "params": params,
            }
            for token in (None, "invalid-acceptance-token"):
                status, _ = self.request(message, token=token)
                require(
                    status in {401, 403},
                    "Unauthenticated gateway request was not denied",
                )
        result = self.rpc("initialize", params)
        protocol = result.get("protocolVersion")
        require(
            isinstance(protocol, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", protocol),
            "Invalid negotiated MCP protocol",
        )
        self.protocol = cast(str, protocol)
        status, _ = self.request(
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            token=self.token,
        )
        require(status in {200, 202, 204}, "MCP initialization notification rejected")

    def tools(self) -> set[str]:
        names: set[str] = set()
        params: dict[str, Any] = {}
        for _ in range(10):
            result = self.rpc("tools/list", params)
            tools = result.get("tools")
            require(isinstance(tools, list), "Invalid MCP tool catalog")
            names.update(
                item["name"]
                for item in cast(list[Any], tools)
                if isinstance(item, dict) and isinstance(item.get("name"), str)
            )
            cursor = result.get("nextCursor")
            if not cursor:
                return names
            require(
                isinstance(cursor, str) and len(cursor) <= 512, "Invalid MCP cursor"
            )
            params = {"cursor": cursor}
        raise AcceptanceError("MCP catalog pagination exceeded limit")

    def tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        require(name in REQUIRED_TOOLS, "Unapproved memory operation")
        result = self.rpc("tools/call", {"name": name, "arguments": arguments})
        require(not result.get("isError"), "LongMemory tool failed")
        content = result.get("content")
        require(
            isinstance(content, list)
            and len(content) == 1
            and isinstance(content[0], dict)
            and content[0].get("type") == "text"
            and isinstance(content[0].get("text"), str),
            "Unexpected LongMemory result format",
        )
        decoded = json.loads(cast(list[dict[str, Any]], content)[0]["text"])
        require(isinstance(decoded, dict), "Invalid LongMemory result")
        return cast(dict[str, Any], decoded)

    def close(self) -> None:
        if self.session:
            try:
                self.request(None, token=self.token, method="DELETE")
            finally:
                self.session = None

    def __enter__(self) -> McpClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def recalled_marker(result: dict[str, Any]) -> bool:
    context = result.get("context")
    return (
        isinstance(context, dict)
        and isinstance(context.get("text"), str)
        and CANARY in context["text"]
    )


def verify(port: int, token: str, project: str) -> dict[str, Any]:
    """Use one dedicated non-secret canary project, then verify an independent session."""
    require(
        isinstance(project, str) and PROJECT.fullmatch(project),
        "Invalid canary project",
    )
    recall = {
        "project_id": project,
        "query": CANARY,
        "mode": "associative",
        "token_budget": 1024,
    }
    memory_id = None
    changed = False
    with McpClient(port, token) as client:
        client.initialize(verify_auth=True)
        require(
            REQUIRED_TOOLS <= client.tools(), "Required LongMemory tools are missing"
        )
        client.tool(
            "longmemory_project_context",
            {
                "project_id": project,
                "task": CANARY,
                "mode": "planning",
                "token_budget": 1024,
            },
        )
        if not recalled_marker(client.tool("longmemory_recall", recall)):
            stored = client.tool(
                "longmemory_ingest",
                {
                    "project_id": project,
                    "text": CANARY,
                    "source": "ai-stack-acceptance",
                    "source_ref": "ai-stack-acceptance-v1",
                },
            )
            memory_id = stored.get("memory_id")
            require(
                stored.get("project_id") == project
                and isinstance(memory_id, str)
                and memory_id,
                "LongMemory canary write did not return a scoped receipt",
            )
            changed = True
    with McpClient(port, token) as client:
        client.initialize()
        result = client.tool("longmemory_recall", recall)
        require(
            recalled_marker(result),
            "LongMemory canary was not recalled in a new session",
        )
        if memory_id is not None:
            items = result.get("items")
            require(
                isinstance(items, list)
                and any(
                    isinstance(item, dict)
                    and isinstance(item.get("node"), dict)
                    and item["node"].get("id") == memory_id
                    for item in items
                ),
                "Recall did not contain the written memory ID",
            )
    return {
        "changed": changed,
        "authenticated": True,
        "tools_discovered": len(REQUIRED_TOOLS),
        "project_context": True,
        "cross_session_recall": True,
        "canary_sha256": hashlib.sha256(CANARY.encode()).hexdigest(),
    }


def main() -> int:
    """Consume a trusted Ansible request on stdin; print only a non-secret receipt."""
    try:
        config = json.loads(sys.stdin.read(4097))
        require(isinstance(config, dict), "Invalid acceptance configuration")
        require(
            set(config) == {"port", "token", "base_dir", "project"},
            "Invalid configuration fields",
        )
        base = Path(config["base_dir"])
        require(
            base.is_absolute() and base.name == "docker-mcp-gateway",
            "Invalid gateway directory",
        )
        info = base.lstat()
        require(
            stat.S_ISDIR(info.st_mode)
            and info.st_uid == 0
            and not info.st_mode & 0o022,
            "Unsafe gateway directory",
        )
        token = config["token"] or read_token(base / ".env")
        fd = os.open(
            base / ".longmemory-acceptance.lock",
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
            0o600,
        )
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            # Retry only readiness, before creating any canary memory.
            for attempt in range(12):
                try:
                    with McpClient(config["port"], token) as client:
                        client.initialize()
                    break
                except (OSError, AcceptanceError, http.client.HTTPException):
                    if attempt == 11:
                        raise
                    time.sleep(5)
            print(json.dumps(verify(config["port"], token, config["project"])))
        finally:
            os.close(fd)
        return 0
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AcceptanceError,
        http.client.HTTPException,
    ):
        print(
            "LongMemory authenticated acceptance failed; no credentials or memory content logged.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
