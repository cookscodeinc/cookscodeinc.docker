# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keep the SQLite database of one Forgejo version, or put it back. Run only while Forgejo is stopped.

  save DATA_DIR COPIES_DIR VERSION      copy the database to COPIES_DIR/VERSION.db (0600), checked by SQLite
  restore DATA_DIR COPIES_DIR VERSION   put COPIES_DIR/VERSION.db back as the database, with its owner and mode
  trial DATA_DIR COPIES_DIR VERSION     lay out COPIES_DIR/.trial like the data volume, with a second copy of the
                                        database and the settings file, for the new version to migrate first

Forgejo changes its database when a newer version first starts, and an older version then refuses it. A copy replaces
an older copy of the same version only after SQLite has checked it. The live database is replaced in one step.
"""

import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
from pathlib import Path

VERSION = re.compile(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}\Z")
NAME = "gitea.db"
SIDE_FILES = ("-wal", "-shm", "-journal")


class CopyError(Exception):
    """Nothing was replaced; the message holds only paths and sizes."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise CopyError(message)


def regular(path: Path) -> bool:
    return os.path.lexists(path) and stat.S_ISREG(path.lstat().st_mode)


def database(data_dir: Path) -> Path:
    """The one database file: in the data directory itself or in its data/ folder."""
    found = [path for path in (data_dir / NAME, data_dir / "data" / NAME) if regular(path)]
    require(
        len(found) == 1,
        f"expected one {NAME} in {data_dir} or {data_dir}/data, found {len(found)}",
    )
    return found[0]


def check(path: Path) -> None:
    """Fold a write-ahead log into the file and let SQLite check it."""
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        connection.execute("PRAGMA journal_mode=DELETE").fetchall()
        result = connection.execute("PRAGMA quick_check(1)").fetchall()
        tables = connection.execute("SELECT count(*) FROM sqlite_master WHERE name = 'version'").fetchone()
    except sqlite3.DatabaseError as error:
        raise CopyError(f"SQLite refuses the copy of the database: {error}") from error
    finally:
        connection.close()
    require(result == [("ok",)], "SQLite found errors in the copy of the database")
    require(tables == (1,), "the copy does not look like a Forgejo database")


def room(directory: Path, needed: int) -> None:
    free = shutil.disk_usage(directory).free
    require(
        free > 2 * needed,
        f"{directory} has {free} bytes free; {2 * needed} are needed",
    )


def flush(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def save(data_dir: Path, copies: Path, version: str) -> Path:
    source = database(data_dir)
    files = [source] + [path for side in SIDE_FILES if regular(path := source.with_name(source.name + side))]
    copies.mkdir(mode=0o700, exist_ok=True)
    require(
        not copies.is_symlink() and copies.stat().st_uid == os.geteuid(),
        f"{copies} is not this account's own directory",
    )
    room(copies, sum(path.stat().st_size for path in files))
    with tempfile.TemporaryDirectory(dir=copies, prefix=".new-") as work:
        for path in files:
            shutil.copyfile(path, Path(work) / path.name)
        fresh = Path(work) / source.name
        check(fresh)
        fresh.chmod(0o600)
        flush(fresh)
        target = copies / f"{version}.db"
        fresh.replace(target)
    flush(copies)
    return target


def restore(data_dir: Path, copies: Path, version: str) -> Path:
    kept = copies / f"{version}.db"
    require(regular(kept), f"there is no copy of the {version} database in {copies}")
    target = database(data_dir)
    owner = target.stat()
    room(target.parent, kept.stat().st_size)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".restore-") as work:
        fresh = Path(work) / NAME
        shutil.copyfile(kept, fresh)
        check(fresh)
        os.chown(fresh, owner.st_uid, owner.st_gid)
        fresh.chmod(stat.S_IMODE(owner.st_mode))
        flush(fresh)
        # A log left by the replaced database must never be applied to the restored one.
        for side in SIDE_FILES:
            target.with_name(target.name + side).unlink(missing_ok=True)
        fresh.replace(target)
    flush(target.parent)
    return target


def trial(data_dir: Path, copies: Path, version: str) -> Path:
    """A stand-in for the data volume: whatever the new version does to it, the live volume stays as it was."""
    kept = copies / f"{version}.db"
    require(regular(kept), f"there is no copy of the {version} database in {copies}")
    live = database(data_dir)
    settings = data_dir / "custom" / "conf" / "app.ini"
    require(regular(settings), f"{settings} is not a regular file")
    owner = live.stat()
    room(copies, kept.stat().st_size)
    top = copies / ".trial"
    if os.path.lexists(top):
        shutil.rmtree(top)
    top.mkdir(mode=0o700)
    for source, target in (
        (kept, top / live.relative_to(data_dir)),
        (settings, top / settings.relative_to(data_dir)),
    ):
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    for path in (top, *top.rglob("*")):
        path.chmod(0o700 if path.is_dir() else 0o600)
        os.chown(path, owner.st_uid, owner.st_gid)
    return top


ACTIONS = {"save": save, "restore": restore, "trial": trial}


def main(argv: list[str]) -> int:
    try:
        require(
            len(argv) == 4 and argv[0] in ACTIONS,
            "usage: save|restore|trial DATA_DIR COPIES_DIR VERSION",
        )
        action, data_dir, copies, version = argv
        require(VERSION.fullmatch(version) is not None, "not an exact version (X.Y.Z)")
        require(Path(data_dir).is_dir(), f"{data_dir} is not a directory")
        path = ACTIONS[action](Path(data_dir), Path(copies), version)
        print(json.dumps({"path": str(path), "bytes": path.stat().st_size}))
        return 0
    except (CopyError, OSError) as error:
        print(f"Forgejo database: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
