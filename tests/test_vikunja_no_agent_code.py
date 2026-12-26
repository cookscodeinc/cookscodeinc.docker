# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Vikunja role is the server only (decided): agents' accounts and access live in cookscodeinc.ai."""

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles" / "vikunja"


def load(name: str) -> Any:
    return yaml.safe_load((ROLE / name).read_text(encoding="utf-8"))


def test_no_variable_task_or_entry_point_is_about_agents() -> None:
    assert not (ROLE / "tasks" / "agent_accounts.yml").exists()
    assert not (ROLE / "tasks" / "agent_accounts").exists()
    names = set(load("defaults/main.yml")) | set(load("vars/main.yml"))
    for options in load("meta/argument_specs.yml")["argument_specs"].values():
        names |= set(options.get("options", {}))
    assert not [name for name in names if "agent" in name], sorted(
        n for n in names if "agent" in n
    )
    assert "agent_accounts" not in load("meta/argument_specs.yml")["argument_specs"]
    templates = [p for p in (ROLE / "templates").rglob("*") if p.is_file()]
    assert ROLE / "templates/transport/service.j2" in templates
    for path in sorted((ROLE / "tasks").rglob("*.yml")) + sorted(templates):
        text = path.read_text(encoding="utf-8")
        # Two comments say where an agent's account is made instead, and where older records were kept.
        text = text.replace("an agent's own", "").replace("/agent-tokens", "")
        assert "agent" not in text.lower(), path


def test_a_record_from_the_earlier_directory_is_taken_over_and_removed() -> None:
    files = load("vars/main.yml")["vikunja_file"]
    assert files["service_tokens"].endswith("'/service-tokens' }}")
    assert files["service_tokens_before"].endswith("'/agent-tokens' }}")
    token = load("tasks/service_accounts/token.yml")
    names = [task["name"] for task in token]
    read = names.index("Service token: read the record an earlier setup left")
    saved = names.index("Service token: save the record that was taken over")
    removed = names.index("Service token: remove the record an earlier setup left")
    assert read < saved < removed
    assert token[saved]["no_log"] is True and token[read]["no_log"] is True
    assert token[removed]["when"] == "__vikunja_service_taken_over | bool"


def test_optional_team_members_join_when_they_exist_and_never_fail_the_run() -> None:
    assert load("defaults/main.yml")["vikunja_team_optional_members"] == []
    team = load("tasks/team.yml")
    block = next(task for task in team if "block" in task)["block"]
    add = next(
        task for task in block if task["name"] == "Team: add the missing members"
    )
    assert "vikunja_team_optional_members" in add["loop"]
    missing = next(
        task
        for task in block
        if task["name"] == "Team: require every person to exist in Vikunja"
    )
    assert (
        "reject('in', vikunja_team_optional_members)"
        in missing["vars"]["__vikunja_team_missing"]
    )
