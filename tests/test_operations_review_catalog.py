# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline review assertions, not a production policy enforcement engine."""

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent / "fixtures/operations_policy"
CATALOG = json.loads((ROOT / "operations-catalog.json").read_text())
COMPOSE = yaml.safe_load((ROOT / "compose.yml").read_text())
PLAY = yaml.safe_load((ROOT / "synthetic.yml").read_text())[0]

PRODUCTION_MUTATIONS = {
    "paperclip_gateway",
    "paperclip_ui_route",
    "desktop_commander_upgrade",
    "production_ansible",
    "production_restart",
    "production_rollback",
}
PROHIBITED = {
    "personal_files_or_plaintext_secrets",
    "arbitrary_privileged_execution",
}
OPERATOR_ONLY = {
    "security_access_policy",
    "git_commit_push",
    "destructive_data_changes",
}


def verify_disabled_review_catalog(catalog: dict[str, Any]) -> None:
    assert catalog["status"] == "proposal_only"
    assert catalog["enabled"] is False
    assert catalog["default"] == "deny"
    entries = catalog["entries"]
    names = [row["operation"] for row in entries]
    assert len(names) == len(set(names)) == 20
    by_name = {row["operation"]: row for row in entries}
    for row in entries:
        assert row["enabled"] is False
        if row["scope"] == "production":
            assert row["authorization"] != "automatic_candidate"
    for name in PRODUCTION_MUTATIONS:
        assert by_name[name]["authorization"] == "per_request_operator_approval"
    for name in OPERATOR_ONLY:
        assert by_name[name]["authorization"] == "operator_only"
    for name in PROHIBITED:
        assert by_name[name]["authorization"] == "prohibited"


def test_catalog_is_disabled() -> None:
    verify_disabled_review_catalog(CATALOG)


@pytest.mark.parametrize("field,value", [("enabled", True), ("default", "allow")])
def test_reject_accidental_catalog_activation(field: str, value: bool | str) -> None:
    changed = copy.deepcopy(CATALOG)
    changed[field] = value
    with pytest.raises(AssertionError):
        verify_disabled_review_catalog(changed)


@pytest.mark.parametrize(
    "name", sorted(PRODUCTION_MUTATIONS | OPERATOR_ONLY | PROHIBITED)
)
def test_reject_accidental_entry_activation(name: str) -> None:
    changed = copy.deepcopy(CATALOG)
    row = next(row for row in changed["entries"] if row["operation"] == name)
    row["enabled"] = True
    with pytest.raises(AssertionError):
        verify_disabled_review_catalog(changed)


@pytest.mark.parametrize(
    "name", sorted(PRODUCTION_MUTATIONS | OPERATOR_ONLY | PROHIBITED)
)
def test_reject_automatic_reclassification(name: str) -> None:
    changed = copy.deepcopy(CATALOG)
    row = next(row for row in changed["entries"] if row["operation"] == name)
    row["authorization"] = "automatic_candidate"
    with pytest.raises(AssertionError):
        verify_disabled_review_catalog(changed)


def test_compose_fixture_is_offline_and_not_deployable() -> None:
    assert set(COMPOSE) == {"services"}
    assert set(COMPOSE["services"]) == {"synthetic_test"}
    service = COMPOSE["services"]["synthetic_test"]
    assert service["image"].startswith("example.invalid/")
    assert service["network_mode"] == "none"
    assert service["user"] == "20001:20001"
    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert service["pids_limit"] == 64
    assert service["mem_limit"] == "128m"
    assert service["cpus"] == 0.5
    assert not {
        "volumes",
        "privileged",
        "devices",
        "ports",
        "cap_add",
        "build",
        "pid",
        "ipc",
        "env_file",
        "secrets",
    }.intersection(service)


def test_ansible_fixture_has_no_mutating_tasks_or_privileges() -> None:
    assert PLAY["hosts"] == "localhost"
    assert PLAY["become"] is False
    assert PLAY["gather_facts"] is False
    assert PLAY["vars"] == {"fixture_value": "synthetic-only"}
    assert len(PLAY["tasks"]) == 2
    assert [set(task) - {"name"} for task in PLAY["tasks"]] == [
        {"ansible.builtin.assert"},
        {"ansible.builtin.debug"},
    ]
