# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small machine for the backup tests: an app with a real SQLite file and real Git repositories in a temporary
folder, and stand-ins for docker, systemctl and sudo. rsync, git, SQLite and the backup program are the real ones.

Every docker and rsync call is counted. A test can put a shell command before any of them (HOOKS): to make that call
fail, to kill the backup, or to change something while the backup is at that step.
"""

import http.server
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = ROOT / "roles/forgejo/files/backup.py"
IMAGE_ID = "sha256:" + "ab" * 32
SECRET = "do-not-print-this-key"

COUNTED = r"""
import json, os, pathlib, subprocess, sys
world = pathlib.Path(os.environ["BACKUP_WORLD"])
def step(kind, line):
    with (world / "calls.log").open("a") as log:
        log.write(kind + " " + line + "\n")
    number = sum(1 for each in (world / "calls.log").read_text().splitlines() if each.startswith(kind + " "))
    hooks = json.loads((world / "hooks.json").read_text())
    hook = hooks.get(f"{kind} {number}")
    if hook:
        code = subprocess.run(["sh", "-c", hook], cwd=world).returncode
        if code:
            sys.exit(f"{kind} call {number} fails in this test")
"""

DOCKER = (
    f"#!{sys.executable}\n"
    + COUNTED
    + r"""
args = sys.argv[1:]
step("docker", " ".join(args))
running = world / "running"
if args[:2] == ["volume", "inspect"]:
    print(world / "volume")
elif args[:2] == ["container", "inspect"]:
    print(running.read_text(), os.environ["BACKUP_IMAGE_ID"], "example.invalid/app:1.2.3")
elif args[:2] == ["compose", "ps"]:
    print("c0ffee")
elif args[:2] == ["compose", "stop"]:
    if running.read_text() == "true":
        # What an app does when it stops: it writes its last changes.
        last = world / "last-words.sh"
        if last.exists():
            subprocess.run(["sh", str(last)], cwd=world, check=True)
    running.write_text("false")
elif args[:2] == ["compose", "start"]:
    running.write_text("true")
elif args[0] == "run":
    # Runs what the image would run on the mounted folder, without the image.
    mount = next(a for a in args if a.startswith("--volume=")).split("=", 1)[1].split(":")
    entry = next(a for a in args if a.startswith("--entrypoint=")).split("=", 1)[1]
    if entry == "/bin/sh":
        script = args[args.index("-c") + 1]
        lines = sys.stdin.read().replace(mount[1], mount[0])
        git = {**os.environ, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "*"}
        sys.exit(subprocess.run(["sh", "-c", script], input=lines, text=True, env=git).returncode)
    # The app opens (and changes) the database of the folder it is given.
    import sqlite3
    with sqlite3.connect(next(pathlib.Path(mount[0]).rglob("*.db"))) as database:
        database.execute("CREATE TABLE opened_by_the_image (id INTEGER)")
    print("opened")
else:
    sys.exit(f"docker {args}: not in this test")
"""
)

# The real rsync, counted. "rsync N" in the hooks is the Nth call that copies (measuring calls are not counted).
RSYNC = (
    f"#!{sys.executable}\n"
    + COUNTED
    + r"""
args = sys.argv[1:]
if "--dry-run" not in args:
    step("rsync", " ".join(args))
real = os.environ["BACKUP_RSYNC"]
os.execv(real, [real, *args])
"""
)

# For a machine without rsync (the CI image), or with BACKUP_TEST_RSYNC_STANDIN=1: the calls the program makes, done
# in Python. Copies a tree with modes and times, links what is the same in --link-dest, and says what differs.
RSYNC_STANDIN = (
    f"#!{sys.executable}\n"
    + r"""
import filecmp, os, shutil, stat, sys
options = [a for a in sys.argv[1:] if a.startswith("-")]
source, target = [a for a in sys.argv[1:] if not a.startswith("-")]
known = {"-aHAX", "--numeric-ids", "--modify-window=-1", "--dry-run", "--stats", "--no-human-readable", "--checksum",
         "--delete", "--itemize-changes"}
links = [o.split("=", 1)[1] for o in options if o.startswith("--link-dest=")]
unknown = [o for o in options if o not in known and not o.startswith("--link-dest=")]
if unknown:
    sys.exit(f"this stand-in does not know {unknown}")
dry, total, moved = "--dry-run" in options, 0, 0
if source.endswith("/"):
    pairs = [(source.rstrip("/"), target.rstrip("/"), "")]
else:
    pairs = [(source, os.path.join(target, os.path.basename(source)), os.path.basename(source))]
def same(path, other):
    if not os.path.lexists(other):
        return False
    a, b = os.lstat(path), os.lstat(other)
    alike = (a.st_mode, a.st_uid, a.st_gid, a.st_size) == (b.st_mode, b.st_uid, b.st_gid, b.st_size)
    if "--checksum" in options:
        return alike and filecmp.cmp(path, other, shallow=False)
    return alike and a.st_mtime_ns == b.st_mtime_ns
folders = []
for top, goal, prefix in pairs:
    for base, names, files in os.walk(top):
        inside = os.path.relpath(base, top)
        place = os.path.normpath(os.path.join(goal, inside))
        if not dry:
            os.makedirs(place, exist_ok=True)
            folders.append((base, place))
        for name in files + [n for n in names if os.path.islink(os.path.join(base, n))]:
            path, out = os.path.join(base, name), os.path.join(place, name)
            state = os.lstat(path)
            if "--itemize-changes" in options:
                if os.path.islink(path):
                    if not os.path.islink(out) or os.readlink(out) != os.readlink(path):
                        print("cL " + out)
                elif not same(path, out):
                    print(">f " + out)
                continue
            if stat.S_ISLNK(state.st_mode):
                if not dry:
                    os.symlink(os.readlink(path), out)
                continue
            total += state.st_size
            old = next((o for o in (os.path.join(l, prefix, inside, name) for l in links) if same(path, o)), None)
            if old is None:
                moved += state.st_size
            if dry:
                continue
            if old is not None:
                os.link(os.path.normpath(old), out)
            else:
                shutil.copyfile(path, out)
                shutil.copystat(path, out)
    if "--delete" in options:
        for base, _, files in os.walk(goal):
            for name in files:
                if not os.path.lexists(os.path.join(top, os.path.relpath(base, goal), name)):
                    print("*deleting " + name)
for base, place in reversed(folders):
    shutil.copystat(base, place)
if "--stats" in options:
    print(f"Total file size: {total} bytes\nTotal transferred file size: {moved} bytes")
"""
)

SUDO = """#!/bin/sh
while [ $# -gt 0 ]; do
  case "$1" in -u|-p) shift 2;; -*) shift;; *) break;; esac
done
exec "$@"
"""

# Units are files in $BACKUP_UNITS. Starting a service runs its ExecStart and then its ExecStopPost, as systemd does.
SYSTEMCTL = (
    f"#!{sys.executable}\n"
    + r"""
import json, os, pathlib, shlex, subprocess, sys
units, world = pathlib.Path(os.environ["BACKUP_UNITS"]), pathlib.Path(os.environ["BACKUP_WORLD"])
with (world / "systemctl.log").open("a") as log:
    log.write(" ".join(sys.argv[1:]) + "\n")
state_file = world / "systemd.json"
state = json.loads(state_file.read_text()) if state_file.exists() else {}
args = [a for a in sys.argv[1:] if not a.startswith("-")]
action, unit = args[0], (args + [""])[1]
mine = state.setdefault(unit, {"active": False, "enabled": False})
path = units / unit
if action == "show":
    loaded = path.is_file()
    print(f"Id={unit}\nLoadState={'loaded' if loaded else 'not-found'}")
    print(f"ActiveState={'active' if mine['active'] else 'inactive'}\nSubState=dead")
    print(f"UnitFileState={'enabled' if mine['enabled'] else 'disabled'}")
elif action == "is-enabled":
    print("enabled" if mine["enabled"] else "disabled")
    sys.exit(0 if mine["enabled"] else 1)
elif action in ("enable", "disable"):
    mine["enabled"] = action == "enable"
elif action == "stop":
    mine["active"] = False
elif action in ("start", "restart") and unit.endswith(".timer"):
    mine["active"] = True
elif action in ("start", "restart"):
    lines = path.read_text().splitlines()
    codes = []
    for kind in ("ExecStart=", "ExecStopPost="):
        for line in lines:
            if line.startswith(kind):
                words = shlex.split(line.split("=", 1)[1])
                if not os.path.exists(words[0]):
                    words[0] = sys.executable
                codes.append(subprocess.run(words, stdout=(world / "journal.log").open("a"), stderr=2).returncode)
    if any(codes):
        sys.exit(f"Job for {unit} failed because the control process exited with error code.")
state_file.write_text(json.dumps(state))
"""
)


def executable(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(0o755)


class Machine:
    """The temporary machine. Paths: volume (the app's data), deployment, etc (a helper's settings), backups, state."""

    def __init__(self, top: Path) -> None:
        self.top = top
        self.volume, self.deployment = top / "volume", top / "deployment"
        self.helper, self.backups, self.state = top / "etc/helper", top / "disk/backups", top / "state"
        self.bin = top / "bin"
        for folder in (self.bin, self.state, self.deployment, self.helper, self.volume / "packages/ab"):
            folder.mkdir(parents=True)
        self.executables()
        (top / "hooks.json").write_text("{}")
        (top / "calls.log").write_text("")
        (top / "running").write_text("true")
        self.make_app()
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Healthy)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/"
        self.environment = {
            **os.environ,
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "BACKUP_WORLD": str(top),
            "BACKUP_IMAGE_ID": IMAGE_ID,
            "BACKUP_RSYNC": self.rsync,
            "http_proxy": "http://127.0.0.1:9/",
        }
        self.settings: dict[str, Any] = {
            "app": "Example",
            "destination": str(self.backups),
            "mount_point": "",
            "keep_days": 14,
            "min_free_gib": 0,
            "state": str(self.state),
            "project": str(self.deployment),
            "service": "web",
            "answers": self.url,
            "stop_seconds": 1,
            "answer_seconds": 5,
            "pause_seconds": 0,
            "sources": [
                {"name": "data", "volume": "example_data"},
                {"name": "deployment", "path": str(self.deployment)},
            ],
            "host_paths": [str(top / "etc/hel*")],
            "database": {"source": "data", "paths": ["data/gitea.db", "gitea.db"], "table": "version"},
        }

    def executables(self) -> None:
        real = shutil.which("rsync")
        if real is None or os.environ.get("BACKUP_TEST_RSYNC_STANDIN") == "1":
            real = str(self.bin / "rsync-standin")
            executable(Path(real), RSYNC_STANDIN)
        self.rsync = real
        for name, text in (("docker", DOCKER), ("rsync", RSYNC), ("sudo", SUDO), ("systemctl", SYSTEMCTL)):
            executable(self.bin / name, text)

    def make_app(self) -> None:
        """Data laid out as Forgejo lays out its volume."""
        (self.volume / "custom/conf").mkdir(parents=True)
        (self.volume / "custom/conf/app.ini").write_text(
            "APP_NAME = Example\n[repository]\nROOT = /var/lib/gitea/git/repositories\n"
            f"[security]\nSECRET_KEY = {SECRET}\n"
        )
        (self.volume / "packages/ab/blob").write_bytes(os.urandom(200_000))
        self.database = self.volume / "data/gitea.db"
        self.database.parent.mkdir()
        self.sql(
            "CREATE TABLE version (id INTEGER, version INTEGER)",
            "INSERT INTO version VALUES (1, 305)",
            'CREATE TABLE "user" (id INTEGER, lower_name TEXT)',
            "INSERT INTO \"user\" VALUES (1, 'owner')",
            "CREATE TABLE repository (id INTEGER, owner_id INTEGER, lower_name TEXT, status INTEGER)",
            "INSERT INTO repository VALUES (1, 1, 'one', 0), (2, 1, 'empty', 0), (3, 1, 'being-migrated', 1)",
            "CREATE TABLE note (text TEXT)",
        )
        self.database.chmod(0o640)
        self.repositories = self.volume / "git/repositories/owner"
        self.repositories.mkdir(parents=True)
        for name in ("one", "empty"):
            self.git("init", "-q", "--bare", str(self.repositories / f"{name}.git"))
        tree = self.top / "tree"
        self.git("clone", "-q", str(self.repositories / "one.git"), str(tree))
        (tree / "README").write_text("hello\n")
        self.git("-C", str(tree), "add", "README")
        self.git("-C", str(tree), "commit", "-q", "-m", "first")
        self.git("-C", str(tree), "push", "-q", "origin", "HEAD")
        (self.deployment / "compose.yml").write_text("name: example\n")
        (self.helper / "password").write_text(SECRET)
        (self.helper / "password").chmod(0o600)

    def git(self, *arguments: str) -> None:
        names = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")
        quiet = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
        subprocess.run(
            ["git", *arguments],
            env={**os.environ, **dict.fromkeys(names, "example@example.invalid"), **quiet},
            check=True,
            capture_output=True,
        )

    def sql(self, *statements: str) -> None:
        connection = sqlite3.connect(self.database)
        with connection:
            for statement in statements:
                connection.execute(statement)
        connection.close()

    def hook(self, **hooks: str) -> None:
        """hook(rsync_3="exit 1") puts a shell command before the third copying rsync call from now on."""
        (self.top / "calls.log").write_text("")
        (self.top / "hooks.json").write_text(json.dumps({k.replace("_", " "): v for k, v in hooks.items()}))

    def config(self, **changes: Any) -> Path:
        path = self.top / "config.json"
        path.write_text(json.dumps({**self.settings, **changes}))
        return path

    def run(self, action: str = "run", **changes: Any) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-I", str(PROGRAM), action, str(self.config(**changes))],
            env=self.environment,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )

    def calls(self, kind: str) -> list[str]:
        lines = (self.top / "calls.log").read_text().splitlines()
        return [line.split(" ", 1)[1] for line in lines if line.startswith(kind + " ")]

    @property
    def runs(self) -> bool:
        return (self.top / "running").read_text() == "true"

    def names(self) -> list[str]:
        """Everything in the backup folder, so also what a failed run left behind."""
        return sorted(p.name for p in self.backups.iterdir()) if self.backups.exists() else []

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class Healthy(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.end_headers()

    def log_message(self, *_arguments: Any) -> None:
        """Quiet."""


def machine(top: Path) -> Iterator[Machine]:
    made = Machine(top)
    try:
        yield made
    finally:
        made.close()


def tree(top: Path, *, times: bool = True) -> dict[str, tuple]:
    """Every file and folder below top with its mode, its time and its content (or where a link points)."""
    found = {}
    for path in sorted(top.rglob("*")):
        state = path.lstat()
        content = os.readlink(path) if path.is_symlink() else path.read_bytes() if path.is_file() else None
        found[str(path.relative_to(top))] = (
            state.st_mode,
            state.st_mtime_ns if times and not path.is_symlink() else 0,
            content,
        )
    return found
