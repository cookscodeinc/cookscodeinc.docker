# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Full backup of one app that runs in Docker Compose: its data, its deployment folder and its settings on the host.

  backup.py prepare CONFIG       check the backup disk and make the destination folder (root only)
  backup.py run CONFIG           make one backup (the daily unit runs this)
  backup.py start-again CONFIG   start the app if a backup stopped it and did not start it again
  backup.py status CONFIG        the last run and the finished backups
  backup.py stand-in CONFIG      restore the newest backup into DESTINATION/.stand-in and check it

A copy taken while the app writes can be inconsistent, so there are two: the first while the app runs, the second,
which only has to copy what changed since, while it is stopped. The app is started again whatever happens. A backup
is a full folder named for its time (UTC); a file that did not change is a hard link to the one in the backup before.
It gets its name only when it is complete and SQLite has checked the database. Messages hold paths and sizes only.
"""

from __future__ import annotations

import contextlib
import fcntl
import glob
import http.client
import json
import os
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

GIB = 1024**3
UTC = timezone.utc  # noqa: UP017 - the host's Python may be older than 3.11
NAME = re.compile(r"\d{8}T\d{6}Z\Z")
NAME_FORMAT = "%Y%m%dT%H%M%SZ"
RECORD = "backup.json"
STAND_IN = ".stand-in"
# Folders of a run that did not finish, and old backups on their way out. The next run removes them.
LEFTOVERS = (".unfinished-", ".expired-")
# Times are compared to the nanosecond: whole seconds could miss a page written in the second of the first copy.
RSYNC = ("rsync", "-aHAX", "--numeric-ids", "--modify-window=-1")
# rsync's answers when files vanished (24) or changed (23) while it read them. Never allowed for the stopped app.
VANISHED, PARTIAL = 24, 23
SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)


class BackupError(Exception):
    """This run made no backup; older backups are as they were."""


class BusyError(BackupError):
    """Another backup is being made."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise BackupError(message)


def explain(error: BaseException | None) -> str:
    """The error and what was going wrong before it, newest first."""
    parts: list[str] = []
    while error is not None:
        if str(error) and str(error) not in parts:
            parts.append(str(error))
        error = error.__context__
    return " | before that: ".join(parts) or "unknown error"


def command(*arguments: str, cwd: Path | None = None, allowed: tuple[int, ...] = (0,)) -> str:
    try:
        result = subprocess.run(
            arguments,
            cwd=cwd,
            env={**os.environ, "LC_ALL": "C"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
        )
    except OSError as error:
        raise BackupError(f"{arguments[0]} could not be run: {error}") from error
    if result.returncode not in allowed:
        said = result.stderr.strip()[-1500:]
        raise BackupError(f"{' '.join(arguments[:3])} ended with code {result.returncode}: {said}")
    return result.stdout


def size(number: float) -> str:
    return f"{number / GIB:.2f} GiB"


# --- The backup disk ---------------------------------------------------------------------------------------------


def mount_points() -> set[str]:
    """Every mount point of this machine (mountinfo writes a space as \\040)."""
    lines = Path("/proc/self/mountinfo").read_text("utf-8", "surrogateescape").splitlines()
    return {re.sub(r"\\([0-7]{3})", lambda code: chr(int(code[1], 8)), line.split()[4]) for line in lines}


def require_disk(config: dict[str, Any]) -> None:
    """Without this a missing backup disk would mean writing into its empty mount folder, onto the system disk."""
    if not config["mount_point"]:
        return
    point = os.path.realpath(config["mount_point"])
    require(
        point in mount_points(),
        f"nothing is mounted on {point}: the backup disk is missing. Nothing was written.",
    )
    require(
        Path(os.path.realpath(config["destination"])).is_relative_to(point),
        f"{config['destination']} is not on the disk mounted on {point}. Nothing was written.",
    )


def prepare(config: dict[str, Any]) -> dict[str, Any]:
    require_disk(config)
    folder = Path(config["destination"])
    changed = not os.path.lexists(folder)
    if changed:
        folder.parent.mkdir(parents=True, exist_ok=True)
        folder.mkdir(mode=0o700)
    require(folder.is_dir() and not folder.is_symlink(), f"{folder} is not a folder")
    require(folder.stat().st_uid == os.geteuid(), f"{folder} belongs to another account")
    if stat.S_IMODE(folder.stat().st_mode) != 0o700:
        folder.chmod(0o700)
        changed = True
    return {"changed": changed, "destination": str(folder)}


def destination(config: dict[str, Any]) -> Path:
    require_disk(config)
    folder = Path(config["destination"])
    require(folder.is_dir() and not folder.is_symlink(), f"the backup folder {folder} is missing")
    state = folder.stat()
    require(
        state.st_uid == os.geteuid() and stat.S_IMODE(state.st_mode) & 0o077 == 0,
        f"{folder} is open to other accounts; a backup holds secrets, so the folder must be root's alone (0700)",
    )
    return folder


def require_room(config: dict[str, Any], folder: Path, needed: int) -> None:
    free = shutil.disk_usage(folder).free
    require(
        free - needed >= int(config["min_free_gib"]) * GIB,
        f"too little room on {folder}: {size(free)} free, this needs {size(needed)}, and "
        f"{config['min_free_gib']} GiB must stay free. Nothing was copied.",
    )


# --- Finished backups --------------------------------------------------------------------------------------------


def finished(folder: Path) -> list[str]:
    """Names of the finished backups, oldest first."""
    if not folder.is_dir():
        return []
    return sorted(p.name for p in folder.iterdir() if NAME.fullmatch(p.name) and (p / RECORD).is_file())


def when(name: str) -> datetime:
    return datetime.strptime(name, NAME_FORMAT).replace(tzinfo=UTC)


def clear_leftovers(folder: Path) -> None:
    for path in folder.iterdir():
        if path.name.startswith(LEFTOVERS):
            shutil.rmtree(path)


def expire(config: dict[str, Any], folder: Path, newest: str) -> int:
    """Remove finished backups older than the days kept, never the newest one. Returns how many are left."""
    oldest = when(newest) - timedelta(days=int(config["keep_days"]))
    names = finished(folder)
    old = [name for name in names if when(name) < oldest and name != newest]
    for name in old:
        # Renamed first: a half removed backup must never look like a finished one.
        shutil.rmtree((folder / name).rename(folder / f".expired-{name}"))
    return len(names) - len(old)


# --- What is copied ----------------------------------------------------------------------------------------------


def outside(folder: Path, path: Path) -> None:
    here, there = Path(os.path.realpath(folder)), Path(os.path.realpath(path))
    require(
        not here.is_relative_to(there) and not there.is_relative_to(here),
        f"the backup folder {folder} and {path} are inside each other",
    )


def app_sources(config: dict[str, Any], folder: Path) -> dict[str, Path]:
    """The folders the app writes: name in the backup -> path on this host (a Docker volume is looked up)."""
    found: dict[str, Path] = {}
    for source in config["sources"]:
        place = source.get("path") or command(
            "docker", "volume", "inspect", "--format", "{{.Mountpoint}}", source["volume"]
        )
        path = Path(place.strip())
        require(path.is_dir(), f"{path} ({source['name']} of {config['app']}) is not a folder")
        outside(folder, path)
        found[source["name"]] = path
    return found


def host_paths(config: dict[str, Any], folder: Path) -> list[Path]:
    """Settings and state of the app's helpers on this host, which are not written by the app itself."""
    matches = {Path(match) for pattern in config["host_paths"] for match in glob.glob(pattern)}
    kept = [path for path in sorted(matches) if not matches & set(path.parents)]
    for path in kept:
        outside(folder, path)
    return kept


def copy(source: str, target: Path, before: Path | None, *options: str, allowed: tuple[int, ...] = (0,)) -> str:
    """rsync SOURCE into the new folder TARGET; files that are the same in BEFORE become hard links to it."""
    link = [f"--link-dest={before}"] if before is not None and before.is_dir() else []
    return command(*RSYNC, *options, *link, source, f"{target}/", allowed=allowed)


def measure(source: str, target: Path, before: Path | None) -> tuple[int, int]:
    """Bytes in SOURCE, and how many of them a copy would write."""
    said = copy(
        source,
        target,
        before,
        "--dry-run",
        "--stats",
        "--no-human-readable",
        allowed=(0, PARTIAL, VANISHED),
    )
    numbers = []
    for title in ("Total file size", "Total transferred file size"):
        found = re.search(rf"^{title}: ([0-9,]+)", said, re.MULTILINE)
        if found is None:
            raise BackupError(f"rsync did not say how much it would copy from {source}")
        numbers.append(int(found[1].replace(",", "")))
    return numbers[0], numbers[1]


def database_files(config: dict[str, Any], copied: Path) -> Path:
    """The one database file in a copy (some versions of an app keep it in another folder)."""
    places = [copied / config["database"]["source"] / path for path in config["database"]["paths"]]
    found = [path for path in places if path.is_file() and not path.is_symlink()]
    require(len(found) == 1, f"expected one database in the copy, found {len(found)}")
    return found[0]


def check_database(config: dict[str, Any], folder: Path, copied: Path) -> None:
    """Let SQLite check a second copy of the copied database: opening the backup itself would change it."""
    source = database_files(config, copied)
    with tempfile.TemporaryDirectory(dir=folder, prefix=".unfinished-check-") as work:
        fresh = Path(work) / source.name
        shutil.copyfile(source, fresh)
        for side in ("-wal", "-journal"):
            extra = source.with_name(source.name + side)
            if extra.is_file():
                shutil.copyfile(extra, fresh.with_name(fresh.name + side))
        connection = sqlite3.connect(fresh)
        try:
            result = connection.execute("PRAGMA integrity_check(1)").fetchall()
            tables = connection.execute(
                "SELECT count(*) FROM sqlite_master WHERE type = 'table' AND name = ?",
                (config["database"]["table"],),
            ).fetchone()
        except sqlite3.DatabaseError as error:
            raise BackupError(f"SQLite refuses the copy of the database: {error}") from error
        finally:
            connection.close()
    require(result == [("ok",)], "SQLite found errors in the copy of the database")
    require(tables == (1,), f"the copied database has no table {config['database']['table']}")


# --- The app -----------------------------------------------------------------------------------------------------


class App:
    """The app's one container. A note on disk says that a backup is stopping or has stopped it, until it runs again."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.name = config["app"]
        self.note = Path(config["state"]) / "stopped"
        self.stopped_at = 0.0
        # From the stop until it answers again.
        self.stopped_seconds = 0.0

    def compose(self, *arguments: str) -> str:
        return command("docker", "compose", *arguments, cwd=Path(self.config["project"]))

    def container(self) -> dict[str, Any]:
        service = self.config["service"]
        found = self.compose("ps", "--all", "--quiet", service).split()
        require(
            len(found) == 1,
            f"expected one {service} container in {self.config['project']}, found {len(found)}",
        )
        said = command(
            "docker",
            "container",
            "inspect",
            "--format",
            "{{.State.Running}} {{.Image}} {{.Config.Image}}",
            found[0],
        )
        running, image_id, image = said.split()
        return {"running": running == "true", "image_id": image_id, "image": image}

    def write_note(self, text: str) -> None:
        with self.note.open("w") as note:
            note.write(text)
            note.flush()
            os.fsync(note.fileno())

    def stop(self) -> None:
        self.write_note("stopping")
        self.compose("stop", f"--timeout={self.config['stop_seconds']}", self.config["service"])
        require(not self.container()["running"], f"{self.name} did not stop")
        self.write_note("stopped")

    def start(self) -> None:
        """Start it and take the note away. Not interrupted by a signal: this is what must not be left undone."""
        before = {number: signal.signal(number, signal.SIG_IGN) for number in SIGNALS}
        problem = ""
        try:
            for attempt in range(5):
                if attempt:
                    time.sleep(self.config["pause_seconds"])
                try:
                    # A stop that was cut off may still be going on in Docker, and a start would do nothing then.
                    if self.note.exists() and self.note.read_text() != "stopped":
                        self.stop()
                    self.compose("start", self.config["service"])
                    if self.container()["running"]:
                        self.note.unlink(missing_ok=True)
                        return
                    problem = "its container does not run after the start"
                except BackupError as error:
                    problem = str(error)
        finally:
            for number, handler in before.items():
                signal.signal(number, handler)
        raise BackupError(f"{self.name.upper()} IS STOPPED and could not be started again: {problem}")

    def start_if_left_stopped(self) -> bool:
        if not self.note.exists():
            return False
        self.start()
        return True

    @contextlib.contextmanager
    def stopped(self) -> Iterator[None]:
        """The app does not run inside this block. It is started again afterwards, whatever happened."""
        if not self.container()["running"]:
            print(f"{self.name} was not running: copied as it is, and not started")
            yield
            require(not self.container()["running"], f"{self.name} was started during the copy")
            return
        self.stopped_at = time.monotonic()
        try:
            self.stop()
            yield
            require(
                not self.container()["running"],
                f"{self.name} was started by something else during the copy, so the copy does not count",
            )
        finally:
            self.start()

    def answers(self) -> bool:
        """Wait until it answers after a start by this program; True at once when this program did not start it."""
        if not self.stopped_at:
            return True
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        until = time.monotonic() + self.config["answer_seconds"]
        while True:
            # Not listening yet, or another answer than a good one: ask again.
            quiet = contextlib.suppress(OSError, http.client.HTTPException)
            with quiet, opener.open(self.config["answers"], timeout=10):
                self.stopped_seconds = round(time.monotonic() - self.stopped_at, 1)
                return True
            if time.monotonic() >= until:
                self.stopped_seconds = round(time.monotonic() - self.stopped_at, 1)
                return False
            time.sleep(min(2, self.config["pause_seconds"]))


# --- One backup --------------------------------------------------------------------------------------------------


@contextlib.contextmanager
def lock(config: dict[str, Any], *, wait: bool) -> Iterator[None]:
    """One backup at a time. With wait, a backup that is being made is waited for."""
    with (Path(config["state"]) / "lock").open("w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError as error:
            raise BusyError("another backup is running") from error
        yield


def write_json(path: Path, content: dict[str, Any]) -> None:
    fresh = path.with_name(path.name + ".new")
    fresh.write_text(json.dumps(content, indent=1, sort_keys=True) + "\n")
    fresh.replace(path)


def make_backup(config: dict[str, Any], app: App) -> str:
    folder = destination(config)
    clear_leftovers(folder)
    sources = app_sources(config, folder)
    helpers = host_paths(config, folder)
    names = finished(folder)
    before = folder / names[-1] if names else None
    while (name := datetime.now(UTC).strftime(NAME_FORMAT)) in names:
        time.sleep(0.2)
    began = datetime.now(UTC)
    work, first = folder / f".unfinished-{name}", folder / f".unfinished-{name}-first"

    def old(*parts: str) -> Path | None:
        return before.joinpath(*parts) if before else None

    try:
        for path in (work, first):
            path.mkdir(mode=0o700)
        sizes = [measure(f"{path}/", first / part, old(part)) for part, path in sources.items()]
        for path in helpers:
            place = Path("host", *path.parent.parts[1:])
            (work / place).mkdir(parents=True, exist_ok=True)
            sizes.append(measure(str(path), work / place, old(*place.parts)))
        total, new = sum(both[0] for both in sizes), sum(both[1] for both in sizes)
        require_room(config, folder, new)

        for part, path in sources.items():
            copy(f"{path}/", first / part, old(part), allowed=(0, PARTIAL, VANISHED))
        # The database is always copied while the app is stopped, never taken over from the first copy.
        for path in config["database"]["paths"]:
            (first / config["database"]["source"] / path).unlink(missing_ok=True)
        with app.stopped():
            for part, path in sources.items():
                copy(f"{path}/", work / part, first / part)
        answered = app.answers()
        for path in helpers:
            place = Path("host", *path.parent.parts[1:])
            copy(str(path), work / place, old(*place.parts), allowed=(0, VANISHED))

        check_database(config, folder, work)
        container = app.container()
        write_json(
            work / RECORD,
            {
                "app": app.name,
                "name": name,
                "started": began.isoformat(timespec="seconds"),
                "finished": datetime.now(UTC).isoformat(timespec="seconds"),
                "stopped_seconds": app.stopped_seconds,
                "image": container["image"],
                "image_id": container["image_id"],
                "bytes": total,
                "new_bytes": new,
                "folders": {part: str(path) for part, path in sources.items()},
                "host": [str(path) for path in helpers],
            },
        )
        shutil.rmtree(first)
        command("sync", "--file-system", str(folder))
        work.rename(folder / name)
    finally:
        for path in (work, first):
            if path.exists():
                shutil.rmtree(path)
    left = expire(config, folder, name)
    print(
        f"{app.name} backup {folder / name}: {size(total)}, {size(new)} of it new; "
        f"{app.name} was down for {app.stopped_seconds} seconds; {left} backups kept"
    )
    require(
        answered,
        f"the backup {name} is complete, but {app.name} does not answer at {config['answers']} "
        f"{config['answer_seconds']} seconds after it was started again",
    )
    return name


def run(config: dict[str, Any]) -> None:
    last = Path(config["state"]) / "last-run.json"
    with lock(config, wait=False):
        outcome: dict[str, Any] = {
            "started": datetime.now(UTC).timestamp(),
            "ok": False,
            "error": "the run was cut off before it ended",
        }
        write_json(last, outcome)
        app = App(config)
        try:
            if app.start_if_left_stopped():
                print(f"{app.name} was still stopped by an earlier backup and was started again")
            outcome.update(ok=True, error="", name=make_backup(config, app))
        except (BackupError, OSError) as error:
            outcome["error"] = explain(error)
            raise
        finally:
            write_json(last, outcome)


def start_again(config: dict[str, Any]) -> None:
    app = App(config)
    if not app.note.exists():
        return
    # A backup that is being made starts the app itself.
    with contextlib.suppress(BusyError), lock(config, wait=False):
        if app.start_if_left_stopped():
            print(f"{app.name} was left stopped by a backup and was started again")


def status(config: dict[str, Any]) -> dict[str, Any]:
    last = Path(config["state"]) / "last-run.json"
    outcome = json.loads(last.read_text()) if last.is_file() else None
    return {
        "last_run": outcome,
        "hours_ago": round((time.time() - outcome["started"]) / 3600, 1) if outcome else None,
        "backups": finished(Path(config["destination"])),
    }


def stand_in(config: dict[str, Any]) -> dict[str, Any]:
    """Restore the app's folders of the newest backup, as the guide says, and compare every file by checksum."""
    with lock(config, wait=True):
        folder = destination(config)
        names = finished(folder)
        require(len(names) > 0, f"there is no finished backup in {folder}")
        backup, target = folder / names[-1], folder / STAND_IN
        if os.path.lexists(target):
            shutil.rmtree(target)
        target.mkdir(mode=0o700)
        parts = [source["name"] for source in config["sources"]]
        for part in parts:
            require_room(config, folder, measure(f"{backup / part}/", target / part, None)[1])
            copy(f"{backup / part}/", target / part, None)
            differences = copy(
                f"{backup / part}/", target / part, None, "--dry-run", "--checksum", "--delete", "--itemize-changes"
            )
            require(not differences.strip(), f"the restored {part} differs from the backup {backup.name}")
        check_database(config, folder, target)
        return {"name": backup.name, "path": str(target), **App(config).container()}


ACTIONS = {
    "prepare": prepare,
    "run": run,
    "start-again": start_again,
    "status": status,
    "stand-in": stand_in,
}


def interrupted(number: int, _frame: Any) -> None:
    raise BackupError(f"it was interrupted ({signal.Signals(number).name})")


def main(arguments: list[str]) -> int:
    if len(arguments) != 2 or arguments[0] not in ACTIONS:
        print(f"usage: backup.py {'|'.join(ACTIONS)} CONFIG", file=sys.stderr)
        return 2
    os.umask(0o077)
    for number in SIGNALS:
        signal.signal(number, interrupted)
    app = "App"
    try:
        config = json.loads(Path(arguments[1]).read_text("utf-8"))
        app = config["app"]
        answer = ACTIONS[arguments[0]](config)
        if answer is not None:
            print(json.dumps(answer))
        return 0
    except (BackupError, OSError) as error:
        print(f"{app} backup: {explain(error)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
