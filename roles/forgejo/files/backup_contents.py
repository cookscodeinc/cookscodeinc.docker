# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a restored copy of Forgejo's data must hold, by its own database (tasks/backup_accept.yml).

  backup_contents.py DATA_DIR MOUNT

DATA_DIR is a copy of Forgejo's data volume and MOUNT is where the container sees it. The copied database says which
repositories, attachments, LFS files and package files exist; the copied settings file says where they are. Fails when
one is missing or has another size. Prints {"repositories": [paths for git to check, wikis included], "files": number}.
Nothing from the settings file is printed: it holds keys.
"""

from __future__ import annotations

import configparser
import json
import sqlite3
import sys
from pathlib import Path, PurePosixPath

# Repositories still being migrated (1) or marked broken by Forgejo (3) may have no folder in the live data either.
READY = """SELECT owner.lower_name || '/' || repository.lower_name FROM repository JOIN "user" AS owner
           ON owner.id = repository.owner_id WHERE repository.status NOT IN (1, 3) ORDER BY 1"""
# Each store: its folder below the storage root, its older setting in [server], and its files (key, size).
STORES = {
    "attachment": ("attachments", "", "SELECT uuid, size FROM attachment WHERE coalesce(external_url, '') = ''"),
    "lfs": ("lfs", "lfs_content_path", "SELECT DISTINCT oid, size FROM lfs_meta_object"),
    "packages": ("packages", "", "SELECT hash_sha256, size FROM package_blob"),
}


class MissingError(Exception):
    """The copy does not hold what its own database names."""


def place_of(store: str, key: str) -> str:
    """Where Forgejo keeps one file inside its store."""
    if store == "attachment":
        return f"{key[0]}/{key[1]}/{key}"
    return f"{key[:2]}/{key[2:4]}/{key[4:] if store == 'lfs' else key}"


class Copy:
    def __init__(self, data: Path, mount: str) -> None:
        self.data, self.mount = data, mount
        self.settings = configparser.RawConfigParser(strict=False, allow_no_value=True)
        try:
            # app.ini may start with settings before its first section.
            self.settings.read_string("[top]\n" + (data / "custom/conf/app.ini").read_text("utf-8"))
        except configparser.Error:
            raise MissingError("the copied app.ini cannot be read") from None

    def setting(self, section: str, name: str) -> str:
        return (self.settings.get(section, name, fallback="") or "").strip("\"'` ")

    def inside(self, place: str, what: str) -> PurePosixPath:
        """A folder as the container names it, as a folder of the copy."""
        if ".." in PurePosixPath(place).parts or not PurePosixPath(place).is_relative_to(self.mount):
            raise MissingError(f"{what} is not below {self.mount}, so it is not in the backup")
        return PurePosixPath(place).relative_to(self.mount)

    def store(self, name: str) -> PurePosixPath:
        """The folder of one store (Forgejo's guide "Storage settings" gives the order)."""
        folder, older, _ = STORES[name]
        own = (name, f"storage.{name}")
        kinds = [self.setting(section, "storage_type") for section in (*own, "storage")]
        if next((kind for kind in kinds if kind), "local") != "local":
            raise MissingError(
                f"the {name} files are in another storage than the volume, so they are not in the backup"
            )
        root = self.setting("storage", "path") or self.setting("server", "app_data_path") or f"{self.mount}/data"
        places = [self.setting(section, "path") for section in own]
        places.append(self.setting("server", older) if older else "")
        return self.inside(
            next((place for place in places if place), f"{root}/{folder}"), f"the folder of the {name} files"
        )

    def contents(self) -> dict[str, object]:
        databases = [path for path in (self.data / "data/gitea.db", self.data / "gitea.db") if path.is_file()]
        if len(databases) != 1:
            raise MissingError(f"expected one database in the copy, found {len(databases)}")
        connection = sqlite3.connect(f"file:{databases[0]}?mode=ro", uri=True)
        try:
            repositories = [name for (name,) in connection.execute(READY)]
            files = {name: connection.execute(query).fetchall() for name, (_, _, query) in STORES.items()}
        finally:
            connection.close()
        return {
            "repositories": self.repositories(repositories),
            "files": sum(self.check(name, wanted) for name, wanted in files.items()),
        }

    def repositories(self, names: list[str]) -> list[str]:
        folder = self.inside(self.setting("repository", "root") or "?", "[repository] ROOT in the copied app.ini")
        here = {str(path.parent.relative_to(self.data / folder)) for path in (self.data / folder).glob("*/*.git/HEAD")}
        report(f"of {len(names)} repositories", [name for name in names if f"{name}.git" not in here])
        if here and not names:
            raise MissingError(f"the copied database names no repository, but the copy holds {len(here)}")
        wikis = [f"{name}.wiki" for name in names if f"{name}.wiki.git" in here]
        return [str(PurePosixPath(self.mount) / folder / f"{name}.git") for name in names + wikis]

    def check(self, store: str, wanted: list[tuple[str, int]]) -> int:
        if wanted:
            folder = self.data / self.store(store)
            paths = [(folder / place_of(store, key), size) for key, size in wanted]
            bad = [
                str(path.relative_to(self.data))
                for path, size in paths
                if not path.is_file() or path.stat().st_size != size
            ]
            report(f"of {len(wanted)} {store} files", bad)
        return len(wanted)


def report(what: str, missing: list[str]) -> None:
    if missing:
        raise MissingError(f"{len(missing)} {what} are not in the copy: {', '.join(missing[:10])}")


if __name__ == "__main__":
    try:
        print(json.dumps(Copy(Path(sys.argv[1]), sys.argv[2]).contents()))
    except (MissingError, OSError, sqlite3.DatabaseError) as error:
        print(f"Forgejo's data: {error}", file=sys.stderr)
        sys.exit(1)
