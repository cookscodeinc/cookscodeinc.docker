# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Replace the one address that Open WebUI keeps in its database, while it is stopped: saved_url.py DATABASE ADDRESS

Open WebUI's documentation changes a single stored setting with
  UPDATE config SET value = json('...') WHERE key = '...'
This does that for the key webui.url and nothing else, after a checked copy of the database into the folder COPIES (the
newest KEEP stay there). Older versions keep all settings in one document: there nothing is changed.
"""

import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path


def one(connection: sqlite3.Connection) -> None:
    """Require the table of settings this program knows, with one stored address."""
    columns = {row[1] for row in connection.execute("PRAGMA table_info(config)")}
    if not {"key", "value"} <= columns:
        raise ValueError(
            "this version keeps its settings in another form; set the address in its admin settings"
        )
    if connection.execute(
        "SELECT count(*) FROM config WHERE key = 'webui.url'"
    ).fetchone() != (1,):
        raise ValueError("its database holds no address to replace")


def copy(
    connection: sqlite3.Connection, database: Path, copies: Path, keep: int
) -> Path:
    copies.mkdir(mode=0o700, exist_ok=True)
    needed = 2 * database.stat().st_size
    if shutil.disk_usage(copies).free < needed:
        raise ValueError(
            f"{copies} has too little room for a copy of the database ({needed} bytes are needed)"
        )
    target = (
        copies
        / f"before-new-address-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.db"
    )
    os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))
    kept = sqlite3.connect(target)
    try:
        connection.backup(kept)
        if kept.execute("PRAGMA quick_check(1)").fetchall() != [("ok",)]:
            raise ValueError("SQLite found errors in the copy of the database")
    finally:
        kept.close()
    for path in sorted(copies.glob("before-new-address-*Z.db"))[: -max(keep, 1)]:
        path.unlink()
    return target


def replace(database: Path, address: str, copies: Path, keep: int) -> Path:
    connection = sqlite3.connect(f"file:{database}?mode=rw", uri=True, timeout=30)
    try:
        one(connection)
        kept = copy(connection, database, copies, keep)
        with connection:
            connection.execute(
                "UPDATE config SET value = json(?) WHERE key = 'webui.url'",
                (json.dumps(address),),
            )
    finally:
        connection.close()
    return kept


if __name__ == "__main__":
    try:
        print(
            replace(
                Path(sys.argv[1]),
                sys.argv[2],
                Path(os.environ["COPIES"]),
                int(os.environ["KEEP"]),
            )
        )
    except (ValueError, OSError, sqlite3.Error) as error:
        print(f"Open WebUI's stored address was not changed: {error}", file=sys.stderr)
        sys.exit(1)
