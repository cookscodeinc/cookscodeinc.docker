# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which of the host ports that Nginx is about to publish can it not get? Reads only; changes nothing.

One argument, JSON: {"wanted": ["192.0.2.10:443"], "own": [...], "others": [...]}. own and others are the Ports entries
Docker lists for this role's running container and for every other running container.
Prints {"192.0.2.10:443": "taken" or "no such address"}, with only the ports Nginx cannot have.
"""

import errno
import ipaddress
import json
import socket
import struct
import sys


def plain(text):
    """An address as an object; an IPv4 address that is written as IPv6 becomes the IPv4 address."""
    address = ipaddress.ip_address(text.strip("[]"))
    return getattr(address, "ipv4_mapped", None) or address


def published(entries):
    """(address, port) of the TCP host ports in Docker's Ports entries."""
    return {
        (plain(entry.get("IP") or "0.0.0.0"), entry["PublicPort"])
        for entry in entries
        if entry.get("PublicPort") and entry.get("Type") == "tcp"
    }


def listeners():
    """(address, port) of every listening TCP socket, from the kernel's own tables."""
    found = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(table, encoding="ascii") as lines:
                rows = [line.split() for line in lines][1:]
        except FileNotFoundError:  # IPv6 is switched off
            continue
        for row in rows:
            if row[3] == "0A":
                address, port = row[1].split(":")
                words = [int(address[i : i + 8], 16) for i in range(0, len(address), 8)]
                found.add((plain(str(ipaddress.ip_address(struct.pack(f"={len(words)}I", *words)))), int(port, 16)))
    return found


def collide(one, other):
    """Whether two listeners on one port exclude each other. An IPv6 listener on every address may cover IPv4 too."""
    if one.version == other.version:
        return one == other or one.is_unspecified or other.is_unspecified
    return (one if one.version == 6 else other).is_unspecified


def in_the_way(holders, address, port):
    """Whether one of the holders, (address, port) each, keeps this address and port from anybody else."""
    return any(held == port and collide(address, holder) for holder, held in holders)


def refusal(address, port):
    """The error number the kernel answers when this address and port are asked for; 0 when they can be had."""
    family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # as Docker does: old connections do not count
        try:
            probe.bind((str(address), port))
        except OSError as error:
            return error.errno
    return 0


def main():
    given = json.loads(sys.argv[1])
    own, others = published(given["own"]), published(given["others"])
    answer = {}
    for wanted in given["wanted"]:
        text, port = wanted.rsplit(":", 1)
        address, port = plain(text), int(port)
        error = refusal(address, port)
        if error == errno.EADDRNOTAVAIL:
            answer[wanted] = "no such address"
        # Docker keeps its containers' ports apart itself, and without its userland proxy nothing listens on them.
        elif in_the_way({holder for holder in others if holder[0].version == address.version}, address, port):
            answer[wanted] = "taken"
        elif error and in_the_way(listeners() - own, address, port):
            answer[wanted] = "taken"
        elif error == errno.EADDRINUSE and not in_the_way(own, address, port):
            answer[wanted] = "taken"
    print(json.dumps(answer))


main()
