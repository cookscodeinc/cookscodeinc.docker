# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Atomic, sanitized status publication from committed controller probe state.

Only explicitly mapped synthetic probe aliases may be published. The output
is not worker liveness, and the office receives no controller database access.
"""

import fcntl
import json
import os
import re
import stat
import tempfile
import time
from pathlib import Path

from .controller_run_contract import Run, State, identity, require

ALIAS = re.compile(r"probe-[a-z0-9-]{1,58}")


class OfficeStatus:
    def __init__(self, directory: Path, aliases: dict[str, str]) -> None:
        require(
            directory.is_absolute() and directory.resolve() == directory,
            "Require canonical status directory",
        )
        info = directory.lstat()
        require(
            stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o022,
            "Require trusted status directory",
        )
        require(
            0 < len(aliases) <= 128 and len(set(aliases.values())) == len(aliases),
            "Require unique probe aliases",
        )
        require(
            all(
                identity(key) and isinstance(value, str) and ALIAS.fullmatch(value)
                for key, value in aliases.items()
            ),
            "Invalid probe alias mapping",
        )
        self.directory = directory
        self.aliases = dict(aliases)
        self.observations: dict[str, dict[str, str | int]] = {}
        self.lock_fd: int | None = None

    def open(self) -> None:
        require(self.lock_fd is None, "Publisher already open")
        fd = os.open(
            self.directory / ".publisher.lock",
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
            0o600,
        )
        try:
            info = os.fstat(fd)
            require(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.getuid()
                and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600,
                "Unsafe publisher lock",
            )
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.lock_fd = fd
            self.observations.clear()
            self._write()
        except BaseException:
            self.lock_fd = None
            os.close(fd)
            raise

    def close(self) -> None:
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None

    def _write(self) -> None:
        target = self.directory / "observations.json"
        if target.exists() or target.is_symlink():
            info = target.lstat()
            require(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.getuid()
                and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o644,
                "Unsafe observation destination",
            )
        fd, name = tempfile.mkstemp(prefix=".office-status-", dir=self.directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                os.fchmod(stream.fileno(), 0o644)
                json.dump(self.observations, stream, sort_keys=True, allow_nan=False)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, target)
            directory_fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            Path(name).unlink(missing_ok=True)

    def publish(self, run: Run) -> None:
        require(self.lock_fd is not None, "Publisher not open")
        alias = self.aliases.get(run.agent_id)
        if alias is None:
            return
        require(isinstance(run.state, State), "Unknown controller state")
        # Never include run/project identifiers, evidence digests, or tasks.
        self.observations[alias] = {
            "state": run.state.value,
            "observed_at": int(time.time()),
        }
        self._write()
