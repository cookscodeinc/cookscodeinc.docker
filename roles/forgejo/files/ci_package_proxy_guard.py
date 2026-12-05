#!/usr/bin/python3
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reconcile exactly two nftables exceptions for the CI package proxy.

Modelled on the CI relay guard. It verifies the dedicated CI guest (by libvirt
UUID), its isolated no-forward bridge and the existing guard table with its
drop rules, then inserts (or removes) only two tagged accept rules:
guest -> host:PORT (new/established) and host:PORT -> guest (replies). It never
changes the relay's rules or the drop rules. Output is one JSON line.

Usage: ci_package_proxy_guard.py UUID PORT inspect|apply|remove
"""

import ipaddress
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from typing import Any

NAME = "agent-forgejo-ci-runner"
BRIDGE = "virbr-forgejoci"
TABLE = "cookscodeinc_agent_guard_virbr_forgejoci"
TAGS = {
    "input": "forgejo-ci-package-proxy-request",
    "output": "forgejo-ci-package-proxy-reply",
}


def run(*args: str, data: str | None = None) -> str:
    return subprocess.check_output(args, input=data, text=True, timeout=20)


def require(value: object, message: str) -> None:
    if not value:
        raise ValueError(message)


def network_addresses() -> tuple[str, str]:
    """Return (host, guest) for the isolated CI network, validating its shape."""
    network = ET.fromstring(run("virsh", "-c", "qemu:///system", "net-dumpxml", NAME))
    bridge = network.find("bridge")
    require(
        bridge is not None
        and bridge.get("name") == BRIDGE
        and network.find("forward") is None,
        "Unexpected CI network",
    )
    elem = network.find("ip")
    require(elem is not None, "CI network has no address")
    assert elem is not None
    addr = ipaddress.IPv4Interface(f"{elem.get('address')}/{elem.get('prefix')}")
    require(
        addr.network.subnet_of(ipaddress.IPv4Network("192.168.253.0/24"))
        and addr.network.prefixlen == 28
        and addr.ip == addr.network.network_address + 1,
        "Unexpected CIDR",
    )
    return str(addr.ip), str(addr.ip + 1)


def expected_rules(host: str, guest: str, port: int) -> dict[str, str]:
    return {
        "input": (
            f'insert rule inet {TABLE} input iifname "{BRIDGE}" ip saddr {guest} '
            f"ip daddr {host} tcp dport {port} ct state {{ new, established }} "
            f'ct direction original accept comment "{TAGS["input"]}"'
        ),
        "output": (
            f'insert rule inet {TABLE} output oifname "{BRIDGE}" ip saddr {host} '
            f"ip daddr {guest} tcp sport {port} ct state established "
            f'ct direction reply accept comment "{TAGS["output"]}"'
        ),
    }


def plan(
    rules: list[dict[str, Any]], host: str, guest: str, port: int, operation: str
) -> list[str]:
    """Return the nft commands needed; validate existing tagged rules exactly."""
    expected = expected_rules(host, guest, port)
    commands = []
    for chain, tag in TAGS.items():
        existing = [
            item["rule"]
            for item in rules
            if "rule" in item and item["rule"].get("chain") == chain
        ]
        require(
            any(any("drop" in expr for expr in rule["expr"]) for rule in existing),
            "Missing deny guard",
        )
        marked = [rule for rule in existing if rule.get("comment") == tag]
        require(len(marked) <= 1, "Duplicate package proxy rule")
        if marked:
            detail = json.dumps(marked[0]["expr"], sort_keys=True)
            require(
                all(value in detail for value in (host, guest, BRIDGE, str(port)))
                and "accept" in detail,
                "Unexpected prior package proxy rule",
            )
        if operation == "apply" and not marked:
            commands.append(expected[chain])
        if operation == "remove" and marked:
            commands.append(
                f"delete rule inet {TABLE} {chain} handle {marked[0]['handle']}"
            )
    return commands


def main(argv: list[str]) -> int:
    require(
        len(argv) == 3 and argv[2] in ("inspect", "apply", "remove"),
        "Expected UUID, PORT and inspect|apply|remove",
    )
    expected_uuid, port, operation = argv[0], int(argv[1]), argv[2]
    require(0 < port < 65536, "Invalid port")
    actual = run("virsh", "-c", "qemu:///system", "domuuid", NAME).strip()
    require(actual == expected_uuid, "Dedicated CI guest UUID changed")
    host, guest = network_addresses()
    rules = json.loads(run("nft", "-j", "list", "table", "inet", TABLE))["nftables"]
    commands = plan(rules, host, guest, port, operation)
    if commands and operation != "inspect":
        batch = "\n".join(commands) + "\n"
        run("nft", "--check", "--file", "-", data=batch)
        run("nft", "--file", "-", data=batch)
    print(
        json.dumps(
            {
                "guest_uuid": actual,
                "guest_ip": guest,
                "host_ip": host,
                "port": port,
                "operation": operation,
                "changed": bool(commands) and operation != "inspect",
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
