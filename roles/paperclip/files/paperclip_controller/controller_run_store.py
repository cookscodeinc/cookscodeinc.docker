# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Durable synthetic-run contract for the controller, not a worker executor.

The caller is trusted and supplies the verified registry, authenticated
identity and independent completion evidence. No HTTP, VM or shell calls.
Monotonic deadlines are tied to a boot epoch; pending runs from another
epoch expire, never resume automatically.
"""

import os
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

from .controller_run_contract import (
    TERMINAL,
    Admission,
    Run,
    State,
    admit,
    identity,
    require,
    transition,
)


class Store:
    def __init__(self, directory: Path, epoch: str) -> None:
        require(identity(epoch), "Invalid clock epoch")
        self.epoch = epoch
        require(directory.is_absolute(), "Absolute state directory required")
        info = directory.lstat()
        require(
            stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o700,
            "Private state directory required",
        )
        self.path = directory / "controller.sqlite3"
        # A trusted private directory is the isolation boundary.
        try:
            fd = os.open(
                self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600
            )
        except FileExistsError:
            pass
        else:
            os.close(fd)
        info = self.path.lstat()
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600,
            "Unsafe database file",
        )
        with self._transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS runs (
                run_id TEXT PRIMARY KEY, agent_id TEXT NOT NULL,
                project_id TEXT NOT NULL, request_digest TEXT NOT NULL,
                deadline INTEGER NOT NULL, state TEXT NOT NULL,
                evidence_digest TEXT, epoch TEXT NOT NULL, last_tick INTEGER NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS audit (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL REFERENCES runs(run_id),
                epoch TEXT NOT NULL, tick INTEGER NOT NULL, state TEXT NOT NULL
            )""")

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _read(db: sqlite3.Connection, run_id: str) -> sqlite3.Row | None:
        row = db.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if row is not None and not isinstance(row, sqlite3.Row):
            raise ValueError("Unexpected database row")
        return row

    @staticmethod
    def _decode(row: sqlite3.Row) -> Run:
        return Run(
            row["run_id"],
            row["agent_id"],
            row["project_id"],
            row["request_digest"],
            row["deadline"],
            State(row["state"]),
            row["evidence_digest"],
        )

    def _observe(self, row: sqlite3.Row, now: int) -> Run:
        run = self._decode(row)
        require(type(now) is int and now >= 0, "Invalid clock")
        if row["epoch"] == self.epoch:
            require(now >= row["last_tick"], "Clock regressed")
        if run.state not in TERMINAL and (
            row["epoch"] != self.epoch or now >= run.deadline
        ):
            return replace(run, state=State.EXPIRED)
        return run

    def _save(
        self, db: sqlite3.Connection, run: Run, now: int, row: sqlite3.Row | None
    ) -> None:
        if row is None:
            db.execute(
                "INSERT INTO runs VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    run.run_id,
                    run.agent_id,
                    run.project_id,
                    run.request_digest,
                    run.deadline,
                    run.state.value,
                    run.evidence_digest,
                    self.epoch,
                    now,
                ),
            )
        else:
            db.execute(
                "UPDATE runs SET state=?,evidence_digest=?,epoch=?,last_tick=? WHERE run_id=?",
                (run.state.value, run.evidence_digest, self.epoch, now, run.run_id),
            )
        if row is None or row["state"] != run.state.value:
            db.execute(
                "INSERT INTO audit(run_id,epoch,tick,state) VALUES(?,?,?,?)",
                (run.run_id, self.epoch, now, run.state.value),
            )

    def admit(
        self,
        registry: dict[str, str],
        request: Admission,
        now: int,
        deadline: int,
    ) -> Run:
        with self._transaction() as db:
            row = self._read(db, request.run_id)
            existing = self._observe(row, now) if row is not None else None
            run = admit(registry, request, now, deadline, existing)
            if row is None:
                count = db.execute("SELECT count(*) FROM runs").fetchone()[0]
                require(count < 10000, "Controller run storage limit reached")
            self._save(db, run, now, row)
            return run

    def advance(
        self,
        run_id: str,
        agent_id: str,
        target: State,
        now: int,
        evidence_digest: str | None = None,
    ) -> Run:
        with self._transaction() as db:
            row = self._read(db, run_id)
            require(
                row is not None and row["agent_id"] == agent_id,
                "Unknown or mismatched run",
            )
            assert row is not None
            run = self._observe(row, now)
            if run.state == State.EXPIRED and row["state"] != State.EXPIRED.value:
                self._save(db, run, now, row)
                return run
            result = transition(run, target, now, evidence_digest)
            self._save(db, result, now, row)
            return result

    def recover(self, now: int) -> list[Run]:
        """Expire stale runs atomically. Never re-execute a recovered run."""
        require(type(now) is int and now >= 0, "Invalid clock")
        with self._transaction() as db:
            rows = db.execute("SELECT * FROM runs ORDER BY run_id").fetchall()
            results = []
            for row in rows:
                run = self._observe(row, now)
                self._save(db, run, now, row)
                results.append(run)
            return results

    def get(self, run_id: str, now: int, agent_id: str) -> Run | None:
        """Read an immutable identity and persist any observed expiry."""
        with self._transaction() as db:
            row = self._read(db, run_id)
            if row is None:
                return None
            require(row["agent_id"] == agent_id, "Run identity collision")
            run = self._observe(row, now)
            self._save(db, run, now, row)
            return run

    def check_health(self) -> None:
        """Verify actual SQLite integrity inside a trusted local transaction."""
        with self._transaction() as db:
            rows = db.execute("PRAGMA quick_check").fetchall()
            require(
                [tuple(row) for row in rows] == [("ok",)],
                "Controller database check failed",
            )

    def audit(self) -> list[dict[str, Any]]:
        with self._transaction() as db:
            return [
                dict(row) for row in db.execute("SELECT * FROM audit ORDER BY sequence")
            ]
