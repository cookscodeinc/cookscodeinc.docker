# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Headscale role names the settings that differ from its own and lets one setting say who owns config.yaml."""

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from jinja2 import Environment

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles" / "headscale"


def load(relative: str) -> Any:
    return yaml.safe_load((ROLE / relative).read_text("utf-8"))


def truth(name: str, **settings: Any) -> bool:
    variables = load("vars/main.yml")
    env = Environment()
    env.filters["bool"] = lambda value: str(value).strip().lower() in (
        "true",
        "yes",
        "1",
    )
    values = {**load("defaults/main.yml"), **settings}
    for key in ("__headscale_headplane_edits", "__headscale_config_kept"):
        values[key] = env.from_string(variables[key]).render(values).strip() == "True"
    return values[name]


HEADPLANE = {
    "headscale_manage_headplane": True,
    "headscale_headplane_docker_enabled": True,
}


@pytest.mark.parametrize(
    ("settings", "kept"),
    [
        ({}, False),
        ({"headscale_manage_headplane": True}, False),
        (HEADPLANE, True),
        ({**HEADPLANE, "headscale_config_owner": "role"}, False),
        ({"headscale_config_owner": "headplane"}, True),
    ],
)
def test_who_owns_the_file(settings: dict[str, Any], kept: bool) -> None:
    assert truth("__headscale_config_kept", **settings) is kept


def test_the_default_is_neutral_and_documented() -> None:
    assert load("defaults/main.yml")["headscale_config_owner"] == ""
    option = load("meta/argument_specs.yml")["argument_specs"]["main"]["options"][
        "headscale_config_owner"
    ]
    assert option["default"] == ""
    assert option["choices"] == ["", "role", "headplane"]
    assert "`headscale_config_owner`" in (ROLE / "README.md").read_text("utf-8")


def compare(tmp_path: Path, on_machine: str | None, **settings: Any) -> str:
    """Run the role's comparison tasks on this machine, without root, against a file of this test."""
    collections = tmp_path / "collections/ansible_collections/cookscodeinc"
    collections.mkdir(parents=True)
    (collections / "docker").symlink_to(ROOT)
    config = tmp_path / "config.yaml"
    if on_machine is not None:
        config.write_text(on_machine, encoding="utf-8")
    role = tmp_path / "roles/probe"
    (role / "tasks").mkdir(parents=True)
    (role / "templates").symlink_to(ROLE / "templates")
    shutil.copy(
        ROLE / "tasks/configure/config_differences.yml", role / "tasks/main.yml"
    )
    book = [
        {
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "vars_files": [
                str(ROLE / "defaults/main.yml"),
                str(ROLE / "vars/main.yml"),
            ],
            "roles": ["probe"],
        }
    ]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(book), encoding="utf-8")
    extra = {
        "ansible_become": False,
        "headscale_file": {"config": str(config)},
        **settings,
    }
    command = shutil.which("ansible-playbook")
    assert command
    result = subprocess.run(
        [
            command,
            "-i",
            "localhost,",
            "-vv",
            "-e",
            json.dumps(extra),
            str(tmp_path / "play.yml"),
        ],
        capture_output=True,
        text=True,
        check=False,
        env={
            **os.environ,
            "ANSIBLE_COLLECTIONS_PATH": f"{tmp_path / 'collections'}:{Path.home() / '.ansible/collections'}",
            "ANSIBLE_LOCAL_TEMP": str(tmp_path / "local"),
            "ANSIBLE_REMOTE_TEMP": str(tmp_path / "remote"),
        },
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def rendering() -> str:
    env = Environment(trim_blocks=True)
    env.filters["bool"] = bool
    env.filters["to_json"] = json.dumps
    values = {**load("defaults/main.yml"), "inventory_hostname": "host.example.invalid"}
    return env.from_string(
        (ROLE / "templates/headscale-config.yml.j2").read_text("utf-8")
    ).render(values)


def test_every_differing_setting_is_named_and_no_value_is_shown(tmp_path: Path) -> None:
    changed = yaml.safe_load(rendering())
    changed["log"]["level"] = "made-up-level"
    changed["oidc"] = {"client_secret": "made-up-secret"}
    del changed["taildrop"]
    out = compare(tmp_path, yaml.safe_dump(changed), headscale_config_owner="headplane")
    assert "log.level: different" in out
    assert "oidc: only in the file" in out
    assert "taildrop: only in the role's settings" in out
    assert "is left as it is" in out
    assert "made-up-level" not in out
    assert "made-up-secret" not in out


def test_the_role_owner_says_it_replaces(tmp_path: Path) -> None:
    changed = yaml.safe_load(rendering())
    changed["log"]["level"] = "debug"
    assert "is written from the role's settings" in compare(
        tmp_path, yaml.safe_dump(changed)
    )


@pytest.mark.parametrize("on_machine", [None, "same"])
def test_nothing_is_named_without_a_difference(
    tmp_path: Path, on_machine: str | None
) -> None:
    out = compare(tmp_path, rendering() if on_machine else None)
    assert ": different" not in out
    assert "only in" not in out


def test_an_unreadable_file_is_named_without_its_text(tmp_path: Path) -> None:
    out = compare(tmp_path, "made-up-secret: [\n", headscale_config_owner="headplane")
    assert "cannot be read as YAML settings" in out
    assert "made-up-secret" not in out


def test_replacing_a_file_headplane_can_edit_restarts_both_containers() -> None:
    task = next(
        t
        for t in load("tasks/state/install.yml")
        if t["name"].startswith("Restart Headscale")
    )
    assert task["community.docker.docker_container"]["restart"] is True
    assert len(task["loop"]) == 2
    assert "headscale_config_written is changed" in task["when"]


@pytest.mark.parametrize(
    ("owner", "listed"), [("", False), ("headplane", False), ("role", True)]
)
def test_the_file_counts_for_new_containers_when_the_role_owns_it(
    owner: str, listed: bool
) -> None:
    env = Environment()
    env.filters["bool"] = bool
    files = {
        key: key
        for key in (
            "config",
            "headplane_config",
            "headplane_cookie_secret",
            "headplane_api_key",
        )
    }
    text = load("vars/main.yml")["headscale_mounted_configuration"]
    out = env.from_string(text).render(
        {**HEADPLANE, "headscale_config_owner": owner, "headscale_file": files}
    )
    assert ("'config'" in out) is listed
