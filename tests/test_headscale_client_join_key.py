# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Headscale client_join_key: a single-use, short-lived key per joining machine, never logged."""

from pathlib import Path
from typing import Any

import yaml

ROLE = Path(__file__).resolve().parents[1] / "roles" / "headscale"


def tasks() -> list[dict[str, Any]]:
    return yaml.safe_load((ROLE / "tasks" / "client_join_key.yml").read_text("utf-8"))


def by_name(prefix: str) -> dict[str, Any]:
    return next(t for t in tasks() if t["name"].startswith(prefix))


def test_key_is_single_use_and_short_lived() -> None:
    argv = by_name("Join key: create it")["ansible.builtin.command"]["argv"]
    assert "'--reusable=false'" in argv
    assert "'--ephemeral=false'" in argv
    assert "headscale_client_join_expiration" in argv
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text("utf-8"))
    assert defaults["headscale_client_join_expiration"] == "10m"
    rules = by_name("Join key: require usable settings")["ansible.builtin.assert"][
        "that"
    ]
    assert any("<= 1440" in str(rule) for rule in rules)


def test_key_is_never_logged() -> None:
    for task in tasks():
        body = yaml.safe_dump(task)
        if "__headscale_join_created" in body or "headscale_client_join_key" in body:
            assert task.get("no_log") is True, task["name"]


def test_user_is_made_only_when_missing() -> None:
    make = by_name("Join key: make the user")
    assert "length == 0" in make["when"]


def test_entry_point_is_documented() -> None:
    specs = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text("utf-8"))
    options = specs["argument_specs"]["client_join_key"]["options"]
    assert options["headscale_client_join_expiration"]["default"] == "10m"
    assert "client_join_key" in (ROLE / "README.md").read_text("utf-8")
