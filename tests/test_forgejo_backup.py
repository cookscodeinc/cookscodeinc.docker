# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The forgejo role's backup and backup_accept: the values it gives the shared helper, its own proof of a restore, and
the guide's restore commands, run as they are written. backup_helper.py says where the real helper runs."""

import ast
import hashlib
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
    STAND_IN,
    UTILS,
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

ROLE = ROOT / "roles/forgejo"
PROGRAM = ROLE / "files/backup_contents.py"
MOUNT = "/var/lib/gitea"
PRESENT = {"forgejo_backup_state": "present"}
SECRET = "do-not-print-this-key"


# --- What a restored copy must hold (files/backup_contents.py) -----------------------------------------------------


def fill(data: Path) -> dict[str, Path]:
    """A data volume as Forgejo lays it out, with one attachment, one LFS file and one package file."""
    (data / "custom/conf").mkdir(parents=True)
    (data / "custom/conf/app.ini").write_text(
        f"APP_NAME = Example\n[server]\nAPP_DATA_PATH = {MOUNT}/data\nLFS_CONTENT_PATH = {MOUNT}/git/lfs\n"
        f"[repository]\nROOT = {MOUNT}/git/repositories\n[security]\nSECRET_KEY = {SECRET}\n"
    )
    for name in ("one.git", "one.wiki.git", "empty.git"):
        (data / "git/repositories/owner" / name).mkdir(parents=True)
        (data / "git/repositories/owner" / name / "HEAD").write_text("ref: refs/heads/main\n")
    (data / "data").mkdir()
    with sqlite3.connect(data / "data/gitea.db") as database:
        database.executescript(
            """CREATE TABLE "user" (id INTEGER, lower_name TEXT);
            INSERT INTO "user" VALUES (1, 'owner');
            CREATE TABLE repository (id INTEGER, owner_id INTEGER, lower_name TEXT, status INTEGER);
            INSERT INTO repository VALUES (1, 1, 'one', 0), (2, 1, 'empty', 0), (3, 1, 'being-migrated', 1);"""
        )
    return add_files(data, data / "data/gitea.db")


def add_files(data: Path, database: Path) -> dict[str, Path]:
    uuid = "a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11"
    lfs, package = hashlib.sha256(b"lfs").hexdigest(), hashlib.sha256(b"package").hexdigest()
    files = {
        "attachment": data / "data/attachments/a/0" / uuid,
        "lfs": data / "git/lfs" / lfs[:2] / lfs[2:4] / lfs[4:],
        "packages": data / "data/packages" / package[:2] / package[2:4] / package,
    }
    for path in files.values():
        path.parent.mkdir(parents=True)
        path.write_bytes(b"12345")
    connection = sqlite3.connect(database)
    connection.executescript(
        f"""CREATE TABLE attachment (id INTEGER, uuid TEXT, size INTEGER, external_url TEXT);
        INSERT INTO attachment VALUES (1, '{uuid}', 5, NULL), (2, 'elsewhere', 0, 'https://example.invalid/file');
        CREATE TABLE lfs_meta_object (id INTEGER, oid TEXT, size INTEGER, repository_id INTEGER);
        INSERT INTO lfs_meta_object VALUES (1, '{lfs}', 5, 1), (2, '{lfs}', 5, 2);
        CREATE TABLE package_blob (id INTEGER, size INTEGER, hash_sha256 TEXT);
        INSERT INTO package_blob VALUES (1, 5, '{package}');"""
    )
    connection.commit()
    connection.close()
    return files


def contents(data: Path, live: Path = Path("/nowhere")) -> subprocess.CompletedProcess:
    done = subprocess.run(
        [sys.executable, "-I", str(PROGRAM), str(data / "data/gitea.db"), str(data), MOUNT, str(live)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert SECRET not in done.stdout + done.stderr
    return done


def test_everything_the_database_names_is_counted(tmp_path: Path) -> None:
    fill(tmp_path)
    done = contents(tmp_path)
    assert done.returncode == 0, done.stderr
    folder = f"{MOUNT}/git/repositories/owner"
    assert json.loads(done.stdout) == {
        "repositories": [f"{folder}/empty.git", f"{folder}/one.git", f"{folder}/one.wiki.git"],
        "files": 3,
    }


@pytest.mark.parametrize("store", ["attachment", "lfs", "packages"])
@pytest.mark.parametrize("damage", ["missing", "cut off"])
def test_a_missing_or_shortened_file_is_noticed(tmp_path: Path, store: str, damage: str) -> None:
    path = fill(tmp_path / "copy")[store]
    shutil.copytree(tmp_path / "copy", tmp_path / "live")
    path.unlink() if damage == "missing" else path.write_bytes(b"123")
    done = contents(tmp_path / "copy", tmp_path / "live")
    assert done.returncode == 1 and f"1 of 1 {store} files are not whole in the copy: " in done.stderr
    assert path.name in done.stderr and "live data has them, so the backup is at fault" in done.stderr
    # The live data has the same fault: then no backup can hold the file, and the message must not blame it.
    shutil.rmtree(tmp_path / "live")
    shutil.copytree(tmp_path / "copy", tmp_path / "live")
    done = contents(tmp_path / "copy", tmp_path / "live")
    assert done.returncode == 1 and "lacks them too, so they were lost before the backup" in done.stderr


def test_a_missing_repository_is_noticed(tmp_path: Path) -> None:
    fill(tmp_path / "copy")
    shutil.copytree(tmp_path / "copy", tmp_path / "live")
    for name in ("one", "empty"):
        shutil.rmtree(tmp_path / f"copy/git/repositories/owner/{name}.git")
    shutil.rmtree(tmp_path / "live/git/repositories/owner/one.git")
    said = contents(tmp_path / "copy", tmp_path / "live").stderr
    assert "2 of 2 repositories are not whole in the copy: git/repositories/owner/empty.git/HEAD, " in said
    assert "live data lacks 1 of them too" in said


def test_an_empty_database_beside_repositories_is_noticed(tmp_path: Path) -> None:
    fill(tmp_path)
    with sqlite3.connect(tmp_path / "data/gitea.db") as database:
        database.execute("DELETE FROM repository")
    assert "names no repository, but the copy holds 3" in contents(tmp_path).stderr


@pytest.mark.parametrize(
    ("settings", "said"),
    [
        ("[storage]\nSTORAGE_TYPE = minio\n", "attachment files are in another storage than the volume"),
        # The older names of the sections, which Forgejo still reads (its guide "Storage settings").
        ("[storage.attachments]\nSTORAGE_TYPE = minio\n", "attachment files are in another storage than the volume"),
        ("[storage.attachments]\nPATH = /srv/files\n", "the folder of the attachment files is not below"),
        ("[attachment]\nPATH = /srv/files\n", "the folder of the attachment files is not below"),
        ("[packages]\nPATH = /srv/packages\n", "the folder of the packages files is not below"),
        ("[lfs]\nPATH = /var/lib/gitea/other\n", "1 of 1 lfs files are not whole in the copy: other/"),
        ("[storage]\nPATH = /var/lib/gitea/new\n", "attachment files are not whole in the copy: new/attachments/"),
    ],
)
def test_the_settings_say_where_the_files_are(tmp_path: Path, settings: str, said: str) -> None:
    fill(tmp_path)
    with (tmp_path / "custom/conf/app.ini").open("a") as ini:
        ini.write(settings)
    done = contents(tmp_path)
    assert done.returncode == 1 and said in done.stderr, done.stderr


def test_the_program_runs_with_the_python_of_an_older_host() -> None:
    ast.parse(PROGRAM.read_text("utf-8"), feature_version=(3, 9))


# --- The role with a stand-in of the helper ------------------------------------------------------------------------


def test_the_helper_gets_forgejos_values(tmp_path: Path) -> None:
    host = StubHost(tmp_path)
    code, said = host.play(include("forgejo", "backup"))
    assert code == 0, said
    given = host.given()
    assert given["state"] == "absent" and given["dir"] == "/var/backups/cookscodeinc-forgejo"
    code, said = host.play(
        include("forgejo", "backup"),
        **PRESENT,
        forgejo_backup_dir="/mnt/disk/forgejo",
        forgejo_backup_mount_point="/mnt/disk",
        forgejo_backup_time="03:15",
        forgejo_backup_keep_days=30,
        forgejo_backup_min_free_gib=5,
        forgejo_backup_longest_stop_minutes=10,
        forgejo_backup_accepted_links=["/srv/link"],
        forgejo_file_mirror_credential="/etc/moved/password",
    )
    assert code == 0, said
    given = host.given()
    assert (given["state"], given["app"], given["unit"]) == ("present", "Forgejo", "cookscodeinc-forgejo-backup")
    assert (given["dir"], given["mount_point"], given["time"]) == ("/mnt/disk/forgejo", "/mnt/disk", "03:15")
    assert [int(given[name]) for name in ("keep_days", "min_free_gib", "longest_stop_minutes")] == [30, 5, 10]
    assert given["accepted_links"] == ["/srv/link"]
    assert (given["project"], given["service"]) == ("/opt/forgejo", "web")
    assert given["container_engine"] == "docker"
    assert given["answers_url"] == "http://127.0.0.1:3300/api/healthz"
    assert given["sources"] == [
        {"name": "data", "volume": "cookscodeinc-forgejo_data"},
        {"name": "deployment", "path": "/opt/forgejo"},
    ]
    # The credential file itself, not the folder it is in: that may be shared with others.
    assert "/etc/moved/password" in given["host_paths"] and "/etc/moved" not in given["host_paths"]
    assert "/etc/cookscodeinc-forgejo-*" in given["host_paths"]
    assert given["database"]["paths"] == ["data/gitea.db", "gitea.db"]


def accept(host: StubHost, **variables: Any) -> tuple[int, str]:
    return host.play(
        include("forgejo", "backup_accept"),
        **PRESENT,
        stub_database="data/data/gitea.db",
        stub_live={"data": str(host.live), "deployment": "/opt/forgejo"},
        **variables,
    )


def test_the_running_image_opens_the_stand_in(tmp_path: Path) -> None:
    host = StubHost(tmp_path)
    fill(host.stand_in / "data")
    code, said = accept(host)
    assert code == 0, said
    assert "example.invalid/app:1.2.3 opens the restored database, git accepts its 3 repositories and wikis" in said
    assert "and its 3 attachments, LFS files and package files are there" in said
    assert "proved Forgejo (cookscodeinc-forgejo-backup) in /var/backups/cookscodeinc-forgejo" in said
    (migrate, _), (check, repositories) = host.docker()
    assert migrate == [
        "run",
        "--user=1000:1000",
        f"--volume={host.stand_in}/data:{MOUNT}",
        "--entrypoint=forgejo",
        "sha256:abab",
        "migrate",
        f"--work-path={MOUNT}",
        f"--config={MOUNT}/custom/conf/app.ini",
    ]
    assert check[:7] == [
        "run",
        "--user=1000:1000",
        f"--volume={host.stand_in}/data:{MOUNT}:ro",
        "--interactive",
        "--entrypoint=/bin/sh",
        "sha256:abab",
        "-c",
    ]
    assert f"{MOUNT}/git/repositories/owner/one.wiki.git" in repositories.splitlines()
    assert not host.stand_in.exists()


@pytest.mark.parametrize("problem", ["database", "file"])
def test_a_refused_restore_fails_the_run_and_the_stand_in_goes(tmp_path: Path, problem: str) -> None:
    host = StubHost(tmp_path)
    files = fill(host.stand_in / "data")
    if problem == "file":
        shutil.copytree(host.stand_in / "data", host.live)
        files["packages"].unlink()
    code, said = accept(host, docker_code=int(problem == "database"), verbose=True)
    assert code != 0 and not host.stand_in.exists()
    assert problem == "database" or (
        "1 of 1 packages files are not whole in the copy" in said and "live data has them" in said
    )
    # The reason, and not the program that found it, also with -v.
    assert "import sqlite3" not in said


# --- The role with the real helper ---------------------------------------------------------------------------------


@pytest.fixture
def host(tmp_path: Path) -> Iterator[Any]:
    made = real_host(tmp_path)
    add_files(made.volume, made.database)
    with (made.volume / "custom/conf/app.ini").open("a") as ini:
        ini.write(f"[lfs]\nPATH = {MOUNT}/git/lfs\n")
    made.variables.update(
        forgejo_backup_dir=str(made.backups),
        forgejo_backup_min_free_gib=0,
        forgejo_base_dir=str(made.deployment),
        forgejo_external_url=made.url,
        forgejo_package_reader_credential_dir=str(made.helper),
        **PRESENT,
    )
    try:
        yield made
    finally:
        made.close()


@real_helper
def test_forgejo_is_backed_up_and_the_restore_is_proven(host: Any) -> None:
    code, said = host.play(include("forgejo", "backup", "backup_accept"))
    assert code == 0, said
    said = " ".join(said.split())
    assert "git accepts its 2 repositories and wikis, and its 3 attachments" in said
    assert "was made just now and restored into a stand-in" in said and "Forgejo's own proof passed" in said
    assert sorted(path.name for path in host.units.iterdir()) == [
        "cookscodeinc-forgejo-backup-start-again.service",
        "cookscodeinc-forgejo-backup.service",
        "cookscodeinc-forgejo-backup.timer",
    ]
    (name,) = host.names()  # the stand-in is gone
    assert same(host.backups / name / "data", host.volume) and host.runs
    assert "opened_by_the_image" not in host.database.read_bytes().decode("latin-1")
    # A second run changes nothing on the host and proves a new backup.
    code, said = host.play(include("forgejo", "backup", "backup_accept"))
    assert code == 0 and "changed=0" in said and len(host.names()) == 2, said
    # Removal keeps them.
    code, said = host.play(include("forgejo", "backup"), forgejo_backup_state="absent")
    assert code == 0 and host.files() == [] and len(host.names()) == 2, said


@real_helper
def test_git_refuses_a_repository_with_a_lost_object(host: Any) -> None:
    for path in (host.repositories / "one.git/objects").glob("[0-9a-f][0-9a-f]/*"):
        path.unlink()
    code, said = host.play(include("forgejo", "backup", "backup_accept"))
    assert code != 0 and "git refuses" in said
    assert len(host.names()) == 1 and not host.names()[0].startswith("."), "the stand-in must go"


def guide(host: Any, heading: str, name: str, *changes: tuple[str, str]) -> str:
    """The guide's commands below one heading, word for word, with this machine's folders in the place of a host's."""
    script = guide_commands(ROLE / "docs/backup.md", heading)
    for old, new in (("20260131T043000Z", name), *changes):
        script = replace_once(script, old, new)
    places = {"/var/backups/cookscodeinc-forgejo": host.backups, "PROJECT=/opt/forgejo": f"PROJECT={host.deployment}"}
    for old, new in places.items():
        script = script.replace(old, str(new))
    return script


@real_helper
@pytest.mark.parametrize("upgraded", [False, True], ids=["the same version", "after an upgrade"])
def test_the_guides_restore_commands_bring_everything_back(host: Any, upgraded: bool) -> None:
    """Also the older version: after an upgrade the container that exists is the newer one, and starting that one on the
    restored database would only upgrade it again."""
    compose_file(host, "web", OLD)
    host.sql("INSERT INTO note VALUES ('worth keeping')")
    assert host.play(include("forgejo", "backup"))[0] == 0
    assert shell(host, "systemctl start cookscodeinc-forgejo-backup.service").returncode == 0
    (name,) = host.names()
    # Settings of the role's parts, as a backup of a real host has them.
    for place in ("etc", "var/lib"):
        folder = host.backups / name / "host" / place / "cookscodeinc-forgejo-example"
        folder.mkdir(parents=True)
        (folder / "password").write_text(place)
        (host.top / "root" / place).mkdir(parents=True)
    # Then an upgrade goes wrong, or somebody loses the data.
    if upgraded:
        compose_file(host, "web", NEW)
        host.sql("CREATE TABLE of_the_newer_version (id INTEGER)")
    shutil.rmtree(host.repositories)
    host.sql("DROP TABLE note")
    host.systemctl()

    spoiled = {path: path.read_bytes() for path in (host.database, host.deployment / "compose.yml")}
    script = guide(
        host,
        "## How to restore",
        name,
        ("http://127.0.0.1:3300/", host.url),
        ('"/$place/"', f'"{host.top}/root/$place/"'),
        # The last step, when everything has been looked at, removes what was set aside: not yet.
        ('rm --recursive "$DATA.before-restore" compose.yml.before-restore\n', ""),
    )
    done = shell(host, script)
    assert done.returncode == 0, done.stderr
    assert OLD in done.stdout  # step 2 shows which version made the backup
    assert host.systemctl() == [
        "stop cookscodeinc-forgejo-backup.timer cookscodeinc-forgejo-backup.service",
        "start cookscodeinc-forgejo-backup.timer",
    ]
    assert same(host.volume, host.backups / name / "data")
    assert same(host.deployment / "compose.yml", host.backups / name / "deployment/compose.yml")
    assert host.runs and (host.top / "image").read_text() == OLD
    for place in ("etc", "var/lib"):
        assert (host.top / "root" / place / "cookscodeinc-forgejo-example/password").read_text() == place
    assert f"{host.url}api/healthz" in (host.top / "curl.log").read_text()

    # The same lines a second time (a copy that stopped half-way, a tired hand) must not nest or lose anything.
    kept = Path(f"{host.volume}.before-restore")
    before = sorted(str(path.relative_to(kept)) for path in kept.rglob("*"))
    assert "Directory not empty" in shell(host, script).stderr
    assert sorted(str(path.relative_to(kept)) for path in kept.rglob("*")) == before
    assert same(host.volume, host.backups / name / "data")

    # And back to what was there before.
    head = script[: script.index("grep ")]
    done = shell(host, f"set -e\n{head}\n" + guide_commands(ROLE / "docs/backup.md", "### Going back"))
    assert done.returncode == 0, done.stderr
    assert {path: path.read_bytes() for path in spoiled} == spoiled and host.runs
    assert (host.top / "image").read_text() == (NEW if upgraded else OLD)


@real_helper
def test_the_guide_never_copies_over_data_that_was_not_set_aside(host: Any) -> None:
    """And with too little room for both, the present data goes to another disk first."""
    assert host.play(include("forgejo", "backup"))[0] == 0
    assert shell(host, "systemctl start cookscodeinc-forgejo-backup.service").returncode == 0
    (name,) = host.names()
    (host.volume / "made-since-the-backup").write_text("precious")
    script = guide(
        host,
        "## How to restore",
        name,
        ("http://127.0.0.1:3300/", host.url),
        ('rm --recursive "$DATA.before-restore" compose.yml.before-restore\n', ""),
    )
    first = 'mv --no-target-directory "$DATA" "$DATA.before-restore" &&'
    done = shell(host, replace_once(script, first, "false &&"))
    assert (host.volume / "made-since-the-backup").read_text() == "precious" and host.runs, done.stderr
    other = guide_commands(ROLE / "docs/backup.md", "### Not enough room for both")
    other = replace_once(other, "/other-disk/forgejo-before-restore", str(host.top / "other-disk")).strip()
    done = shell(host, replace_once(script, first, f"{other} &&"))
    assert done.returncode == 0, done.stderr
    assert (host.top / "other-disk/made-since-the-backup").read_text() == "precious"
    assert same(host.volume, host.backups / name / "data") and host.runs


@real_helper
def test_the_guide_finds_the_backup_of_the_older_version_and_takes_out_one_repository(host: Any) -> None:
    assert host.play(include("forgejo", "backup"))[0] == 0
    assert shell(host, "systemctl start cookscodeinc-forgejo-backup.service").returncode == 0
    (name,) = host.names()
    done = shell(
        host,
        guide_commands(ROLE / "docs/backup.md", "## After an upgrade that went wrong").replace(
            "/var/backups/cookscodeinc-forgejo", str(host.backups)
        ),
    )
    assert done.returncode == 0 and f'{host.backups}/{name}/backup.json: "image": "{OLD}"' in done.stdout
    script = guide(
        host,
        "## One repository only",
        name,
        ("OWNER/NAME.git", "owner/one.git"),
        ("chown --recursive root:root", "true"),
    ).replace("/root/NAME", f"{host.top}/NAME")
    done = shell(host, script)
    assert done.returncode == 0, done.stderr
    assert (host.top / "NAME/README").read_text() == "hello\n"


@real_helper
def test_the_stand_in_of_the_helper_gets_only_names_the_real_one_has(tmp_path: Path) -> None:
    stub = StubHost(tmp_path)
    assert stub.play(include("forgejo", "backup"), **PRESENT)[0] == 0
    specs = yaml.safe_load((UTILS / "roles/container_app_backup/meta/argument_specs.yml").read_text("utf-8"))
    options = specs["argument_specs"]["main"]["options"]
    assert {f"container_app_backup_{name}" for name in stub.given()} <= set(options)
    entries = {path.stem for path in (STAND_IN / "roles/container_app_backup/tasks").glob("*.yml")}
    assert entries == set(specs["argument_specs"])


def test_the_settings_are_documented() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text("utf-8"))
    names = [name for name in defaults if name.startswith("forgejo_backup_")]
    assert len(names) == 8 and defaults["forgejo_backup_state"] == "absent"
    guide = (ROLE / "docs/backup.md").read_text("utf-8")
    options = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text("utf-8"))["argument_specs"]
    for name in names:
        assert f"| `{name}` |" in guide, name
        assert options["backup"]["options"][name]["default"] == defaults[name], name
    assert "backup_accept" in options
