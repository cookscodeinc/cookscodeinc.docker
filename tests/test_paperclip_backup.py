# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The paperclip role's backup: the values it gives the shared helper, its master key, and the guide's restore commands
run as they are written. backup_helper.py says where the real helper runs."""

import hashlib
import json
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml

from backup_helper import (
    ROOT,
    STAND_IN,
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

ROLE = ROOT / "roles/paperclip"
MASTER = "m" * 44
KEYS = {
    "paperclip_auth_secret": "a" * 64,
    "paperclip_tool_signing_secret": "b" * 64,
    "paperclip_secrets_master_key": MASTER,
}
IMAGE = "example.invalid/app:1.2.3"


def test_off_by_default() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text(encoding="utf-8"))
    assert defaults["paperclip_backup_state"] == "absent" and defaults["paperclip_secrets_master_key"] == ""


def test_the_helper_gets_the_data_folder_without_the_keys(tmp_path: Path) -> None:
    host = StubHost(tmp_path)
    code, said = host.play(include("paperclip", "backup"), paperclip_backup_state="present", **KEYS)
    assert code == 0, said
    given = host.given()
    assert given["service"] == "paperclip" and given["answers_url"] == "http://127.0.0.1:3100/api/health"
    (source,) = given["sources"]
    assert source["path"] == "/opt/paperclip/data"
    assert "instances/default/secrets/master.key" in source["exclude"]
    assert given["database"] == {"source": "data", "paths": ["instances/default/db"], "engine": "postgres"}
    assert not any(path.endswith(".env") for path in given["host_paths"])
    assert MASTER not in json.dumps(given)
    assert given["hold"] == "pause"
    digests = {line["sha256"] for line in given["expected_lines"]}
    assert hashlib.sha256(MASTER.encode()).hexdigest() in digests and len(digests) == 3


def test_a_collection_that_cannot_pause_is_refused(tmp_path: Path) -> None:
    older = tmp_path / "older"
    shutil.copytree(STAND_IN, older)
    (older / "roles/container_app_backup/defaults/main.yml").unlink()
    host = StubHost(tmp_path / "host", older)
    code, said = host.play(include("paperclip", "backup"), paperclip_backup_state="present", **KEYS)
    assert code != 0 and "does not know hold" in said
    assert not (host.top / "given.json").exists()


@pytest.mark.parametrize("missing", sorted(KEYS))
def test_no_backup_without_the_keys_that_are_not_in_it(tmp_path: Path, missing: str) -> None:
    host = StubHost(tmp_path)
    given = {**KEYS, missing: ""}
    code, said = host.play(include("paperclip", "backup"), paperclip_backup_state="present", **given)
    assert code != 0 and "a restore needs them" in said
    assert not (tmp_path / "given.json").exists()


def key_tasks() -> list[dict[str, Any]]:
    """The master key's tasks as this user (the role runs them as root for the container's account)."""
    tasks = yaml.safe_load((ROLE / "tasks/configure/02_master_key.yml").read_text(encoding="utf-8"))
    for task in tasks:
        task.pop("become", None)
        for module in task.values():
            if isinstance(module, dict):
                module.pop("owner", None), module.pop("group", None)
    return tasks


def master_key(host: StubHost, data: Path, key: str) -> tuple[int, str]:
    return host.play(key_tasks(), paperclip_directory={"data": str(data)}, paperclip_secrets_master_key=key)


def test_the_master_key_is_written_once_and_another_one_is_refused_unshown(tmp_path: Path) -> None:
    host = StubHost(tmp_path / "host")
    data = tmp_path / "data"
    data.mkdir()
    path = data / "instances/default/secrets/master.key"
    code, said = master_key(host, data, MASTER)
    assert code == 0 and path.read_text() == MASTER and MASTER not in said, said
    assert "changed=0" in master_key(host, data, MASTER)[1]
    code, said = master_key(host, data, "n" * 44)
    assert code != 0 and "not the key this installation uses" in said
    assert path.read_text() == MASTER and "n" * 44 not in said and MASTER not in said


def test_a_link_on_the_way_to_the_master_key_is_not_followed(tmp_path: Path) -> None:
    host = StubHost(tmp_path / "host")
    data, elsewhere = tmp_path / "data", tmp_path / "elsewhere"
    data.mkdir(), elsewhere.mkdir()
    (data / "instances").symlink_to(elsewhere)
    code, said = master_key(host, data, MASTER)
    assert code != 0 and "There is a link" in said and not list(elsewhere.iterdir())


# --- The role with the real helper ---------------------------------------------------------------------------------


@pytest.fixture
def host(tmp_path: Path) -> Iterator[Any]:
    made = real_host(tmp_path)
    data = made.deployment / "data"
    for name, text in {
        "instances/default/db/PG_VERSION": "17\n",
        "instances/default/db/global/pg_control": "control",
        "instances/default/db/base/1": "rows worth keeping",
        "instances/default/db/postmaster.pid": "42",
        "instances/default/secrets/master.key": MASTER,
        "instances/default/data/storage/upload": "a file",
    }.items():
        (data / name).parent.mkdir(parents=True, exist_ok=True)
        (data / name).write_text(text)
    compose_file(made, "paperclip", IMAGE)
    (made.deployment / "nginx.conf").write_text("events {}\n")
    (made.deployment / ".env").write_text(
        f"BETTER_AUTH_SECRET={KEYS['paperclip_auth_secret']}\n"
        f"PAPERCLIP_TOOL_ACTION_SIGNING_SECRET={KEYS['paperclip_tool_signing_secret']}\n"
    )
    made.variables.update(
        paperclip_backup_state="present",
        paperclip_backup_dir=str(made.backups),
        paperclip_backup_min_free_gib=0,
        paperclip_base_dir=str(made.deployment),
        paperclip_external_port=urlsplit(made.url).port,
        **KEYS,
    )
    try:
        yield made
    finally:
        made.close()


def files(top: Path) -> list[str]:
    return sorted(str(path.relative_to(top)) for path in top.rglob("*") if path.is_file())


@real_helper
def test_paperclip_is_backed_up_and_the_restore_is_proven(host: Any) -> None:
    code, said = host.play(include("paperclip", "backup", "backup_accept"))
    assert code == 0, said
    assert "was made just now and restored into a stand-in" in " ".join(said.split())
    (name,) = host.names()  # the stand-in is gone
    assert files(host.backups / name / "data") == [
        "instances/default/data/storage/upload",
        "instances/default/db/PG_VERSION",
        "instances/default/db/base/1",
        "instances/default/db/global/pg_control",
    ]
    assert not any(path.name in (".env", "master.key") for path in (host.backups / name).rglob("*"))
    assert all(key not in said for key in KEYS.values())


@real_helper
@pytest.mark.parametrize("new_machine", [False, True], ids=["the same machine", "a new machine"])
def test_the_guides_restore_commands_bring_the_data_back(host: Any, new_machine: bool) -> None:
    assert host.play(include("paperclip", "backup"))[0] == 0
    assert shell(host, "systemctl start cookscodeinc-paperclip-backup.service").returncode == 0
    (name,) = host.names()
    data = host.deployment / "data"
    if new_machine:
        shutil.rmtree(host.deployment)
    else:
        (data / "instances/default/db/base/1").write_text("spoiled")
    text = guide_commands(ROLE / "docs/backup.md", "## How to restore")
    blocks = text.split("\n   systemctl stop")
    choose, rest = blocks[0], "   systemctl stop" + blocks[1]
    stop, copy = rest.split("   [ ! -e", 1)
    script = "\n".join([choose, "" if new_machine else stop, "   [ ! -e" + copy])
    script = replace_once(script, "20260131T051000Z", name)
    script = script.replace("/var/backups/cookscodeinc-paperclip", str(host.backups))
    script = replace_once(script, "PROJECT=/opt/paperclip", f"PROJECT={host.deployment}")
    host.systemctl()
    if not new_machine:
        # Step 2 left out, as after one that failed: step 3 touches nothing.
        shell(host, "\n".join([line for line in script.split("\n") if "systemctl" not in line and line not in stop]))
        assert (data / "instances/default/db/base/1").read_text() == "spoiled"
    done = shell(host, "set -e\n" + script)
    assert done.returncode == 0, done.stderr
    assert IMAGE in done.stdout
    assert same(data, host.backups / name / "data")
    assert (data / "instances/default/db/base/1").read_text() == "rows worth keeping"
    if not new_machine:
        assert (host.deployment / "data.before-restore/instances/default/db/base/1").read_text() == "spoiled"
    # Step 4: the role puts the key back beside the restored data.
    keys = StubHost(host.top / "play-for-keys")
    code, said = master_key(keys, data, MASTER)
    assert code == 0 and (data / "instances/default/secrets/master.key").read_text() == MASTER, said


@pytest.mark.parametrize(
    ("secrets", "given", "accepted"),
    [(False, True, True), (False, False, False), (True, False, True)],
    ids=["restored data and both secrets", "restored data alone", "an installation as it is"],
)
def test_data_without_env_needs_both_secrets(
    tmp_path: Path, secrets: bool, given: bool, accepted: bool
) -> None:
    seed = yaml.safe_load((ROLE / "tasks/configure/01_seed.yml").read_text(encoding="utf-8"))
    check = next(t for t in seed if t["name"] == "Require expected persistent state and secret object types")
    host = StubHost(tmp_path)
    stat = {"exists": True, "isdir": True, "islnk": False, "uid": 1000}
    env = {"exists": secrets, "isreg": True, "islnk": False, "uid": 0, "nlink": 1}
    code, said = host.play(
        [check],
        paperclip_paths={"results": [{"stat": stat}, {"stat": env}]},
        paperclip_auth_secret="a" * 64 if given else "",
        paperclip_tool_signing_secret="b" * 64 if given else "",
    )
    assert (code == 0) is accepted, said


@real_helper
@pytest.mark.parametrize("wrong", sorted(KEYS))
def test_a_key_that_is_not_the_one_in_use_keeps_the_backup_off(host: Any, wrong: str) -> None:
    code, said = host.play(include("paperclip", "backup"), **{wrong: "c" * 64})
    assert code != 0 and "does not hold the value" in said
    assert host.files() == [] and "c" * 64 not in said and all(key not in said for key in KEYS.values())


@real_helper
def test_the_night_pauses_and_stops_no_container(host: Any) -> None:
    assert host.play(include("paperclip", "backup"))[0] == 0
    done = shell(host, "systemctl start cookscodeinc-paperclip-backup.service")
    assert done.returncode == 0, done.stderr
    calls = (host.top / "calls.log").read_text()
    assert "compose pause paperclip" in calls and "compose unpause paperclip" in calls
    assert "compose stop" not in calls


@pytest.mark.parametrize("state", ["absent", "teardown"])
def test_removing_paperclip_takes_the_timer_away(state: str) -> None:
    uninstall = yaml.safe_load((ROLE / "tasks/state/uninstall.yml").read_text(encoding="utf-8"))
    assert uninstall[0]["ansible.builtin.include_tasks"].endswith("tasks/backup.yml")
    assert uninstall[0]["vars"] == {"paperclip_backup_state": "absent"}
    if state == "teardown":
        teardown = (ROLE / "tasks/state/teardown.yml").read_text(encoding="utf-8")
        assert "uninstall.yml" in teardown


@real_helper
def test_removal_keeps_the_backups(host: Any) -> None:
    assert host.play(include("paperclip", "backup", "backup_accept"))[0] == 0
    code, said = host.play(include("paperclip", "backup"), paperclip_backup_state="absent")
    assert code == 0 and host.files() == [] and len(host.names()) == 1, said
