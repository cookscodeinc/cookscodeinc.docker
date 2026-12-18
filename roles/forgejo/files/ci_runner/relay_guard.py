# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reconcile exactly the two tagged accept rules of the CI guest's relay in its network guard.

Usage: relay_guard.py NAME BRIDGE TABLE PORT GUEST_UUID inspect|apply|remove

Checks the exact guest UUID, the bridge, a network without forwarding and the guard's existing drop rules
(never changed), then adds (apply) or deletes (remove) only the two rules tagged forgejo-ci-relay-request and
forgejo-ci-relay-reply. Prints JSON: guest_uuid, host_ip, guest_ip, port, changed, pending.
"""

import ipaddress
import json
import subprocess
import sys
import xml.etree.ElementTree as ET

TAGS = {"input": "forgejo-ci-relay-request", "output": "forgejo-ci-relay-reply"}


def run(*args, data=None):
    return subprocess.check_output(args, input=data, text=True, timeout=20)


def require(value, message):
    if not value:
        raise ValueError(message)


def expected_rules(table, bridge, host, guest, port):
    return {
        "input": f'insert rule inet {table} input iifname "{bridge}" ip saddr {guest} ip daddr {host} '
        f'tcp dport {port} ct state {{ new, established }} ct direction original accept comment "{TAGS["input"]}"',
        "output": f'insert rule inet {table} output oifname "{bridge}" ip saddr {host} ip daddr {guest} '
        f'tcp sport {port} ct state established ct direction reply accept comment "{TAGS["output"]}"',
    }


def main(args):
    name, bridge, table, port, expected_uuid, operation = args
    actual = run("virsh", "-c", "qemu:///system", "domuuid", name).strip()
    require(actual == expected_uuid, "The CI guest's UUID changed")
    network = ET.fromstring(run("virsh", "-c", "qemu:///system", "net-dumpxml", name))
    require(network.find("bridge").get("name") == bridge and network.find("forward") is None, "Unexpected CI network")
    elem = network.find("ip")
    # libvirt prints the mask as it was defined: prefix='28' or netmask='255.255.255.240'.
    addr = ipaddress.IPv4Interface(elem.get("address") + "/" + (elem.get("prefix") or elem.get("netmask") or "0"))
    require(addr.network.prefixlen == 28 and addr.ip == addr.network.network_address + 1, "Unexpected CI subnet")
    host, guest = str(addr.ip), str(addr.ip + 1)
    rules = json.loads(run("nft", "-a", "-j", "list", "table", "inet", table))["nftables"]
    wanted = expected_rules(table, bridge, host, guest, port)
    pending = []
    for chain, tag in TAGS.items():
        existing = [x["rule"] for x in rules if "rule" in x and x["rule"].get("chain") == chain]
        require(any(any("drop" in e for e in r["expr"]) for r in existing), "Missing deny guard")
        marked = [r for r in existing if r.get("comment") == tag]
        require(len(marked) <= 1, "Duplicate relay rule")
        for rule in marked:
            detail = json.dumps(rule["expr"], sort_keys=True)
            require(host in detail and guest in detail and bridge in detail and "accept" in detail,
                    "Unexpected relay rule")
            require(isinstance(rule.get("handle"), int), "Missing exact rule handle")
            if operation == "remove" or str(port) not in detail:
                pending.append(f"delete rule inet {table} {chain} handle {rule['handle']}")
        if operation != "remove" and not [r for r in marked if str(port) in json.dumps(r["expr"])]:
            pending.append(wanted[chain])
    changed = False
    if pending and operation != "inspect":
        batch = "\n".join(pending) + "\n"
        run("nft", "--check", "--file", "-", data=batch)
        run("nft", "--file", "-", data=batch)
        changed = True
    print(json.dumps({"guest_uuid": actual, "guest_ip": guest, "host_ip": host, "port": port,
                      "changed": changed, "pending": 0 if operation != "inspect" else len(pending)}))


if __name__ == "__main__":
    require(len(sys.argv) == 7 and sys.argv[6] in ("inspect", "apply", "remove"),
            "Usage: relay_guard.py NAME BRIDGE TABLE PORT GUEST_UUID inspect|apply|remove")
    main([*sys.argv[1:4], int(sys.argv[4]), *sys.argv[5:7]])
