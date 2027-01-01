# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every role has a basic play, the collection README names every role, and every role setting is documented."""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
ROLES_DIRECTORY = REPOSITORY_ROOT / "roles"
PLAYBOOKS_DIRECTORY = REPOSITORY_ROOT / "playbooks"
README = REPOSITORY_ROOT / "README.md"
README_SOURCE = REPOSITORY_ROOT / "docs" / "jekyll" / "README.md"

COLLECTION = "cookscodeinc.docker"
# README.md starts with the comment that says it is generated; the rest is the text of its source.
GENERATED_HEADER_LINES = 5
# The one basic play that is older than the common form: it hands the role its state through a play variable.
PLAY_VARIABLES = {"hello_world": {"state"}}
ROLE_VARIABLES = {"hello_world": {"hello_world_state"}}

ROLES = sorted(path for path in ROLES_DIRECTORY.iterdir() if path.is_dir())
ROW = re.compile(r"^\| \[([^\]]+)\]\(([^)]+)\) \| (.+) \| `([^`]+)` \|$", re.MULTILINE)


def load_yaml(path: Path) -> Any:
    """Load a YAML configuration file."""
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def short_description(role: Path) -> str:
    """The role's own one-line purpose."""
    specifications = load_yaml(role / "meta" / "argument_specs.yml")
    return specifications["argument_specs"]["main"]["short_description"]


def roles_table() -> list[tuple[str, str, str, str]]:
    """The rows of the "Roles" table: role, link, purpose and play."""
    text = README_SOURCE.read_text(encoding="utf-8")
    section = text.split("\n## Roles\n", 1)[1].split("\n## ", 1)[0]
    rows = ROW.findall(section)
    written = [line for line in section.splitlines() if line.startswith("| [")]
    assert len(rows) == len(
        written
    ), "a row of the Roles table is not in the table's form"
    return rows


def documents(role: Path) -> str:
    """The role's README and its guide pages."""
    pages = [role / "README.md", *sorted((role / "docs").rglob("*.md"))]
    return "\n".join(page.read_text(encoding="utf-8") for page in pages)


@pytest.mark.parametrize("role", ROLES, ids=lambda role: role.name)
def test_role_has_a_basic_play(role: Path) -> None:
    """Require one play per role that includes the role and hands it no setting."""
    plays = load_yaml(PLAYBOOKS_DIRECTORY / f"{role.name}.yml")

    assert isinstance(plays, list)
    assert len(plays) == 1
    play = plays[0]
    assert set(play.get("vars", {})) == PLAY_VARIABLES.get(role.name, set())
    assert len(play["tasks"]) == 1
    task = play["tasks"][0]
    assert task["ansible.builtin.include_role"] == {"name": f"{COLLECTION}.{role.name}"}
    assert set(task.get("vars", {})) == ROLE_VARIABLES.get(role.name, set())


def test_readme_lists_every_role_once() -> None:
    """Require the Roles table to name every role, in order, and nothing else."""
    listed = [name for name, _link, _purpose, _play in roles_table()]

    assert listed == [role.name for role in ROLES]


@pytest.mark.parametrize("role", ROLES, ids=lambda role: role.name)
def test_readme_row_matches_the_role(role: Path) -> None:
    """Keep each row's link, purpose and play in step with the role."""
    rows = {name: (link, purpose, play) for name, link, purpose, play in roles_table()}
    link, purpose, play = rows[role.name]

    assert link.endswith(f"/roles/{role.name}/README.md")
    assert purpose == short_description(role)
    assert play == f"{COLLECTION}.{role.name}"


def test_generated_readme_matches_its_source() -> None:
    """Require README.md to be its source after the generated header (run make readme)."""
    lines = README.read_text(encoding="utf-8").splitlines(keepends=True)

    assert "".join(lines[GENERATED_HEADER_LINES:]) == README_SOURCE.read_text(
        encoding="utf-8"
    )


@pytest.mark.parametrize("role", ROLES, ids=lambda role: role.name)
def test_role_defaults_are_documented(role: Path) -> None:
    """Require every default to be named in the role's README or guide pages."""
    defaults = load_yaml(role / "defaults" / "main.yml")
    text = documents(role)

    missing = [
        variable
        for variable in defaults
        if not re.search(
            rf"(?<![A-Za-z0-9_]){re.escape(variable)}(?![A-Za-z0-9_])", text
        )
    ]

    assert not missing, f"{role.name} does not document: {missing}"


@pytest.mark.parametrize("role", ROLES, ids=lambda role: role.name)
def test_role_defaults_are_in_the_argument_specs(role: Path) -> None:
    """Require every default to be an option of one of the role's entry points."""
    defaults = load_yaml(role / "defaults" / "main.yml")
    specifications = load_yaml(role / "meta" / "argument_specs.yml")
    options = {
        option
        for entry_point in specifications["argument_specs"].values()
        for option in (entry_point or {}).get("options") or {}
    }

    missing = [variable for variable in defaults if variable not in options]

    assert not missing, f"{role.name} has no argument spec for: {missing}"


@pytest.mark.parametrize("role", ROLES, ids=lambda role: role.name)
def test_role_readme_has_a_usage_example(role: Path) -> None:
    """Require a code example that names the role in full."""
    text = (role / "README.md").read_text(encoding="utf-8")
    examples = re.findall(r"```.*?```", text, re.DOTALL)

    assert any(f"{COLLECTION}.{role.name}" in example for example in examples)
