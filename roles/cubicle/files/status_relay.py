# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Relay only fresh, registry-bound observations from a trusted controller."""

import argparse
import json
import os
import re
import secrets
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_BYTES = 65536
STATES = frozenset(
    {
        "queued",
        "running",
        "succeeded",
        "failed",
        "cancelled",
        "expired",
        "awaiting_approval",
        "offline",
        "idle",
    }
)
IDENTITY = re.compile(r"[a-z0-9-]{1,64}")
ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .,'-]{0,63}")
ROLES = frozenset({"engineering", "security", "operations"})


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        require(key not in result, "Duplicate JSON key")
        result[key] = value
    return result


def decode(raw: bytes) -> dict[str, Any]:
    require(len(raw) <= MAX_BYTES, "Oversize observation")
    data = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(data, dict):
        raise ValueError("Expected JSON object")
    return data


def sanitize(raw: bytes, roster: set[str], now: int) -> dict[str, dict[str, Any]]:
    require(type(now) is int and now >= 0, "Invalid clock")
    data = decode(raw)
    require(set(data) <= roster, "Unregistered observation")
    output: dict[str, dict[str, Any]] = {}
    for alias, value in data.items():
        require(
            isinstance(value, dict) and set(value) == {"state", "observed_at"},
            "Unexpected observation fields",
        )
        state, stamp = value["state"], value["observed_at"]
        require(isinstance(state, str) and state in STATES, "Invalid state")
        require(type(stamp) is int and 0 <= stamp <= now, "Invalid timestamp")
        if now - stamp <= 30:
            output[alias] = {"state": state, "observed_at": stamp}
    return output


def directory(path: Path, uid: int, mode: int, *, trusted_parents: bool) -> int:
    """Open each component without following links; hold the final descriptor."""
    require(
        path.is_absolute() and len(path.parts) > 1 and ".." not in path.parts,
        "Require canonical directory",
    )
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            if trusted_parents:
                info = os.fstat(fd)
                require(
                    info.st_uid == uid and not info.st_mode & 0o022,
                    "Unsafe destination ancestor",
                )
            next_fd = os.open(
                part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
            )
            os.close(fd)
            fd = next_fd
        info = os.fstat(fd)
        require(
            stat.S_ISDIR(info.st_mode)
            and info.st_uid == uid
            and stat.S_IMODE(info.st_mode) == mode,
            "Unsafe directory identity",
        )
        return fd
    except BaseException:
        os.close(fd)
        raise


def regular(info: os.stat_result, uid: int, mode: int) -> bool:
    return (
        stat.S_ISREG(info.st_mode)
        and info.st_uid == uid
        and info.st_nlink == 1
        and stat.S_IMODE(info.st_mode) == mode
    )


def read_file(fd: int, name: str, uid: int, mode: int) -> bytes:
    # Check before opening to avoid opening an unexpected device or pipe.
    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    require(regular(info, uid, mode), "Unsafe input file")
    handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(handle, "rb") as stream:
        opened = os.fstat(stream.fileno())
        require(
            regular(opened, uid, mode)
            and (opened.st_dev, opened.st_ino) == (info.st_dev, info.st_ino),
            "Input changed while opening",
        )
        return stream.read(MAX_BYTES + 1)


def registry(fd: int, uid: int) -> set[str]:
    data = decode(read_file(fd, "registry.json", uid, 0o644))
    require(set(data) == {"company", "agents"}, "Invalid registry")
    agents = data["agents"]
    require(isinstance(agents, dict) and len(agents) <= 128, "Invalid registry")
    require(
        all(IDENTITY.fullmatch(alias) is not None for alias in agents),
        "Invalid identity",
    )
    return set(agents)


def publish(fd: int, uid: int, name: str, data: dict[str, Any]) -> None:
    payload = (json.dumps(data, sort_keys=True, allow_nan=False) + "\n").encode()
    try:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        pass
    else:
        require(regular(info, uid, 0o644), "Unsafe observation destination")
        if read_file(fd, name, uid, 0o644) == payload:
            return
    temporary = ".office-relay-" + secrets.token_hex(16)
    handle = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
        dir_fd=fd,
    )
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fchmod(stream.fileno(), 0o644)
            os.fsync(stream.fileno())
        os.replace(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        try:
            os.unlink(temporary, dir_fd=fd)
        except FileNotFoundError:
            pass


def display(data: dict[str, Any]) -> dict[str, Any]:
    """A source's registry, taken only whole and in the office's own fields."""
    require(set(data) == {"company", "agents"}, "Invalid registry")
    company, agents = data["company"], data["agents"]
    require(
        isinstance(company, str) and ALIAS.fullmatch(company) is not None,
        "Invalid company",
    )
    require(isinstance(agents, dict) and len(agents) <= 128, "Invalid registry")
    for alias, value in agents.items():
        require(IDENTITY.fullmatch(alias) is not None, "Invalid identity")
        require(
            isinstance(value, dict)
            and set(value) == {"name", "role"}
            and isinstance(value["name"], str)
            and ALIAS.fullmatch(value["name"]) is not None
            and value["role"] in ROLES,
            "Invalid seat",
        )
    return data


@dataclass(frozen=True)
class RelayPaths:
    source: Path
    destination: Path
    controller_uid: int
    owner: int
    # The source writes the registry too (who sits in the office), not only the states.
    registry: bool = False


def take_registry(paths: RelayPaths, out_fd: int) -> None:
    """Copy the source's registry; a missing or invalid one leaves the office's as it is."""
    try:
        in_fd = directory(
            paths.source, paths.controller_uid, 0o700, trusted_parents=False
        )
        try:
            data = display(
                decode(read_file(in_fd, "registry.json", paths.controller_uid, 0o600))
            )
        finally:
            os.close(in_fd)
    except (OSError, ValueError, RecursionError):
        return
    publish(out_fd, paths.owner, "registry.json", data)


def relay(paths: RelayPaths, now: int, *, clear: bool = False) -> int:
    require(paths.source != paths.destination, "Source and destination must differ")
    out_fd = directory(paths.destination, paths.owner, 0o755, trusted_parents=True)
    try:
        if paths.registry and not clear:
            take_registry(paths, out_fd)
        roster = registry(out_fd, paths.owner)
        data: dict[str, dict[str, Any]] = {}
        if not clear:
            try:
                in_fd = directory(
                    paths.source, paths.controller_uid, 0o700, trusted_parents=False
                )
                try:
                    data = sanitize(
                        read_file(
                            in_fd, "observations.json", paths.controller_uid, 0o600
                        ),
                        roster,
                        now,
                    )
                finally:
                    os.close(in_fd)
            except (OSError, ValueError, RecursionError):
                # Malformed/absent input is never evidence of active work.
                data = {}
        publish(out_fd, paths.owner, "observations.json", data)
        return len(data)
    finally:
        os.close(out_fd)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--controller-uid", type=int, required=True)
    parser.add_argument("--source-root", type=Path, default=Path("/var/lib"))
    parser.add_argument("--registry", action="store_true")
    parser.add_argument("--clear", action="store_true")
    args = parser.parse_args()
    require(
        os.getuid() == os.geteuid() == 0 and args.controller_uid > 0,
        "Require privileged relay and non-root controller",
    )
    require(
        str(args.destination).endswith("/cubicle/status")
        and args.destination.parts[:2] == ("/", "opt"),
        "Invalid destination",
    )
    require(
        args.source_root.is_absolute()
        and len(args.source_root.parts) >= 2
        and args.source.is_relative_to(args.source_root)
        and args.source != args.source_root,
        "Invalid controller export path",
    )
    try:
        relay(
            RelayPaths(
                args.source, args.destination, args.controller_uid, 0, args.registry
            ),
            int(time.time()),
            clear=args.clear,
        )
    except (OSError, ValueError, RecursionError):
        raise SystemExit("Office relay rejected unsafe configuration") from None


if __name__ == "__main__":
    main()
