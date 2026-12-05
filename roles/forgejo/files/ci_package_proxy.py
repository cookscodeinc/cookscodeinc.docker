#!/usr/bin/python3
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Allowlisted HTTPS CONNECT proxy for the isolated Forgejo CI guest.

CI job containers have no route to the internet. This proxy, listening only on
the host side of the isolated CI bridge, lets them reach package registries
(PyPI, npm, RubyGems by default) and nothing else:

* only ``CONNECT <allowlisted host>:<allowed port>``; plain HTTP is refused;
* the destination name must match the allowlist exactly (no wildcards);
* the proxy resolves the name itself and refuses any address that is not
  globally routable, so a registry name can never be pointed at the host,
  the LAN or the CI guest;
* only the configured CI guest address may connect;
* TLS stays end to end; the proxy never sees or alters content.

Each connection is logged as one JSON line (client, host, result, bytes).
"""

import argparse
import asyncio
import ipaddress
import json
import re
import socket
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

MAX_HEAD = 8192
HEAD_TIMEOUT = 10.0
CONNECT_TIMEOUT = 10.0
HOST = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+\Z"
)
REQUEST = re.compile(rb"CONNECT ([A-Za-z0-9.-]{1,253}):([0-9]{1,5}) HTTP/1\.[01]\r\n")

Resolver = Callable[[str, int], Awaitable[list[str]]]
Opener = Callable[
    [str, int], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]
]


class RefusedError(ValueError):
    """A request the policy does not permit; answered with an HTTP error."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status


def global_address(address: str) -> bool:
    """Accept only publicly routable unicast addresses."""
    ip = ipaddress.ip_address(address)
    return bool(ip.is_global) and not ip.is_multicast


class Policy:
    """Validated proxy configuration."""

    def __init__(self, config: dict[str, Any]) -> None:
        hosts = config.get("allowed_hosts")
        if not isinstance(hosts, list) or not hosts:
            raise ValueError("allowed_hosts must be a non-empty list")
        self.hosts = {str(host).lower() for host in hosts}
        if not all(HOST.fullmatch(host) for host in self.hosts):
            raise ValueError("allowed_hosts must be exact DNS names")
        ports = config.get("allowed_ports", [443])
        if not (
            isinstance(ports, list)
            and ports
            and all(type(port) is int and 0 < port < 65536 for port in ports)
        ):
            raise ValueError("allowed_ports must be a list of TCP ports")
        self.ports = set(ports)
        clients = config.get("allowed_clients")
        if not isinstance(clients, list) or not clients:
            raise ValueError("allowed_clients must be a non-empty list")
        self.clients = {str(ipaddress.ip_address(client)) for client in clients}
        self.listen = str(ipaddress.ip_address(config["listen_address"]))
        self.port = int(config["listen_port"])
        self.max_clients = int(config.get("max_clients", 64))
        self.idle = float(config.get("idle_timeout", 300))

    def check(self, client: str, head: bytes) -> tuple[str, int]:
        """Return the permitted destination or raise RefusedError."""
        if client not in self.clients:
            raise RefusedError(403, "client not allowed")
        match = REQUEST.match(head)
        if match is None:
            raise RefusedError(405, "only CONNECT is supported")
        host, port = match.group(1).decode().lower().rstrip("."), int(match.group(2))
        if host not in self.hosts:
            raise RefusedError(403, "destination not allowed")
        if port not in self.ports:
            raise RefusedError(403, "port not allowed")
        return host, port


async def system_resolver(host: str, port: int) -> list[str]:
    """Resolve with the host resolver; return unique addresses in order."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    seen: list[str] = []
    for info in infos:
        address = str(info[4][0])
        if address not in seen:
            seen.append(address)
    return seen


async def system_opener(
    address: str, port: int
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    return await asyncio.open_connection(address, port)


async def pipe(
    source: asyncio.StreamReader, sink: asyncio.StreamWriter, idle: float
) -> int:
    """Copy one direction until EOF or idle timeout; return bytes copied."""
    total = 0
    try:
        while True:
            chunk = await asyncio.wait_for(source.read(65536), idle)
            if not chunk:
                break
            sink.write(chunk)
            await sink.drain()
            total += len(chunk)
    except (TimeoutError, ConnectionError):
        pass
    finally:
        try:
            if sink.can_write_eof():
                sink.write_eof()
        except (OSError, RuntimeError):
            pass
    return total


async def read_head(reader: asyncio.StreamReader) -> bytes:
    """Read the request head, bounded in size and time."""
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEAD_TIMEOUT)
    except asyncio.LimitOverrunError as error:
        raise RefusedError(431, "request head too large") from error
    except (TimeoutError, asyncio.IncompleteReadError) as error:
        raise RefusedError(400, "incomplete request") from error
    if len(head) > MAX_HEAD:
        raise RefusedError(431, "request head too large")
    return head


class Proxy:
    """One listening proxy instance."""

    def __init__(
        self,
        policy: Policy,
        resolver: Resolver = system_resolver,
        opener: Opener = system_opener,
        permit_address: Callable[[str], bool] = global_address,
        log: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.policy, self.resolver, self.opener = policy, resolver, opener
        self.permit_address = permit_address
        self.log = log or (lambda record: print(json.dumps(record), flush=True))
        self.slots = asyncio.Semaphore(policy.max_clients)

    async def connect(
        self, host: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        try:
            addresses = await asyncio.wait_for(
                self.resolver(host, port), CONNECT_TIMEOUT
            )
        except (TimeoutError, OSError) as error:
            raise RefusedError(502, "resolution failed") from error
        if not addresses or not all(self.permit_address(a) for a in addresses):
            raise RefusedError(403, "destination resolves to a non-public address")
        for address in addresses:
            try:
                return await asyncio.wait_for(
                    self.opener(address, port), CONNECT_TIMEOUT
                )
            except (TimeoutError, OSError):
                continue
        raise RefusedError(502, "upstream unreachable")

    async def handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer = writer.get_extra_info("peername") or ("", 0)
        record: dict[str, Any] = {"client": peer[0], "started": time.time()}
        async with self.slots:
            try:
                host, port = self.policy.check(peer[0], await read_head(reader))
                record["host"], record["port"] = host, port
                up_reader, up_writer = await self.connect(host, port)
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                sent, received = await asyncio.gather(
                    pipe(reader, up_writer, self.policy.idle),
                    pipe(up_reader, writer, self.policy.idle),
                )
                record.update(result="tunnel", sent=sent, received=received)
                up_writer.close()
            except RefusedError as refused:
                record.update(
                    result="refused", status=refused.status, reason=str(refused)
                )
                writer.write(
                    f"HTTP/1.1 {refused.status} RefusedError\r\n"
                    "Connection: close\r\nContent-Length: 0\r\n\r\n".encode()
                )
                try:
                    await writer.drain()
                except ConnectionError:
                    pass
            finally:
                writer.close()
                self.log(record)

    async def serve(self) -> None:
        server = await asyncio.start_server(
            self.handle,
            self.policy.listen,
            self.policy.port,
            limit=MAX_HEAD,
            reuse_address=True,
        )
        async with server:
            await server.serve_forever()


def load(path: Path) -> Policy:
    return Policy(json.loads(path.read_text(encoding="utf-8")))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--config", default="/etc/cookscodeinc-forgejo-ci-package-proxy/config.json"
    )
    parser.add_argument("--validate", action="store_true")
    args = parser.parse_args(argv)
    policy = load(Path(args.config))
    if args.validate:
        print(json.dumps({"action": "validated", "hosts": sorted(policy.hosts)}))
        return 0
    asyncio.run(Proxy(policy).serve())
    return 0


if __name__ == "__main__":
    sys.exit(main())
