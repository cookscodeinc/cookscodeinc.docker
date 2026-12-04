# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Receipt-bound coordinator checks independent of the live forge."""

import copy
import runpy
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

ROLE = Path(__file__).resolve().parents[1] / "roles" / "forgejo"
BROKER = runpy.run_path(str(ROLE / "files/integration_broker.py"))
PR = runpy.run_path(str(ROLE / "files/forgejo-pr"))
REQUEST: dict[str, Any] = {
    "repository": "fixture-org/fixture-repo",
    "number": 1,
    "source": "feat-001",
    "target": "develop",
    "head": "a" * 40,
    "base": "b" * 40,
}
POLICY: dict[str, Any] = {
    "port": 3300,
    "coordinator": {
        "username": "fixture-coordinator",
        "host_user": "fixture-coordinator",
    },
    "verifier": {"username": "fixture-signer", "host_user": "fixture-verifier"},
    "receipts": [REQUEST],
}


def test_exact_receipt() -> None:
    assert BROKER["exact_receipt"](POLICY, REQUEST) == REQUEST


@pytest.mark.parametrize("field", list(REQUEST))
def test_refuse_drift(field: str) -> None:
    request = dict(REQUEST)
    request[field] = 2 if field == "number" else "unexpected"
    with pytest.raises(ValueError):
        BROKER["exact_receipt"](POLICY, request)


def test_refuse_noninteger_number() -> None:
    with pytest.raises(ValueError):
        BROKER["exact_receipt"](POLICY, {**REQUEST, "number": True})


def test_refuse_extra_fields() -> None:
    with pytest.raises(ValueError):
        BROKER["exact_receipt"](POLICY, {**REQUEST, "verifier": "fixture-writer"})


def test_refuse_main() -> None:
    request = {**REQUEST, "target": "main", "source": "develop"}
    with pytest.raises(ValueError):
        BROKER["exact_receipt"]({**POLICY, "receipts": [request]}, request)


def test_receipt_replay_and_exact_parents() -> None:
    client = Mock()
    module = dict(PR)
    module["inspect"] = Mock(
        return_value={
            "identity": "fixture-coordinator",
            "pr": {
                "merged": True,
                "head": {"sha": REQUEST["head"]},
                "merge_commit_sha": "c" * 40,
            },
        }
    )
    module["merge"] = Mock()
    client.request.return_value = {
        "sha": "c" * 40,
        "parents": [{"sha": REQUEST["base"]}, {"sha": REQUEST["head"]}],
    }
    result = BROKER["integrate"](client, module, {}, POLICY, REQUEST)
    assert result["merged"] and result["merge_commit"] == "c" * 40
    module["merge"].assert_not_called()
    client.request.return_value["parents"].reverse()
    with pytest.raises(ValueError):
        BROKER["integrate"](client, module, {}, POLICY, REQUEST)


def test_wrong_coordinator_refused() -> None:
    module = dict(PR)
    module["inspect"] = Mock(return_value={"identity": "fixture-writer"})
    module["merge"] = Mock()
    with pytest.raises(ValueError):
        BROKER["integrate"](Mock(), module, {}, POLICY, REQUEST)
    module["merge"].assert_not_called()


def test_root_policy_rejects_agent_owned_file(tmp_path: Path) -> None:
    path = tmp_path / "policy.json"
    path.write_text("{}")
    path.chmod(0o666)
    with pytest.raises(ValueError):
        BROKER["load_policy"](path)


def test_requires_unique_receipt() -> None:
    policy = copy.deepcopy(POLICY)
    policy["receipts"].append(REQUEST)
    with pytest.raises(ValueError):
        BROKER["exact_receipt"](policy, REQUEST)


def test_fresh_merge_requires_bound_cla() -> None:
    client = Mock()
    module = dict(PR)
    module["inspect"] = Mock(
        return_value={"identity": "fixture-coordinator", "pr": {"merged": False}}
    )
    module["merge"] = Mock(return_value={"merge_commit": "c" * 40})
    client.request.return_value = {
        "sha": "c" * 40,
        "parents": [{"sha": REQUEST["base"]}, {"sha": REQUEST["head"]}],
    }
    cla = {"verify": Mock(return_value={"result": "pass"})}
    with pytest.raises(ValueError, match="Missing exact CLA"):
        BROKER["integrate"](client, module, cla, POLICY, REQUEST)
    module["merge"].assert_not_called()
    receipt: dict[str, Any] = {**REQUEST, "cla": {**REQUEST, "head": "d" * 40}}
    policy = {**POLICY, "receipts": [receipt]}
    with pytest.raises(ValueError, match="does not match"):
        BROKER["integrate"](client, module, cla, policy, REQUEST)
    cla["verify"].assert_not_called()
    module["merge"].assert_not_called()
    receipt["cla"]["head"] = REQUEST["head"]
    cla["verify"].return_value = {"result": "pending_owner_mapping"}
    with pytest.raises(ValueError, match="did not pass"):
        BROKER["integrate"](client, module, cla, policy, REQUEST)
    module["merge"].assert_not_called()
    cla["verify"].side_effect = ValueError("Unassociated author")
    with pytest.raises(ValueError, match="Unassociated author"):
        BROKER["integrate"](client, module, cla, policy, REQUEST)
    module["merge"].assert_not_called()
    cla["verify"].side_effect = None
    cla["verify"].return_value = {"result": "pass"}
    assert BROKER["integrate"](client, module, cla, policy, REQUEST)["merged"]
    cla["verify"].assert_called_with(client, receipt["cla"])
    module["merge"].assert_called_once()
