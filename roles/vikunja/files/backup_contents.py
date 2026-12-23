# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a restored copy of Vikunja's data must hold, by its own database (tasks/backup_accept.yml).

  backup_contents.py DATABASE FILES_DIR

Every file the copied database names (attachments, avatars, backgrounds) must be in FILES_DIR with its size; Vikunja
keeps each one under its number. A database without accounts, or with cards but no boards, is refused. Prints how many
boards, cards, accounts and files there are, and never what is in them.
"""

import json
import sqlite3
import sys
from pathlib import Path


class MissingError(Exception):
    """The copy does not hold what its own database names."""


def contents(database: Path, folder: Path) -> dict[str, int]:
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        # The table names are the ones written here, never input.
        tables = ("users", "projects", "tasks")
        counts = {name: connection.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in tables}
        files = connection.execute("SELECT id, size FROM files ORDER BY id").fetchall()
    finally:
        connection.close()
    if not counts["users"] or (counts["tasks"] and not counts["projects"]):
        raise MissingError("the copied database names no accounts, or cards without a board")
    missing = [
        str(number)
        for number, size in files
        if not (folder / str(number)).is_file() or (folder / str(number)).stat().st_size != size
    ]
    if missing:
        raise MissingError(
            f"{len(missing)} of {len(files)} attached files are not in the copy: {', '.join(missing[:10])}"
        )
    return {**counts, "files": len(files)}


if __name__ == "__main__":
    try:
        print(json.dumps(contents(Path(sys.argv[1]), Path(sys.argv[2]))))
    except (MissingError, OSError, sqlite3.DatabaseError) as error:
        print(f"Vikunja's data: {error}", file=sys.stderr)
        sys.exit(1)
