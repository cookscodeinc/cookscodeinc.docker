# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Forgejo Compose rendering: native Actions follows forgejo_actions_enabled."""

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined

ROLE = Path(__file__).resolve().parents[1] / "roles" / "forgejo"
# Exact line on the running service since native Actions was activated (2026-12-05).
PRODUCTION_LINE = '      FORGEJO__actions__ENABLED: "true"'


def ansible_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on", "y"}


def render(**overrides: Any) -> str:
    env = Environment(
        loader=FileSystemLoader(str(ROLE / "templates")), undefined=StrictUndefined
    )
    env.filters["to_json"] = json.dumps
    env.filters["bool"] = ansible_bool
    context = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text("utf-8"))
    context.update(overrides)
    return env.get_template("compose.yml.j2").render(**context)


def test_default_keeps_actions_on_exactly_as_in_production() -> None:
    rendered = render()
    assert PRODUCTION_LINE in rendered.splitlines()
    environment = yaml.safe_load(rendered)["services"]["web"]["environment"]
    assert environment["FORGEJO__actions__ENABLED"] == "true"


@pytest.mark.parametrize(
    ("value", "expected"), [(False, "false"), ("false", "false"), ("yes", "true")]
)
def test_variable_controls_actions(value: Any, expected: str) -> None:
    environment = yaml.safe_load(render(forgejo_actions_enabled=value))["services"][
        "web"
    ]["environment"]
    assert environment["FORGEJO__actions__ENABLED"] == expected


def test_default_is_documented_consistently() -> None:
    specs = yaml.safe_load((ROLE / "meta" / "argument_specs.yml").read_text("utf-8"))
    option = specs["argument_specs"]["main"]["options"]["forgejo_actions_enabled"]
    assert option["type"] == "bool"
    assert option["default"] is True
    defaults = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text("utf-8"))
    assert defaults["forgejo_actions_enabled"] is True
