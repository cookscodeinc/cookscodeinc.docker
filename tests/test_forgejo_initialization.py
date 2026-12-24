# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Test initial account readiness without credentials or live account mutation."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROLE = Path(__file__).resolve().parents[1] / "roles" / "forgejo"
SPEC = importlib.util.spec_from_file_location(
    "forgejo_initialization", ROLE / "files/initialize.py"
)
assert SPEC is not None and SPEC.loader is not None
initialization = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(initialization)
HEADER = "ID   Username Email IsActive IsAdmin 2FA\n"
EMAIL = "fixture@example.invalid"


def test_fresh_account_state() -> None:
    assert initialization.parse_users(HEADER) == []
    assert (
        initialization.existing_state([], "fixture", EMAIL) == "initialization-required"
    )


def test_matching_active_administrator() -> None:
    users = initialization.parse_users(
        HEADER + f"1  fixture  {EMAIL}  true  true  false\n"
    )
    assert (
        initialization.existing_state(users, "fixture", EMAIL) == "already-initialized"
    )


@pytest.mark.parametrize(
    "row",
    [
        ("fixture", EMAIL, False, True),
        ("fixture", EMAIL, True, False),
        ("fixture", "other@example.invalid", True, True),
        ("other", EMAIL, True, True),
        ("Fixture", EMAIL, True, True),
    ],
)
def test_existing_identity_changes_are_refused(
    row: tuple[str, str, bool, bool],
) -> None:
    with pytest.raises(ValueError):
        initialization.existing_state([row], "fixture", EMAIL)


@pytest.mark.parametrize(
    "output",
    [
        "",
        "Error: service unavailable",
        HEADER + "unexpected row",
        HEADER
        + f"1 fixture {EMAIL} true true false\n2 Fixture {EMAIL} true true false\n",
    ],
)
def test_unknown_user_list_fails_closed(output: str) -> None:
    with pytest.raises(ValueError):
        initialization.parse_users(output)


def test_password_validation() -> None:
    values = {"username": "fixture", "email": EMAIL, "password": "synthetic-password"}
    assert initialization.validate_inputs(values) == (
        "fixture",
        EMAIL,
        "synthetic-password",
    )
    for bad in ("short", "synthetic\npassword", "synthetic\0password"):
        with pytest.raises(ValueError):
            initialization.validate_inputs({**values, "password": bad})


def test_role_credentials_are_namespaced_and_secret_safe() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
    specs = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text())[
        "argument_specs"
    ]
    assert defaults["forgejo_initialize"] is False
    for name in (
        "forgejo_admin_username",
        "forgejo_admin_email",
        "forgejo_admin_password",
    ):
        assert defaults[name] == ""
        assert name in specs["main"]["options"]
        assert name in specs["initialize"]["options"]
    assert specs["initialize"]["options"]["forgejo_admin_password"]["no_log"] is True
    tasks = yaml.safe_load((ROLE / "tasks/initialize.yml").read_text())
    command = next(t for t in tasks if "ansible.builtin.command" in t)
    assert command["no_log"] is True
    assert "forgejo_admin_password" in command["ansible.builtin.command"]["stdin"]
    assert "forgejo_admin_password" not in str(
        command["ansible.builtin.command"]["argv"]
    )
    auth = next(t for t in tasks if "ansible.builtin.uri" in t)
    assert auth["no_log"] is True
    assert auth["ansible.builtin.uri"]["follow_redirects"] == "none"
    assert auth["ansible.builtin.uri"]["unredirected_headers"] == ["Authorization"]
    assert "vault_forgejo" not in (ROLE / "tasks/initialize.yml").read_text()


def test_account_entries_do_not_invoke_docker_installation() -> None:
    metadata = yaml.safe_load((ROLE / "meta/main.yml").read_text())
    assert metadata["dependencies"] == []
    installation = yaml.safe_load((ROLE / "tasks/server.yml").read_text())
    assert any(
        task.get("ansible.builtin.include_role", {}).get("name")
        == "cookscodeinc.pkgs.docker_ce"
        for task in installation
    )
    for entry in ("initialize",):
        tasks = yaml.safe_load((ROLE / f"tasks/{entry}.yml").read_text())
        assert not any("ansible.builtin.include_role" in task for task in tasks)


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("username", "invalid username", "Invalid username"),
        ("email", "synthetic-private-email", "Invalid email"),
        (
            "password",
            "short",
            "Require a single-line password of at least 8 characters",
        ),
    ],
)
def test_initializer_reports_only_safe_failure(
    field: str, value: str, reason: str
) -> None:
    data = {
        "username": "fixture",
        "email": EMAIL,
        "password": "synthetic-private-password",
    }
    data[field] = value
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            str(ROLE / "files/initialize.py"),
            "/never-touch-this-fixture-path",
            "3300",
            "15.0.12",
        ],
        input=json.dumps(data),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert result.stdout.strip() == "Enrollment failed: " + reason
    assert result.stderr == ""
    assert "synthetic-private" not in result.stdout
    tasks = yaml.safe_load((ROLE / "tasks/initialize.yml").read_text())
    assert (
        result.stdout.strip() in tasks[2]["vars"]["forgejo_safe_enrollment_diagnostics"]
    )
    assert tasks[1]["no_log"] is True
    assert tasks[1]["failed_when"] is False
