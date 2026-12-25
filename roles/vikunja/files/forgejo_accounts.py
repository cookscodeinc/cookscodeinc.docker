# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Move the accounts of the people who sign in with Forgejo to Forgejo's new address (tasks/configure/forgejo_accounts.yml).

  look DATABASE NEW [FORMER...]   count what belongs to a former address, and name the addresses that are neither;
                                  changes nothing
  move DATABASE NEW [FORMER...]   copy the database into the folder COPIES (the newest KEEP stay there), then change
                                  FORMER to NEW. Vikunja is stopped.

Vikunja 2.8.0 keeps the address (the issuer) beside the person's number at Forgejo (the subject) in the table users, in
user_identities for a local account that was linked to one at Forgejo, and in teams for teams that come from there. A
person whom both addresses know has two accounts, and only a person can say which one stays: that is refused before
anything changes. Accounts with another issuer ("local", another server) are never touched. Prints numbers and paths.
"""

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

TABLES = ("users", "user_identities", "teams")
PEOPLE = """SELECT u.username, u.issuer, u.subject FROM users u"""
LINKED = """SELECT u.username, i.issuer, i.subject FROM user_identities i LEFT JOIN users u ON u.id = i.user_id"""


class AccountsError(Exception):
    """Nothing was changed."""


def become_owner(database: Path) -> None:
    """Work as the account that owns the database, so that no file SQLite makes beside it is root's."""
    owner = database.stat()
    if os.geteuid() == 0 and owner.st_uid != 0:
        os.setegid(owner.st_gid)
        os.seteuid(owner.st_uid)


def tables(connection: sqlite3.Connection) -> list[str]:
    """The tables that hold an issuer: users always, the other two when this Vikunja version has them."""
    found = []
    for table in TABLES:  # the names written above, never input
        columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
        if "issuer" in columns:
            found.append(table)
    if "users" not in found:
        raise AccountsError(
            "the table users has no column issuer: this does not look like a Vikunja database"
        )
    return found


def look(
    connection: sqlite3.Connection, new: str, former: list[str]
) -> dict[str, object]:
    held = tables(connection)
    rows = connection.execute(PEOPLE).fetchall()
    if "user_identities" in held:
        rows += connection.execute(LINKED).fetchall()
    here = {
        subject: name for name, issuer, subject in rows if issuer == new and subject
    }
    moving: dict[str, str] = {}
    for name, issuer, subject in rows:
        if issuer not in former or not subject:
            continue
        other = here.get(subject) or moving.get(subject)
        if other is not None and other != name:
            raise AccountsError(
                f"account {subject} of Forgejo has two accounts here, {name} and {other}. Decide which one stays"
            )
        moving[subject] = name
    marks = ",".join("?" * len(former))
    count = "SELECT count(*) FROM {} WHERE issuer IN ({})"
    found = sum(
        connection.execute(count.format(table, marks), former).fetchone()[0]
        for table in held
    )
    others = sorted(
        {
            issuer
            for _, issuer, _ in rows
            if "://" in (issuer or "") and issuer not in (new, *former)
        }
    )
    return {"found": found, "others": others}


def copy(database: Path, copies: Path) -> Path:
    """A checked copy, root's alone. A log that Vikunja left beside the database is folded into the copy."""
    copies.mkdir(mode=0o700, exist_ok=True)
    if copies.is_symlink() or copies.stat().st_uid != os.geteuid():
        raise AccountsError(f"{copies} is not this account's own folder")
    files = [
        path
        for side in ("", "-wal")
        if (path := database.with_name(database.name + side)).exists()
    ]
    needed = 2 * sum(path.stat().st_size for path in files)
    if shutil.disk_usage(copies).free < needed:
        raise AccountsError(
            f"{copies} has too little room for a copy of the database ({needed} bytes are needed)"
        )
    with tempfile.TemporaryDirectory(dir=copies, prefix=".new-") as work:
        for path in files:
            shutil.copyfile(path, Path(work) / path.name)
        fresh = Path(work) / database.name
        connection = sqlite3.connect(fresh)
        try:
            connection.execute("PRAGMA journal_mode=DELETE").fetchall()
            if connection.execute("PRAGMA quick_check(1)").fetchall() != [("ok",)]:
                raise AccountsError("SQLite found errors in the copy of the database")
            tables(connection)
        finally:
            connection.close()
        fresh.chmod(0o600)
        with fresh.open("rb") as stream:
            os.fsync(stream.fileno())
        target = (
            copies
            / f"before-new-address-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.db"
        )
        fresh.replace(target)
    return target


def thin_out(copies: Path, keep: int) -> None:
    """Only the copies made here, the oldest first; never the one just made."""
    for path in sorted(copies.glob("before-new-address-*Z.db"))[: -max(keep, 1)]:
        path.unlink()


def move(
    database: Path, new: str, former: list[str], copies: Path, keep: int = 3
) -> dict[str, object]:
    kept = copy(database, copies)
    thin_out(copies, keep)
    become_owner(database)
    connection = sqlite3.connect(database, isolation_level=None)
    try:
        connection.execute("BEGIN IMMEDIATE")
        try:
            look(connection, new, former)
            marks = ",".join("?" * len(former))
            moved = sum(
                connection.execute(
                    f"UPDATE {table} SET issuer = ? WHERE issuer IN ({marks})",
                    [new, *former],
                ).rowcount
                for table in tables(connection)
            )
            if look(connection, new, former)["found"]:
                raise AccountsError("some accounts still have the former address")
        except BaseException:
            connection.execute("ROLLBACK")
            raise
        connection.execute("COMMIT")
    finally:
        connection.close()
    return {"moved": moved, "copy": str(kept)}


def main(argv: list[str]) -> int:
    try:
        action, name, new, *former = argv
        database = Path(name)
        if action == "move":
            result = move(
                database,
                new,
                former,
                Path(os.environ["COPIES"]),
                int(os.environ["KEEP"]),
            )
        else:
            become_owner(database)
            connection = sqlite3.connect(
                f"file:{database}?mode=ro", uri=True, timeout=30
            )
            try:
                result = look(connection, new, former)
            finally:
                connection.close()
        print(json.dumps(result))
        return 0
    except (AccountsError, OSError, ValueError, sqlite3.Error) as error:
        print(f"Vikunja's accounts: {error}. Nothing was changed.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
