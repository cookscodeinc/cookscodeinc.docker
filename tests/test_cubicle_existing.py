# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""An office that the role has not marked is left alone without approval, and set aside whole with it."""

from pathlib import Path

import yaml

ROLE = Path(__file__).resolve().parents[1] / "roles/cubicle"


def tasks(name: str) -> list[dict]:
    return yaml.safe_load((ROLE / "tasks" / name).read_text(encoding="utf-8"))


def test_replacing_is_off_unless_the_site_approves_it() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text(encoding="utf-8"))
    assert defaults["cubicle_replace_existing_approved"] is False


def test_the_look_changes_nothing_and_refuses_without_approval() -> None:
    steps = tasks("preflight/05_existing.yml")
    assert all(
        step.get("changed_when") is False
        for step in steps
        if "ansible.builtin.command" in step
    )
    refusal = steps[-1]["ansible.builtin.assert"]["that"][0]
    assert (
        refusal
        == "cubicle_replace_existing_approved | bool or not cubicle_existing_found | bool"
    )


def test_stop_then_rename_then_remove_and_nothing_is_deleted() -> None:
    names = [step["name"] for step in tasks("state/set_aside.yml")]
    stop = names.index("Stop the old containers")
    rename = names.index("Keep the old folder under a dated name, for root only")
    remove = names.index(
        "Remove the office project's old containers, which hold no data"
    )
    assert stop < rename < remove
    text = (ROLE / "tasks/state/set_aside.yml").read_text(encoding="utf-8")
    for word in ('state: "absent"', "volume", "--volumes", "rmtree"):
        assert word not in text


def test_only_a_folder_the_role_has_just_made_is_marked() -> None:
    mark = next(
        t
        for t in tasks("configure/01_seed.yml")
        if t["name"].startswith("Mark a folder")
    )
    assert mark["when"] == "not cubicle_base_before.stat.exists"
