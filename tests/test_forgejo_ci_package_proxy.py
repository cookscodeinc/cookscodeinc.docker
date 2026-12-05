# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""CI package proxy and its firewall guard, exercised on local sockets and fixtures."""

import asyncio
import json
import runpy
from pathlib import Path
from typing import Any

import pytest

FILES = Path(__file__).resolve().parents[1] / "roles" / "forgejo" / "files"
PROXY = runpy.run_path(str(FILES / "ci_package_proxy.py"), run_name="proxy_under_test")
GUARD = runpy.run_path(str(FILES / "ci_package_proxy_guard.py"), run_name="guard_test")
CONFIG: dict[str, Any] = {
    "listen_address": "127.0.0.1",
    "listen_port": 3128,
    "allowed_hosts": ["pypi.org", "files.pythonhosted.org", "registry.npmjs.org"],
    "allowed_ports": [443],
    "allowed_clients": ["127.0.0.1"],
}


async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(1024):
        writer.write(data)
        await writer.drain()
    writer.close()


async def exchange(
    request: bytes,
    config: dict[str, Any] | None = None,
    addresses: tuple[str, ...] = ("151.101.0.223",),
    permit: Any = None,
    payload: bytes = b"",
) -> tuple[bytes, list[dict[str, Any]], list[tuple[str, int]]]:
    """Run one request through a live proxy; return (response, log, upstream opens)."""
    upstream = await asyncio.start_server(echo, "127.0.0.1", 0)
    up_port = upstream.sockets[0].getsockname()[1]
    opened: list[tuple[str, int]] = []
    records: list[dict[str, Any]] = []

    async def resolver(host: str, port: int) -> list[str]:
        return list(addresses)

    async def opener(address: str, port: int) -> Any:
        opened.append((address, port))
        return await asyncio.open_connection("127.0.0.1", up_port)

    kwargs: dict[str, Any] = {
        "resolver": resolver,
        "opener": opener,
        "log": records.append,
    }
    if permit is not None:
        kwargs["permit_address"] = permit
    proxy = PROXY["Proxy"](PROXY["Policy"](config or CONFIG), **kwargs)
    server = await asyncio.start_server(proxy.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(request)
    await writer.drain()
    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
    body = b""
    if head.startswith(b"HTTP/1.1 200") and payload:
        writer.write(payload)
        await writer.drain()
        body = await asyncio.wait_for(reader.readexactly(len(payload)), 5)
    writer.close()
    await asyncio.sleep(0.05)
    server.close()
    upstream.close()
    return head + body, records, opened


def run(coro: Any) -> Any:
    return asyncio.run(coro)


CONNECT = b"CONNECT pypi.org:443 HTTP/1.1\r\nHost: pypi.org:443\r\n\r\n"


def test_tunnels_to_an_allowlisted_registry() -> None:
    response, records, opened = run(exchange(CONNECT, payload=b"tls-bytes"))
    assert response.startswith(b"HTTP/1.1 200")
    assert response.endswith(b"tls-bytes")
    assert opened == [("151.101.0.223", 443)]
    assert records[0]["result"] == "tunnel" and records[0]["host"] == "pypi.org"


@pytest.mark.parametrize(
    ("request_line", "status"),
    [
        (b"CONNECT example.com:443 HTTP/1.1\r\n\r\n", b"403"),
        (b"CONNECT pypi.org.evil.example:443 HTTP/1.1\r\n\r\n", b"403"),
        (b"CONNECT evil-pypi.org:443 HTTP/1.1\r\n\r\n", b"403"),
        (b"CONNECT pypi.org:22 HTTP/1.1\r\n\r\n", b"403"),
        (b"GET http://pypi.org/ HTTP/1.1\r\nHost: pypi.org\r\n\r\n", b"405"),
        (b"CONNECT 151.101.0.223:443 HTTP/1.1\r\n\r\n", b"403"),
    ],
)
def test_refuses_anything_but_allowlisted_connect(
    request_line: bytes, status: bytes
) -> None:
    response, records, opened = run(exchange(request_line))
    assert response.split(b" ")[1] == status
    assert opened == [] and records[0]["result"] == "refused"


def test_refuses_clients_other_than_the_ci_guest() -> None:
    config = {**CONFIG, "allowed_clients": ["192.0.2.66"]}
    response, _, opened = run(exchange(CONNECT, config=config))
    assert b" 403 " in response and opened == []


@pytest.mark.parametrize(
    "addresses",
    [
        ("127.0.0.1",),
        ("192.168.253.65",),
        ("10.0.0.5",),
        ("151.101.0.223", "172.16.0.1"),
    ],
)
def test_refuses_registry_names_resolving_to_private_addresses(
    addresses: tuple[str, ...],
) -> None:
    # The real global-address check is used here (no permit override).
    response, records, opened = run(exchange(CONNECT, addresses=addresses))
    assert b" 403 " in response and opened == []
    assert "non-public" in records[0]["reason"]


def test_global_address_check() -> None:
    assert PROXY["global_address"]("151.101.0.223")
    for address in (
        "127.0.0.1",
        "10.1.2.3",
        "192.168.253.66",
        "169.254.1.1",
        "::1",
        "224.0.0.1",
    ):
        assert not PROXY["global_address"](address)


@pytest.mark.parametrize(
    "change",
    [
        {"allowed_hosts": []},
        {"allowed_hosts": ["*.pypi.org"]},
        {"allowed_hosts": ["pypi.org:443"]},
        {"allowed_ports": [0]},
        {"allowed_ports": ["443"]},
        {"allowed_clients": []},
        {"allowed_clients": ["not-an-ip"]},
    ],
)
def test_rejects_unsafe_configuration(change: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        PROXY["Policy"]({**CONFIG, **change})


def test_validate_mode(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(CONFIG), encoding="utf-8")
    assert PROXY["main"](["--config", str(path), "--validate"]) == 0
    assert '"validated"' in capsys.readouterr().out


HOST, GUEST, PORT = "192.168.253.65", "192.168.253.66", 3128
DROP = {"rule": {"chain": "input", "expr": [{"drop": None}], "handle": 1}}
DROP_OUT = {"rule": {"chain": "output", "expr": [{"drop": None}], "handle": 2}}


def tagged(chain: str, handle: int, port: int = PORT) -> dict[str, Any]:
    expr = [{"match": [GUARD["BRIDGE"], GUEST, HOST, port]}, {"accept": None}]
    return {
        "rule": {
            "chain": chain,
            "expr": json.loads(json.dumps(expr)),
            "handle": handle,
            "comment": GUARD["TAGS"][chain],
        }
    }


def test_guard_inserts_two_exact_rules_when_missing() -> None:
    commands = GUARD["plan"]([DROP, DROP_OUT], HOST, GUEST, PORT, "apply")
    assert len(commands) == 2
    assert all(
        c.startswith("insert rule inet") and "accept comment" in c for c in commands
    )
    assert f"tcp dport {PORT}" in commands[0] and f"tcp sport {PORT}" in commands[1]
    assert GUEST in commands[0] and HOST in commands[0]


def test_guard_is_idempotent_and_removes_only_its_own_rules() -> None:
    rules = [DROP, DROP_OUT, tagged("input", 7), tagged("output", 8)]
    assert GUARD["plan"](rules, HOST, GUEST, PORT, "apply") == []
    removal = GUARD["plan"](rules, HOST, GUEST, PORT, "remove")
    assert removal == [
        f"delete rule inet {GUARD['TABLE']} input handle 7",
        f"delete rule inet {GUARD['TABLE']} output handle 8",
    ]
    relay = {
        "rule": {**tagged("input", 3)["rule"], "comment": "forgejo-ci-relay-request"}
    }
    assert GUARD["plan"]([DROP, DROP_OUT, relay], HOST, GUEST, PORT, "remove") == []


def test_guard_refuses_without_drop_rules() -> None:
    with pytest.raises(ValueError, match="deny guard"):
        GUARD["plan"]([], HOST, GUEST, PORT, "apply")


def test_guard_refuses_duplicate_or_unexpected_prior_rules() -> None:
    with pytest.raises(ValueError, match="Duplicate"):
        GUARD["plan"](
            [DROP, DROP_OUT, tagged("input", 7), tagged("input", 9)],
            HOST,
            GUEST,
            PORT,
            "apply",
        )
    with pytest.raises(ValueError, match="Unexpected prior"):
        GUARD["plan"](
            [DROP, DROP_OUT, tagged("input", 7, port=9999)], HOST, GUEST, PORT, "apply"
        )


def test_guard_validates_guest_identity_and_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    xml = (
        "<network><name>agent-forgejo-ci-runner</name><bridge name='virbr-forgejoci'/>"
        "<ip address='192.168.253.65' prefix='28'/></network>"
    )
    calls: list[tuple[str, ...]] = []

    def fake_run(*args: str, data: str | None = None) -> str:
        calls.append(args)
        if "domuuid" in args:
            return "03e7b3a3-071a-4df1-b2e3-2613f75aeed4\n"
        if "net-dumpxml" in args:
            return xml
        if args[:2] == ("nft", "-j"):
            return json.dumps({"nftables": [DROP, DROP_OUT]})
        return ""

    main = GUARD["main"]
    main.__globals__["run"] = fake_run
    try:
        assert main(["03e7b3a3-071a-4df1-b2e3-2613f75aeed4", "3128", "apply"]) == 0
        assert any(call[:2] == ("nft", "--file") for call in calls)
        with pytest.raises(ValueError, match="UUID"):
            main(["00000000-0000-0000-0000-000000000000", "3128", "apply"])
        xml = xml.replace("<bridge", "<forward mode='nat'/><bridge")
        with pytest.raises(ValueError, match="Unexpected CI network"):
            main(["03e7b3a3-071a-4df1-b2e3-2613f75aeed4", "3128", "inspect"])
    finally:
        main.__globals__["run"] = GUARD["run"]
