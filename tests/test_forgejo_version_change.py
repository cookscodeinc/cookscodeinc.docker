# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A Forgejo version change: the database copy, the way back, and the order of the role's steps."""

import json
import os
import re
import runpy
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import yaml

from backup_helper import STAND_IN, UTILS, StubHost, include, real_helper

ROLE = Path(__file__).resolve().parents[1] / "roles" / "forgejo"
COPY = runpy.run_path(str(ROLE / "files/database_copy.py"))
CopyError = COPY["CopyError"]


def make_database(path: Path, value: int, *, wal: bool = False) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    if wal:
        connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("CREATE TABLE version (id INTEGER, version INTEGER)")
    connection.execute("INSERT INTO version VALUES (1, ?)", (value,))
    connection.commit()
    return connection


def value(path: Path) -> int:
    connection = sqlite3.connect(path)
    try:
        return int(connection.execute("SELECT version FROM version").fetchone()[0])
    finally:
        connection.close()


@pytest.fixture
def places(tmp_path: Path) -> tuple[Path, Path]:
    data, copies = tmp_path / "volume", tmp_path / "database-copies"
    make_database(data / "data/gitea.db", 305).close()
    (data / "data/gitea.db").chmod(0o640)
    return data, copies


def test_save_keeps_a_private_checked_copy(places: tuple[Path, Path], capsys: Any) -> None:
    data, copies = places
    assert COPY["main"](["save", str(data), str(copies), "15.0.12"]) == 0
    kept = copies / "15.0.12.db"
    assert json.loads(capsys.readouterr().out) == {
        "path": str(kept),
        "bytes": kept.stat().st_size,
    }
    assert value(kept) == value(data / "data/gitea.db") == 305
    assert kept.stat().st_mode & 0o777 == 0o600 and copies.stat().st_mode & 0o777 == 0o700
    assert [p.name for p in copies.iterdir()] == ["15.0.12.db"]


def test_save_includes_what_is_still_in_the_write_ahead_log(tmp_path: Path) -> None:
    data, copies = tmp_path / "volume", tmp_path / "copies"
    writer = make_database(data / "gitea.db", 310, wal=True)
    assert (data / "gitea.db-wal").stat().st_size > 0
    before = {p.name: p.read_bytes() for p in data.iterdir() if p.suffix != ".db-shm"}
    COPY["save"](data, copies, "17.0.4")
    assert value(copies / "17.0.4.db") == 310
    assert {p.name: p.read_bytes() for p in data.iterdir() if p.suffix != ".db-shm"} == before
    writer.close()


def test_restore_puts_the_old_database_back_with_owner_and_mode(
    places: tuple[Path, Path],
) -> None:
    data, copies = places
    live = data / "data/gitea.db"
    COPY["save"](data, copies, "15.0.12")
    live.unlink()
    make_database(live, 400).close()
    live.chmod(0o640)
    live.with_name("gitea.db-wal").write_bytes(b"left by the newer version")
    COPY["restore"](data, copies, "15.0.12")
    assert value(live) == 305
    assert live.stat().st_mode & 0o777 == 0o640 and live.stat().st_uid == os.getuid()
    assert [p.name for p in live.parent.iterdir()] == ["gitea.db"]
    assert value(copies / "15.0.12.db") == 305


def test_trial_is_laid_out_like_the_volume_and_leaves_it_alone(
    places: tuple[Path, Path],
) -> None:
    data, copies = places
    with pytest.raises(CopyError, match="no copy"):
        COPY["trial"](data, copies, "15.0.12")
    COPY["save"](data, copies, "15.0.12")
    with pytest.raises(CopyError, match=r"app\.ini"):
        COPY["trial"](data, copies, "15.0.12")
    settings = data / "custom/conf/app.ini"
    settings.parent.mkdir(parents=True)
    settings.write_text("[security]\nSECRET_KEY = example\n")
    (copies / ".trial/old").mkdir(parents=True)
    top = COPY["trial"](data, copies, "15.0.12")
    assert sorted(str(p.relative_to(top)) for p in top.rglob("*") if p.is_file()) == [
        "custom/conf/app.ini",
        "data/gitea.db",
    ]
    assert all(p.stat().st_mode & 0o077 == 0 for p in (top, *top.rglob("*")))
    (top / "data/gitea.db").write_bytes(b"whatever the new version did")
    assert value(data / "data/gitea.db") == value(copies / "15.0.12.db") == 305


def test_a_damaged_database_never_replaces_a_good_copy(
    places: tuple[Path, Path],
) -> None:
    data, copies = places
    COPY["save"](data, copies, "15.0.12")
    (data / "data/gitea.db").write_bytes(b"SQLite format 3\0" + b"\xff" * 5000)
    with pytest.raises(CopyError):
        COPY["save"](data, copies, "15.0.12")
    assert value(copies / "15.0.12.db") == 305 and len(list(copies.iterdir())) == 1


def test_a_damaged_or_missing_copy_never_replaces_the_live_database(
    places: tuple[Path, Path],
) -> None:
    data, copies = places
    copies.mkdir(mode=0o700)
    with pytest.raises(CopyError, match=r"no copy of the 15\.0\.12 database"):
        COPY["restore"](data, copies, "15.0.12")
    (copies / "15.0.12.db").write_bytes(b"not a database at all" * 100)
    with pytest.raises(CopyError):
        COPY["restore"](data, copies, "15.0.12")
    assert value(data / "data/gitea.db") == 305
    assert [p.name for p in (data / "data").iterdir()] == ["gitea.db"]


def test_none_two_or_linked_databases_are_refused(places: tuple[Path, Path], tmp_path: Path) -> None:
    data, copies = places
    make_database(data / "gitea.db", 1).close()
    with pytest.raises(CopyError, match="found 2"):
        COPY["save"](data, copies, "15.0.12")
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "gitea.db").symlink_to(data / "gitea.db")
    with pytest.raises(CopyError, match="found 0"):
        COPY["save"](empty, copies, "15.0.12")
    assert not copies.exists()


def test_too_little_room_stops_before_anything_is_written(
    places: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    data, copies = places
    monkeypatch.setattr(COPY["shutil"], "disk_usage", lambda _path: type("Usage", (), {"free": 10}))
    with pytest.raises(CopyError, match="10 bytes free"):
        COPY["save"](data, copies, "15.0.12")
    assert list(copies.iterdir()) == []


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["save"],
        ["drop", "/d", "/c", "15.0.12"],
        ["save", "/nowhere", "/c", "../15.0.12"],
        ["save", "/nowhere", "/c", "15.0"],
        ["save", "/nowhere", "/c", "15.0.12"],
    ],
)
def test_bad_arguments_are_refused(arguments: list[str], capsys: Any) -> None:
    assert COPY["main"](arguments) == 1
    assert capsys.readouterr().err.startswith("Forgejo database: ")


def tasks(name: str) -> list[dict[str, Any]]:
    loaded = yaml.safe_load((ROLE / "tasks" / name).read_text("utf-8"))
    return [dict(task) for task in loaded]


def test_the_copy_is_made_before_the_new_compose_file_is_written() -> None:
    names = [task["name"] for task in tasks("server.yml")]
    copy = next(n for n in names if n.startswith("Keep a copy of the database"))
    assert names.index(copy) < names.index("Configure Forgejo")
    assert names.index("Wait for local Forgejo health") < names.index(
        "Require the wanted version to be the one that runs"
    )


def test_the_image_is_fetched_before_forgejo_stops_and_a_failure_starts_it_again() -> None:
    change = next(t for t in tasks("state/version_change.yml") if "block" in t)["block"]
    names = [task["name"] for task in change]
    assert names.index("Version: fetch the wanted image while Forgejo still runs") < names.index(
        "Version: stop Forgejo and keep its database"
    )
    stopped = change[names.index("Version: stop Forgejo and keep its database")]
    steps = [
        t["ansible.builtin.command"]["argv"]
        for t in stopped["block"] + stopped["rescue"][:1]
        if "ansible.builtin.command" in t
    ]
    assert steps[0] == ["docker", "compose", "stop", "web"]
    assert steps[1][4] == "save" and steps[2][4] == "restore"
    assert steps[3] == ["docker", "compose", "start", "web"]
    (trial,) = (t for t in stopped["block"] if "block" in t)
    layout, migrate = trial["block"]
    assert layout["ansible.builtin.command"]["argv"][4] == "trial"
    assert migrate["ansible.builtin.include_role"]["tasks_from"] == "run_without_network"
    assert trial["always"][0]["ansible.builtin.file"]["state"] == "absent"
    assert "ansible.builtin.fail" in stopped["rescue"][1]


def test_the_version_pattern_reads_images_and_the_command_line() -> None:
    pattern = yaml.safe_load((ROLE / "vars/main.yml").read_text("utf-8"))["__forgejo_version_pattern"]
    for text, version in (
        ("codeberg.org/forgejo/forgejo:15.0.12-rootless", "15.0.12"),
        ("Forgejo version 17.0.4+gitea-1.22.0 built with go", "17.0.4"),
    ):
        found = re.search(pattern, text)
        assert found is not None and found[0] == version


def test_the_server_entry_point_leaves_the_optional_parts_alone() -> None:
    """A host whose parts have their own plays can upgrade the server without main removing a part it does not name."""
    text = (ROLE / "tasks/server.yml").read_text("utf-8")
    for part in ("pages", "github_sync", "ci_package_proxy", "initialize.yml"):
        assert part not in text
    first = tasks("state/install.yml")[0]
    assert first["ansible.builtin.include_tasks"].endswith("/tasks/server.yml")


def test_going_back_is_off_by_default_and_documented() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text("utf-8"))
    assert defaults["forgejo_restore_database"] is False
    specs = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text("utf-8"))
    option = specs["argument_specs"]["main"]["options"]["forgejo_restore_database"]
    assert option["default"] is False
    assert "`forgejo_restore_database`" in (ROLE / "README.md").read_text("utf-8")


# The two modules of community.docker that a version change uses: the image is there, and the volume is a folder.
MODULE = """#!/usr/bin/python
import os
from ansible.module_utils.basic import AnsibleModule
module = AnsibleModule(argument_spec={"name": {"type": "str"}, "source": {"type": "str"}})
module.exit_json(changed=False, exists=True, volume={"Mountpoint": os.environ["STUB_FOLDER"] + "/volume"})
"""


def upgrade(top: Path, utils: Path, *, docker_code: int = 0) -> tuple[StubHost, int, str]:
    """The role's own task file for a version change, run by real Ansible: 15.0.12 is deployed and 17.0.4 is wanted."""
    host = StubHost(top, utils)
    modules = top / "collections/ansible_collections/community/docker/plugins/modules"
    modules.mkdir(parents=True)
    for name in ("docker_image", "docker_volume_info"):
        (modules / f"{name}.py").write_text(MODULE)
    make_database(top / "volume/data/gitea.db", 305).close()
    (top / "volume/custom/conf").mkdir(parents=True)
    (top / "volume/custom/conf/app.ini").write_text("[security]\n")
    (top / "deployment").mkdir()
    (top / "deployment/compose.yml").write_text(
        'services: {web: {image: "codeberg.org/forgejo/forgejo:15.0.12-rootless"}}\n'
    )
    code, said = host.play(
        include("forgejo", "state/version_change"),
        docker_code=docker_code,
        forgejo_base_dir=str(top / "deployment"),
        forgejo_image="codeberg.org/forgejo/forgejo:17.0.4-rootless",
    )
    return host, code, said


@pytest.mark.parametrize("utils", [STAND_IN, pytest.param(UTILS, marks=real_helper)], ids=["stand-in", "real helper"])
def test_an_upgrade_is_rehearsed_on_a_copy_of_the_database(tmp_path: Path, utils: Path) -> None:
    host, code, said = upgrade(tmp_path, utils)
    assert code == 0 and "Forgejo 15.0.12 -> 17.0.4" in said, said
    copies = tmp_path / "deployment/database-copies"
    stop, rehearsal = (call for call, _ in host.docker())
    assert stop == ["compose", "stop", "web"]
    # The words that keep the container from the network are the helper's own; the stand-in has none.
    alone = ["--rm", "--network=none", "--cap-drop=ALL", "--security-opt=no-new-privileges:true"]
    assert rehearsal == [
        "run",
        *(alone if utils == UTILS else []),
        "--user=1000:1000",
        f"--volume={copies}/.trial:/var/lib/gitea",
        "--entrypoint=forgejo",
        "codeberg.org/forgejo/forgejo:17.0.4-rootless",
        "migrate",
        "--work-path=/var/lib/gitea",
        "--config=/var/lib/gitea/custom/conf/app.ini",
    ]
    assert [path.name for path in copies.iterdir()] == ["15.0.12.db"] and value(copies / "15.0.12.db") == 305


def test_a_rehearsal_that_fails_starts_the_old_version_again(tmp_path: Path) -> None:
    host, code, said = upgrade(tmp_path, STAND_IN, docker_code=1)
    assert code != 0 and "The version was not changed and Forgejo 15.0.12 was started again" in said
    calls = [call for call, _ in host.docker()]
    assert calls[-1] == ["compose", "start", "web"] and calls[-2][0] == "run"
    assert not (tmp_path / "deployment/database-copies/.trial").exists()
