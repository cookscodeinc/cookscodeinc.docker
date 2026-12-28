# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Verify protection reconciliation without changing live repositories."""

import copy
import runpy
from pathlib import Path
from typing import Any

import pytest
import yaml

ROLE = Path(__file__).resolve().parents[1] / "roles" / "forgejo"
ACCESS = runpy.run_path(str(ROLE / "files/forgejo_client.py"))
ROOT = "/api/v1/repos/cookscodeinc/example-site"
DATA: dict[str, Any] = {
    "integration_approved": True,
    "admin_username": "fixture-owner",
    "username": "fixture-writer",
    "checks": ["quality", "licence"],
    "integration_repositories": [
        {
            "namespace": "cookscodeinc",
            "repository": "example-site",
            "signature_writer": "fixture-signer",
            "coordinator": "fixture-coordinator",
        }
    ],
}


class Fixture:
    def __init__(self) -> None:
        self.rules: list[dict[str, Any]] = []
        self.writes: list[dict[str, Any]] = []
        self.name = "cookscodeinc/example-site"

    def request(  # noqa: PLR0911
        self,
        method: str,
        path: str,
        expected: set[int],
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, Any]:
        if method == "POST":
            assert path == ROOT + "/branch_protections"
            assert payload is not None
            self.writes.append(copy.deepcopy(payload))
            self.rules.append(copy.deepcopy(payload))
            return 201, copy.deepcopy(payload)
        assert method == "GET"
        if path == "/api/v1/user":
            return 200, {"login": "fixture-owner", "is_admin": True}
        if path == "/api/v1/users/fixture-signer":
            return 200, {"login": "fixture-signer", "is_admin": False}
        if path == "/api/v1/users/fixture-coordinator":
            return 200, {"login": "fixture-coordinator", "is_admin": False}
        if path in (
            ROOT + "/collaborators/fixture-signer/permission",
            ROOT + "/collaborators/fixture-coordinator/permission",
        ):
            return 200, {"permission": "write"}
        if path == ROOT:
            return 200, {"full_name": self.name, "private": True}
        if path == ROOT + "/branch_protections":
            return 200, copy.deepcopy(self.rules)
        if path.startswith(ROOT + "/branches/"):
            name = path.rsplit("/", 1)[-1]
            return 200, {
                "name": name,
                "protected": any(r["rule_name"] == name for r in self.rules),
            }
        raise AssertionError(path)


def test_convergence_and_protections() -> None:
    api = Fixture()
    assert ACCESS["integration_policy"](DATA, api) == 3
    assert ACCESS["integration_policy"](DATA, api) == 0
    assert len(api.writes) == 3
    for rule in api.rules[:2]:
        assert rule["enable_push"] is False
        assert rule["apply_to_admins"] is True
        assert rule["enable_status_check"] is True
        assert rule["block_on_outdated_branch"] is True
        assert rule["enable_merge_whitelist"] is True
        assert rule["merge_whitelist_usernames"] == ["fixture-coordinator"]
        assert set(rule["status_check_contexts"]) == {"quality", "licence"}
    assert api.rules[2]["push_whitelist_usernames"] == ["fixture-signer"]


def test_without_a_coordinator_any_writer_merges() -> None:
    """'Only the coordinator may merge' is a setting: strict merge names the coordinator; without one, no merge list."""
    data = copy.deepcopy(DATA)
    del data["integration_repositories"][0]["coordinator"]
    api = Fixture()
    assert ACCESS["integration_policy"](data, api) == 3
    for rule in api.rules[:2]:
        assert rule["enable_merge_whitelist"] is False
        assert rule["merge_whitelist_usernames"] == []
        assert set(rule["status_check_contexts"]) == {"quality", "licence"}
    assert api.rules[2]["merge_whitelist_usernames"] == ["fixture-signer"]
    assert ACCESS["integration_policy"](data, api) == 0


def test_without_checks_and_without_an_everyday_writer() -> None:
    """The defaults: no check is waited for, and no writer is named."""
    data = {**DATA, "username": "", "checks": []}
    api = Fixture()
    assert ACCESS["integration_policy"](data, api) == 3
    for rule in api.rules:
        assert rule["enable_status_check"] is False
        assert rule["status_check_contexts"] == []
    with pytest.raises(ValueError, match="Invalid check names"):
        ACCESS["integration_policy"]({**DATA, "checks": [" "]}, api)


def test_several_repositories_in_one_run() -> None:
    """The accounts of the first repository do not get into the comparison of the second one."""
    second = {**DATA["integration_repositories"][0], "repository": "example-two"}
    data = {
        **DATA,
        "integration_repositories": [DATA["integration_repositories"][0], second],
    }

    class Two(Fixture):
        def __init__(self) -> None:
            super().__init__()
            self.other = Fixture()
            self.other.name = "cookscodeinc/example-two"

        def request(self, method: str, path: str, *rest: Any) -> tuple[int, Any]:
            if "/example-two" in path:
                path = path.replace("/example-two", "/example-site")
                return self.other.request(method, path, *rest)
            return super().request(method, path, *rest)

    api = Two()
    assert ACCESS["integration_policy"](data, api) == 6
    assert ACCESS["integration_policy"](data, api) == 0


def test_existing_rule_not_overwritten() -> None:
    api = Fixture()
    rule = ACCESS["desired_protection"](
        "develop", "fixture-signer", "fixture-coordinator", ["quality", "licence"]
    )
    rule["enable_push"] = True
    api.rules.append(rule)
    with pytest.raises(ValueError, match="Existing rule"):
        ACCESS["integration_policy"](DATA, api)
    assert api.writes == []


def test_wildcard_is_not_replaced() -> None:
    api = Fixture()
    api.rules.append({"rule_name": "*"})
    with pytest.raises(ValueError, match="custom rule"):
        ACCESS["integration_policy"](DATA, api)
    assert api.writes == []


@pytest.mark.parametrize("signer", ["fixture-writer", "fixture-owner"])
def test_signer_separation(signer: str) -> None:
    api = Fixture()
    data = copy.deepcopy(DATA)
    data["integration_repositories"][0]["signature_writer"] = signer
    with pytest.raises(ValueError, match="Separate"):
        ACCESS["integration_policy"](data, api)
    assert api.writes == []


def test_approval_required() -> None:
    api = Fixture()
    with pytest.raises(ValueError, match="Approval"):
        ACCESS["integration_policy"]({**DATA, "integration_approved": False}, api)
    assert api.writes == []


def test_owner_entry_is_secret_safe() -> None:
    tasks = yaml.safe_load((ROLE / "tasks/integration_policy.yml").read_text())
    command = tasks[1]
    assert command["no_log"] is True
    assert command["become"] is True
    assert "forgejo_admin_password" not in str(
        command["ansible.builtin.command"]["argv"]
    )
    assert "forgejo_admin_password" in command["ansible.builtin.command"]["stdin"]
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
    assert defaults["forgejo_integration_approved"] is False
    assert defaults["forgejo_integration_repositories"] == []
    assert defaults["forgejo_integration_checks"] == []
    assert defaults["forgejo_integration_writer"] == ""
