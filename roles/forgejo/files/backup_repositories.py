# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Git repositories a restored copy of Forgejo's data must hold, one path per line, for git to check.

  backup_repositories.py DATA_DIR MOUNT

DATA_DIR is a copy of Forgejo's data volume and MOUNT is where the container sees it. The copied database says which
repositories exist and the copied settings file says where they are. Fails when a repository of the database has no
folder in the copy. Nothing from the settings file is printed: it holds keys.
"""

import configparser
import sqlite3
import sys
from pathlib import Path, PurePosixPath

# Repositories still being migrated (1) or marked broken by Forgejo (3) may have no folder in the live data either.
READY = """SELECT owner.lower_name, repository.lower_name FROM repository JOIN "user" AS owner
           ON owner.id = repository.owner_id WHERE repository.status NOT IN (1, 3) ORDER BY 1, 2"""


class MissingError(Exception):
    """The copy does not hold what its own database names."""


def root(data: Path, mount: str) -> PurePosixPath:
    """The repositories' folder below the data folder, from [repository] ROOT in app.ini."""
    settings = configparser.RawConfigParser(strict=False, allow_no_value=True)
    try:
        # app.ini may start with settings before its first section.
        settings.read_string("[top]\n" + (data / "custom/conf/app.ini").read_text("utf-8"))
    except configparser.Error:
        raise MissingError("the copied app.ini cannot be read") from None
    place = PurePosixPath((settings.get("repository", "root", fallback="") or "").strip("\"'` "))
    if not place.is_relative_to(mount):
        raise MissingError(f"the copied app.ini names no [repository] ROOT below {mount}")
    return place.relative_to(mount)


def repositories(data: Path, mount: str) -> list[str]:
    folder = root(data, mount)
    files = [path for path in (data / "data/gitea.db", data / "gitea.db") if path.is_file()]
    if len(files) != 1:
        raise MissingError(f"expected one database in the copy, found {len(files)}")
    connection = sqlite3.connect(f"file:{files[0]}?mode=ro", uri=True)
    try:
        names = [f"{owner}/{name}.git" for owner, name in connection.execute(READY)]
    finally:
        connection.close()
    missing = [name for name in names if not (data / folder / name / "HEAD").is_file()]
    if missing:
        some = ", ".join(missing[:10])
        raise MissingError(f"{len(missing)} of {len(names)} repositories are not in the copy: {some}")
    return [str(PurePosixPath(mount) / folder / name) for name in names]


if __name__ == "__main__":
    try:
        for repository in repositories(Path(sys.argv[1]), sys.argv[2]):
            print(repository)
    except (MissingError, OSError, sqlite3.DatabaseError) as error:
        print(f"Forgejo repositories: {error}", file=sys.stderr)
        sys.exit(1)
