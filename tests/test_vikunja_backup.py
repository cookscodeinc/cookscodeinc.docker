# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The vikunja role's backup and backup_accept: the values it gives the shared helper, its own proof of a restore, and
the README's restore commands, run as they are written. backup_helper.py says where the real helper runs."""

import ast
import json
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from backup_helper import ROOT, StubHost, include, real_helper, real_host, replace_once, restore_commands

ROLE = ROOT / "roles/vikunja"
PROGRAM = ROLE / "files/backup_contents.py"
PRESENT = {"vikunja_backup_state": "present"}


def fill(base: Path, *, database: str = "db/vikunja.db", files: str = "files") -> None:
    """The parts of Vikunja's data that the proof reads: accounts, boards, cards, and one attached file."""
    for path in (base / files, (base / database).parent):
        path.mkdir(parents=True, exist_ok=True)
    (base / files / "7").write_bytes(b"12345")
    connection = sqlite3.connect(base / database)
    connection.executescript(
        """CREATE TABLE users (id INTEGER); INSERT INTO users VALUES (1), (2);
        CREATE TABLE projects (id INTEGER); INSERT INTO projects VALUES (1);
        CREATE TABLE tasks (id INTEGER, title TEXT); INSERT INTO tasks VALUES (1, 'keep me');
        CREATE TABLE files (id INTEGER, name TEXT, size INTEGER); INSERT INTO files VALUES (7, 'a.png', 5);"""
    )
    connection.commit()
    connection.close()


def contents(base: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-I", str(PROGRAM), str(base / "db/vikunja.db"), str(base / "files")],
        capture_output=True,
        text=True,
        check=False,
    )


def test_what_the_database_names_is_counted(tmp_path: Path) -> None:
    fill(tmp_path)
    done = contents(tmp_path)
    assert json.loads(done.stdout) == {"users": 2, "projects": 1, "tasks": 1, "files": 1}, done.stderr


@pytest.mark.parametrize("damage", ["missing", "cut off"])
def test_a_missing_or_shortened_attachment_is_noticed(tmp_path: Path, damage: str) -> None:
    fill(tmp_path)
    path = tmp_path / "files/7"
    path.unlink() if damage == "missing" else path.write_bytes(b"1")
    done = contents(tmp_path)
    assert done.returncode == 1 and "1 of 1 attached files are not in the copy: 7" in done.stderr


@pytest.mark.parametrize("table", ["users", "projects"])
def test_an_empty_database_is_noticed(tmp_path: Path, table: str) -> None:
    fill(tmp_path)
    with sqlite3.connect(tmp_path / "db/vikunja.db") as database:
        database.execute(f"DELETE FROM {table}")
    assert "no accounts, or cards without a board" in contents(tmp_path).stderr


def test_the_program_runs_with_the_python_of_an_older_host() -> None:
    ast.parse(PROGRAM.read_text("utf-8"), feature_version=(3, 9))


# --- The role with a stand-in of the helper ------------------------------------------------------------------------


def test_the_helper_gets_vikunjas_values(tmp_path: Path) -> None:
    host = StubHost(tmp_path)
    code, said = host.play(include("vikunja", "backup"))
    assert code == 0, said
    given = host.given()
    assert (given["state"], given["dir"]) == ("absent", "/var/backups/cookscodeinc-vikunja")
    code, said = host.play(
        include("vikunja", "backup"),
        **PRESENT,
        vikunja_backup_dir="/mnt/disk/vikunja",
        vikunja_backup_mount_point="/mnt/disk",
        vikunja_backup_time="03:15",
        vikunja_backup_keep_days=30,
        vikunja_backup_min_free_gib=5,
        vikunja_backup_longest_stop_minutes=10,
        vikunja_backup_accepted_links=["/srv/link"],
    )
    assert code == 0, said
    given = host.given()
    assert (given["state"], given["app"], given["unit"]) == ("present", "Vikunja", "cookscodeinc-vikunja-backup")
    assert (given["dir"], given["mount_point"], given["time"]) == ("/mnt/disk/vikunja", "/mnt/disk", "03:15")
    assert [int(given[name]) for name in ("keep_days", "min_free_gib", "longest_stop_minutes")] == [30, 5, 10]
    assert given["accepted_links"] == ["/srv/link"]
    assert (given["project"], given["service"]) == ("/opt/vikunja", "vikunja")
    assert given["answers_url"] == "http://127.0.0.1:3456/api/v1/info"
    assert given["sources"] == [{"name": "deployment", "path": "/opt/vikunja"}]
    assert given["database"] == {"source": "deployment", "paths": ["db/vikunja.db"], "table": "tasks"}


def test_folders_a_site_moved_are_backed_up_too(tmp_path: Path) -> None:
    host = StubHost(tmp_path)
    moved = {"vikunja_files_dir": "/srv/vikunja-files", "vikunja_db_dir": "/srv/vikunja-db"}
    code, said = host.play(include("vikunja", "backup"), **PRESENT, **moved)
    assert code == 0, said
    assert host.given()["sources"] == [
        {"name": "deployment", "path": "/opt/vikunja"},
        {"name": "files", "path": "/srv/vikunja-files"},
        {"name": "db", "path": "/srv/vikunja-db"},
    ]
    assert host.given()["database"] == {"source": "db", "paths": ["vikunja.db"], "table": "tasks"}
    fill(host.stand_in, database="db/vikunja.db", files="files")
    code, said = host.play(include("vikunja", "backup_accept"), **PRESENT, **moved)
    assert code == 0 and "1 boards, 1 cards, 2 accounts and 1 attached files" in said, said


def test_the_running_image_opens_the_stand_in_without_network(tmp_path: Path) -> None:
    host = StubHost(tmp_path)
    fill(host.stand_in / "deployment")
    code, said = host.play(include("vikunja", "backup_accept"), **PRESENT)
    assert code == 0, said
    assert "it holds 1 boards, 1 cards, 2 accounts and 1 attached files" in said
    assert "checked the last run of Vikunja (cookscodeinc-vikunja-backup)" in said and "keep me" not in said
    ((call, _),) = host.docker()
    assert {"--rm", "--network=none", "--cap-drop=ALL", "--user=1000:1000"} < set(call)
    assert (
        f"--volume={host.stand_in}/deployment/db:/db" in call and "--env=VIKUNJA_DATABASE_PATH=/db/vikunja.db" in call
    )
    assert call[-4:] == ["--entrypoint=/app/vikunja/vikunja", "sha256:abab", "user", "list"]
    assert not host.stand_in.exists()


@pytest.mark.parametrize("problem", ["database", "file"])
def test_a_refused_restore_fails_the_run_and_the_stand_in_goes(tmp_path: Path, problem: str) -> None:
    host = StubHost(tmp_path)
    fill(host.stand_in / "deployment")
    if problem == "file":
        (host.stand_in / "deployment/files/7").unlink()
    code, said = host.play(include("vikunja", "backup_accept"), docker_code=int(problem == "database"), **PRESENT)
    assert code != 0 and not host.stand_in.exists()
    assert problem == "database" or "1 of 1 attached files are not in the copy" in said


# --- The role with the real helper ---------------------------------------------------------------------------------


@pytest.fixture
def host(tmp_path: Path) -> Iterator[Any]:
    made = real_host(tmp_path)
    fill(made.deployment)
    # Vikunja has no address setting of its own for this check: the small machine's port is the host's port.
    port = made.server.server_port
    made.variables.update(
        vikunja_backup_dir=str(made.backups),
        vikunja_backup_min_free_gib=0,
        vikunja_base_dir=str(made.deployment),
        vikunja_external_port=port,
        **PRESENT,
    )
    try:
        yield made
    finally:
        made.close()


def same(one: Path, other: Path) -> bool:
    done = subprocess.run(["diff", "-r", "--no-dereference", str(one), str(other)], check=False, capture_output=True)
    return done.returncode == 0


@real_helper
def test_the_boards_are_backed_up_and_the_restore_is_proven(host: Any) -> None:
    code, said = host.play(include("vikunja", "backup", "backup_accept"))
    assert code == 0, said
    assert "1 boards, 1 cards, 2 accounts and 1 attached files" in " ".join(said.split())
    assert sorted(path.name for path in host.units.iterdir()) == [
        "cookscodeinc-vikunja-backup-start-again.service",
        "cookscodeinc-vikunja-backup.service",
        "cookscodeinc-vikunja-backup.timer",
    ]
    (name,) = host.names()  # the stand-in is gone
    assert same(host.backups / name / "deployment", host.deployment) and host.runs
    code, said = host.play(include("vikunja", "backup", "backup_accept"))
    assert code == 0 and "changed=0" in said and len(host.names()) == 2, said
    code, said = host.play(include("vikunja", "backup"), vikunja_backup_state="absent")
    assert code == 0 and host.files() == [] and len(host.names()) == 2, said


@real_helper
def test_the_guides_restore_commands_bring_every_board_back(host: Any) -> None:
    assert host.play(include("vikunja", "backup", "backup_accept"))[0] == 0
    (name,) = host.names()
    shutil.rmtree(host.deployment / "files")
    with sqlite3.connect(host.deployment / "db/vikunja.db") as database:
        database.execute("DROP TABLE tasks")

    script = restore_commands(ROLE / "README.md")
    script = replace_once(script, "/var/backups/cookscodeinc-vikunja/20260131T045000Z", str(host.backups / name))
    script = replace_once(script, "PROJECT=/opt/vikunja", f"PROJECT={host.deployment}")
    script = replace_once(script, "http://127.0.0.1:3456/", host.url)
    (host.bin / "curl").write_text('#!/bin/sh\necho "curl $*" >> "$BACKUP_WORLD/curl.log"\n')
    (host.bin / "curl").chmod(0o755)
    host.systemctl()
    done = subprocess.run(
        ["bash", "-c", script], env=host.environment, capture_output=True, text=True, check=False, timeout=60
    )
    assert done.returncode == 0, done.stderr
    assert host.systemctl() == ["stop cookscodeinc-vikunja-backup.timer cookscodeinc-vikunja-backup.service"]
    assert same(host.deployment, host.backups / name / "deployment")
    assert (host.top / "deployment.before-restore").is_dir()
    assert host.runs and f"{host.url}api/v1/info" in (host.top / "curl.log").read_text()


def test_the_settings_are_documented() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text("utf-8"))
    names = [name for name in defaults if name.startswith("vikunja_backup_")]
    assert len(names) == 8 and defaults["vikunja_backup_state"] == "absent"
    guide = (ROLE / "README.md").read_text("utf-8")
    options = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text("utf-8"))["argument_specs"]
    for name in names:
        assert f"| `{name}` |" in guide, name
        assert options["backup"]["options"][name]["default"] == defaults[name], name
    assert options["backup_accept"]["options"] == options["backup"]["options"]
