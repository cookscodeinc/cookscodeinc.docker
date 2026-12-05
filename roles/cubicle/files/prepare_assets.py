# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Install only the reviewed static UI and license from the pinned package."""

import hashlib
import io
import os
import stat
import sys
import tarfile
from pathlib import Path

SHA256 = "8a5d43239fe5223379bf18c27c2188b3140dbcffe5fcad68f5a64ff247021793"
FILES = (
    "LICENSE",
    "public/index.html",
    "public/themes/index.json",
    *(
        f"public/themes/{theme}.js"
        for theme in (
            "factory",
            "holding",
            "kit",
            "military",
            "plaza",
            "space",
            "warehouse",
        )
    ),
)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def directory(path: Path) -> None:
    created = not path.exists()
    path.mkdir(mode=0o755, exist_ok=True)
    info = path.lstat()
    require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.getuid()
        and not info.st_mode & 0o022,
        "Unsafe asset directory",
    )
    if created:
        path.chmod(0o755)
    require(
        stat.S_IMODE(path.stat().st_mode) == 0o755, "Unexpected asset directory mode"
    )


def install(archive: Path, target: Path) -> bool:
    require(archive.is_absolute() and target.is_absolute(), "Require absolute paths")
    require(
        archive.resolve() == archive and target.resolve() == target,
        "Require canonical paths",
    )
    info = archive.lstat()
    require(
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.getuid()
        and info.st_nlink == 1
        and not info.st_mode & 0o022
        and info.st_size <= 2097152,
        "Unsafe archive",
    )
    data = archive.read_bytes()
    require(
        hashlib.sha256(data).hexdigest() == SHA256, "Unexpected Cubicle archive digest"
    )
    changed = False
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as source:
        members = source.getmembers()
        selected = {}
        for name in FILES:
            matches = [member for member in members if member.name == "package/" + name]
            require(
                len(matches) == 1
                and matches[0].isfile()
                and 0 < matches[0].size <= 2097152,
                "Missing or invalid reviewed asset",
            )
            stream = source.extractfile(matches[0])
            if stream is None:
                raise ValueError("Missing reviewed asset contents")
            selected[name] = stream.read()
        directory(target)
        directory(target / "public")
        directory(target / "public/themes")
        # Refuse changed content or unexpected paths; never replace an existing deployment.
        require(
            {str(path.relative_to(target)) for path in target.rglob("*")}
            <= {"public", "public/themes", *FILES},
            "Unexpected asset tree",
        )
        for name, content in selected.items():
            path = target / name
            if path.exists() or path.is_symlink():
                info = path.lstat()
                require(
                    stat.S_ISREG(info.st_mode)
                    and info.st_uid == os.getuid()
                    and info.st_nlink == 1
                    and not info.st_mode & 0o022
                    and path.read_bytes() == content,
                    "Existing asset differs",
                )
            else:
                fd = os.open(
                    path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o644
                )
                with os.fdopen(fd, "wb") as out:
                    os.fchmod(out.fileno(), 0o644)
                    out.write(content)
                changed = True
    return changed


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Require pinned archive and dedicated asset directory")
    print("changed" if install(Path(sys.argv[1]), Path(sys.argv[2])) else "unchanged")
