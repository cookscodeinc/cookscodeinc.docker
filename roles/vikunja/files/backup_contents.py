# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a restored copy of Vikunja's data must hold, by its own database (tasks/backup/proof.yml).

  backup_contents.py DATABASE FILES_DIR LIVE_FILES_DIR

Every file the copied database names (attachments, avatars, backgrounds) must be in FILES_DIR with its size; Vikunja
keeps each one under its number. When one is not, it says whether the live folder LIVE_FILES_DIR lacks it too: then it
was lost before the backup. That folder is only looked at. A database without accounts, or with cards but no boards, is
refused. Prints how many boards, cards, accounts and files there are, and never what is in them.
"""

import json
import sqlite3
import sys
from pathlib import Path


class MissingError(Exception):
    """The copy does not hold what its own database names."""


def lacks(folder: Path, files: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Which of these files (number, size) are not whole in a folder."""
    paths = {(number, size): folder / str(number) for number, size in files}
    return [file for file, path in paths.items() if not path.is_file() or path.stat().st_size != file[1]]


def contents(database: Path, folder: Path, live: Path) -> dict[str, int]:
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
    missing = lacks(folder, files)
    if missing:
        lost = len(lacks(live, missing))
        answer = {
            0: "has them, so the backup is at fault",
            len(missing): "lacks them too, so they were lost before the backup",
        }
        raise MissingError(
            f"{len(missing)} of {len(files)} attached files are not whole in the copy: "
            f"{', '.join(str(number) for number, _ in missing[:10])}. "
            f"Vikunja's live data {answer.get(lost, f'lacks {lost} of them too')}"
        )
    return {**counts, "files": len(files)}


if __name__ == "__main__":
    try:
        print(json.dumps(contents(*map(Path, sys.argv[1:]))))
    except (MissingError, OSError, sqlite3.DatabaseError) as error:
        print(f"Vikunja's data: {error}", file=sys.stderr)
        sys.exit(1)
