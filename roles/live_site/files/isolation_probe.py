#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run inside the site's container: the forbidden addresses must not be reachable, the allowed ones must answer.

--blocked HOST PORT   fails when a connection succeeds or is refused (refused means the packet got there)
--open HOST PORT TEXT fails unless the first bytes received start with TEXT ("" asks for a connection only)
"""

import argparse
import errno
import socket
import sys

# Only these prove that the address cannot be reached. Anything else (a name that does not resolve, for one) proves
# nothing and fails.
UNREACHABLE = {
    errno.ENETUNREACH,
    errno.EHOSTUNREACH,
    errno.ENETDOWN,
    errno.EHOSTDOWN,
    errno.ETIMEDOUT,
}
TIMEOUT = 5.0


def blocked(host: str, port: int) -> str:
    """Empty when the address cannot be reached, else what happened."""
    try:
        with socket.create_connection((host, port), timeout=TIMEOUT):
            return "reachable: connected"
    except socket.timeout:
        return ""
    except OSError as error:
        if error.errno in UNREACHABLE:
            return ""
        return f"not proven unreachable: {error}"


def answers(host: str, port: int, expect: str) -> str:
    """Empty when the address answers as expected, else what happened."""
    try:
        with socket.create_connection((host, port), timeout=TIMEOUT) as connection:
            connection.settimeout(TIMEOUT)
            wanted, received = expect.encode(), b""
            while len(received) < len(wanted):
                part = connection.recv(len(wanted) - len(received))
                if not part:
                    break
                received += part
    except OSError as error:
        return f"no answer: {error}"
    return "" if received == wanted else f"answered {received!r}, not {wanted!r}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--blocked", nargs=2, action="append", default=[], metavar=("HOST", "PORT")
    )
    parser.add_argument(
        "--open", nargs=3, action="append", default=[], metavar=("HOST", "PORT", "TEXT")
    )
    arguments = parser.parse_args(argv)
    failures = []
    for host, port in arguments.blocked:
        problem = blocked(host, int(port))
        print(f"{'FAIL' if problem else 'ok'} blocked {host}:{port} {problem}".rstrip())
        failures.append(problem)
    for host, port, expect in arguments.open:
        problem = answers(host, int(port), expect)
        print(f"{'FAIL' if problem else 'ok'} open {host}:{port} {problem}".rstrip())
        failures.append(problem)
    return 1 if any(failures) else 0


if __name__ == "__main__":
    sys.exit(main())
