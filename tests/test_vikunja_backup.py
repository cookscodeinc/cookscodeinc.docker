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

from backup_helper import (
    NEW,
    OLD,
    ROOT,
    StubHost,
    compose_file,
    guide_commands,
    include,
    real_helper,
    real_host,
    replace_once,
    same,
    shell,
)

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


def contents(base: Path, live: Path = Path("/nowhere")) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-I", str(PROGRAM), str(base / "db/vikunja.db"), str(base / "files"), str(live)],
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
    (tmp_path / "live").mkdir()
    (tmp_path / "live/7").write_bytes(b"12345")
    done = contents(tmp_path, tmp_path / "live")
    assert done.returncode == 1 and "1 of 1 attached files are not whole in the copy: 7. " in done.stderr
    assert "live data has them, so the backup is at fault" in done.stderr
    assert "lacks them too, so they were lost before the backup" in contents(tmp_path, tmp_path / "files").stderr


@pytest.mark.parametrize("table", ["users", "projects"])
def test_an_empty_database_is_noticed(tmp_path: Path, table: str) -> None:
    fill(tmp_path)
    with sqlite3.connect(tmp_path / "db/vikunja.db") as database:
        database.execute(f"DELETE FROM {table}")
    assert "no accounts, or cards without a board" in contents(tmp_path).stderr


def test_the_program_runs_with_the_python_of_an_older_host() -> None:
    ast.parse(PROGRAM.read_text("utf-8"), feature_version=(3, 9))


def accept(host: StubHost, database: str = "deployment/db/vikunja.db", **variables: Any) -> tuple[int, str]:
    return host.play(
        include("vikunja", "backup_accept"),
        **PRESENT,
        stub_database=database,
        stub_live={"deployment": "/opt/vikunja"},
        **variables,
    )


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
    assert given["container_engine"] == "docker"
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
    code, said = accept(host, "db/vikunja.db", **moved)
    assert code == 0 and "1 boards, 1 cards, 2 accounts and 1 attached files" in said, said


def test_the_running_image_opens_the_stand_in(tmp_path: Path) -> None:
    host = StubHost(tmp_path)
    fill(host.stand_in / "deployment")
    code, said = accept(host)
    assert code == 0, said
    assert "it holds 1 boards, 1 cards, 2 accounts and 1 attached files" in said and "keep me" not in said
    assert "proved Vikunja (cookscodeinc-vikunja-backup) in /var/backups/cookscodeinc-vikunja" in said
    ((call, _),) = host.docker()
    assert call == [
        "run",
        "--user=1000:1000",
        f"--volume={host.stand_in}/deployment/db:/db",
        "--env=VIKUNJA_CORS_ENABLE=false",
        "--env=VIKUNJA_DATABASE_PATH=/db/vikunja.db",
        "--env=VIKUNJA_DATABASE_TYPE=sqlite",
        "--env=VIKUNJA_FILES_BASEPATH=/db/files",
        "--entrypoint=/app/vikunja/vikunja",
        "sha256:abab",
        "user",
        "list",
    ]
    assert not host.stand_in.exists()


@pytest.mark.parametrize("problem", ["database", "file"])
def test_a_refused_restore_fails_the_run_and_the_stand_in_goes(tmp_path: Path, problem: str) -> None:
    host = StubHost(tmp_path)
    fill(host.stand_in / "deployment")
    if problem == "file":
        shutil.copytree(host.stand_in / "deployment", host.live)
        (host.stand_in / "deployment/files/7").unlink()
    refused = {"docker_code": int(problem == "database"), "vikunja_base_dir": str(host.live)}
    code, said = accept(host, verbose=True, **refused)
    assert code != 0 and not host.stand_in.exists()
    assert problem == "database" or (
        "1 of 1 attached files are not whole in the copy" in said and "live data has them" in said
    )
    # The reason, and not the program that found it, also with -v.
    assert "import sqlite3" not in said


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


@real_helper
def test_the_boards_are_backed_up_and_the_restore_is_proven(host: Any) -> None:
    code, said = host.play(include("vikunja", "backup", "backup_accept"))
    assert code == 0, said
    said = " ".join(said.split())
    assert "1 boards, 1 cards, 2 accounts and 1 attached files" in said and "Vikunja's own proof passed" in said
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
@pytest.mark.parametrize("upgraded", [False, True], ids=["the same version", "after an upgrade"])
def test_the_guides_restore_commands_bring_every_board_back(host: Any, upgraded: bool) -> None:
    compose_file(host, "vikunja", OLD)
    assert host.play(include("vikunja", "backup"))[0] == 0
    assert shell(host, "systemctl start cookscodeinc-vikunja-backup.service").returncode == 0
    (name,) = host.names()
    if upgraded:
        compose_file(host, "vikunja", NEW)
    shutil.rmtree(host.deployment / "files")
    with sqlite3.connect(host.deployment / "db/vikunja.db") as database:
        database.execute("DROP TABLE tasks")
    shutil.copytree(host.deployment, host.top / "spoiled")

    script = guide_commands(ROLE / "README.md", "## How to restore")
    script = replace_once(script, "/var/backups/cookscodeinc-vikunja/20260131T045000Z", str(host.backups / name))
    script = replace_once(script, "PROJECT=/opt/vikunja", f"PROJECT={host.deployment}")
    script = replace_once(script, "http://127.0.0.1:3456/", host.url)
    # The last step, when everything has been looked at, removes what was set aside: not yet.
    script = replace_once(script, 'rm --recursive "$PROJECT.before-restore"\n', "")
    host.systemctl()
    done = shell(host, script)
    assert done.returncode == 0, done.stderr
    assert OLD in done.stdout  # step 2 shows which version made the backup
    assert host.systemctl() == [
        "stop cookscodeinc-vikunja-backup.timer cookscodeinc-vikunja-backup.service",
        "start cookscodeinc-vikunja-backup.timer",
    ]
    assert same(host.deployment, host.backups / name / "deployment")
    assert host.runs and (host.top / "image").read_text() == OLD
    assert f"{host.url}api/v1/info" in (host.top / "curl.log").read_text()
    # A second time: nothing is nested or lost.
    assert "Directory not empty" in shell(host, script).stderr
    assert same(host.top / "deployment.before-restore", host.top / "spoiled")
    # And back to what was there before.
    head = script[: script.index("grep ")]
    done = shell(host, f"set -e\n{head}\n" + guide_commands(ROLE / "README.md", "### Going back"))
    assert done.returncode == 0, done.stderr
    assert same(host.deployment, host.top / "spoiled") and host.runs
    assert (host.top / "image").read_text() == (NEW if upgraded else OLD)


@real_helper
def test_the_guide_brings_a_database_in_a_folder_of_its_own_back(host: Any) -> None:
    moved = host.top / "boards-database"
    (host.deployment / "db").rename(moved)
    assert host.play(include("vikunja", "backup"), vikunja_db_dir=str(moved))[0] == 0
    assert shell(host, "systemctl start cookscodeinc-vikunja-backup.service").returncode == 0
    (name,) = host.names()
    (moved / "vikunja.db").write_bytes(b"damaged")
    script = guide_commands(ROLE / "README.md", "### Files or database in a folder of their own")
    done = shell(host, f"BACKUP={host.backups / name}\n{script}")
    assert done.returncode == 0, done.stderr
    assert same(moved, host.backups / name / "db")
    assert (host.top / "boards-database.before-restore/vikunja.db").read_bytes() == b"damaged"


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
    # What the entry points read besides (vars/main.yml): a site that moved a folder must be able to say so.
    read = {"vikunja_container_engine", "vikunja_base_dir", "vikunja_files_dir", "vikunja_db_dir"}
    assert read < set(options["backup"]["options"])
    for name in read:
        assert options["backup"]["options"][name]["default"] == options["main"]["options"][name]["default"], name
