# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only ownership and path guard for a dedicated invoice deployment."""

import re
import stat
import sys
from pathlib import Path


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def check(base: Path, owner: int = 0, data_owner: int = 1000) -> str:
    require(
        re.fullmatch(r"/(?:[A-Za-z0-9_-]+/)*solidinvoice", str(base)) is not None,
        "Unexpected deployment path",
    )
    for ancestor in base.parents:
        info = ancestor.lstat()
        require(
            stat.S_ISDIR(info.st_mode)
            and info.st_uid == owner
            and not info.st_mode & 0o022,
            "Unsafe deployment ancestor",
        )
    try:
        info = base.lstat()
    except FileNotFoundError:
        return "vacant"
    require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == owner
        and stat.S_IMODE(info.st_mode) == 0o700,
        "Unexpected deployment directory identity",
    )
    marker = base / ".cookscodeinc-solidinvoice"
    info = marker.lstat()
    require(
        stat.S_ISREG(info.st_mode)
        and info.st_uid == owner
        and info.st_nlink == 1
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_size == len(b"cookscodeinc.docker.solidinvoice:v1\n"),
        "Invalid deployment ownership marker",
    )
    require(
        marker.read_bytes() == b"cookscodeinc.docker.solidinvoice:v1\n",
        "Unknown deployment ownership marker",
    )
    for name, mode in (("compose.yml", 0o600), ("nginx.conf", 0o644)):
        path = base / name
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == owner
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == mode,
            "Unexpected managed configuration identity",
        )
    try:
        info = (base / "data").lstat()
    except FileNotFoundError:
        return "owned"
    require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == data_owner
        and stat.S_IMODE(info.st_mode) == 0o700,
        "Unexpected persistent data directory identity",
    )
    return "owned"


if __name__ == "__main__":
    try:
        print(check(Path(sys.argv[1])))
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
