# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Test guarded merge without contacting the live forge."""

import copy
import runpy
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
import yaml

ROLE = Path(__file__).resolve().parents[1] / "roles" / "forgejo"
PR = runpy.run_path(str(ROLE / "files/forgejo-pr"))
HEAD = "a" * 40
BASE = "b" * 40
REPO = "cookscodeinc/cookscodehq"
ROOT = "/api/v1/repos/" + REPO


def fixture() -> dict[str, Any]:
    return {
        "identity": "fixture-coordinator",
        "repository": REPO,
        "number": 1,
        "merge_commits": True,
        "pr": {
            "number": 1,
            "state": "open",
            "draft": False,
            "merged": False,
            "mergeable": True,
            "head": {"sha": HEAD, "ref": "feat-013", "repo_id": 1},
            "base": {"sha": BASE, "ref": "develop", "repo_id": 1},
        },
        "branch": {
            "name": "develop",
            "commit": {"id": BASE},
            "protected": True,
            "user_can_push": False,
            "user_can_merge": True,
            "enable_status_check": True,
            "status_check_contexts": ["local-quality", "local-cla"],
        },
        "status": {
            "sha": HEAD,
            "state": "success",
            "total_count": 2,
            "statuses": [
                {
                    "context": "local-quality",
                    "status": "success",
                    "creator": {"login": "fixture-signer"},
                    "description": f"verified base {BASE}",
                },
                {
                    "context": "local-cla",
                    "status": "success",
                    "creator": {"login": "fixture-signer"},
                    "description": f"verified base {BASE}",
                },
            ],
        },
    }


def client_for(state: dict[str, Any]) -> Mock:
    client = Mock()
    result = copy.deepcopy(state["pr"])
    result.update(merged=True, merge_commit_sha="c" * 40)
    reads = {
        "/api/v1/user": {"login": "fixture-coordinator", "is_admin": False},
        ROOT: {
            "full_name": REPO,
            "private": True,
            "permissions": {"admin": False, "push": True},
            "allow_merge_commits": True,
        },
        ROOT + "/pulls/1": state["pr"],
        ROOT + "/branches/develop": state["branch"],
        ROOT + "/branches/feat-013": {"commit": {"id": HEAD}},
        ROOT + "/commits/" + HEAD + "/status": state["status"],
    }
    merged = False

    def request(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        nonlocal merged
        if method == "POST":
            assert path == ROOT + "/pulls/1/merge"
            assert payload == {
                "Do": "merge",
                "head_commit_id": HEAD,
                "force_merge": False,
                "delete_branch_after_merge": False,
                "merge_when_checks_succeed": False,
            }
            merged = True
            return None
        if merged and path == ROOT + "/pulls/1":
            return result
        return reads[path]

    client.request.side_effect = request
    return client


def test_exact_merge() -> None:
    client = client_for(fixture())
    result = PR["merge"](
        client, REPO, 1, "feat-013", "develop", HEAD, BASE, verifier="fixture-signer"
    )
    assert result["merge_commit"] == "c" * 40
    assert sum(c.args[0] == "POST" for c in client.request.call_args_list) == 1


@pytest.mark.parametrize(
    ("section", "key", "value"),
    [
        ("branch", "protected", False),
        ("branch", "commit", {"id": "d" * 40}),
        ("branch", "user_can_push", True),
        ("branch", "user_can_merge", False),
        ("branch", "enable_status_check", False),
        ("branch", "status_check_contexts", ["local-quality"]),
        ("branch", "status_check_contexts", ["local-quality", "local-cla", "*"]),
        ("pr", "draft", True),
        ("pr", "mergeable", False),
        ("pr", "merged", True),
        ("status", "state", "failure"),
        ("status", "sha", "c" * 40),
        ("status", "statuses", []),
        ("status", "total_count", 3),
    ],
)
def test_reject_without_post(section: str, key: str, value: Any) -> None:
    state = fixture()
    state[section][key] = value
    client = client_for(state)
    with pytest.raises(ValueError):
        PR["merge"](
            client,
            REPO,
            1,
            "feat-013",
            "develop",
            HEAD,
            BASE,
            verifier="fixture-signer",
        )
    assert all(c.args[0] == "GET" for c in client.request.call_args_list)


def test_head_and_base_drift() -> None:
    for field in ("head", "base"):
        state = fixture()
        state["pr"][field]["sha"] = "c" * 40
        with pytest.raises(ValueError):
            PR["gate"](
                state, "feat-013", "develop", HEAD, BASE, verifier="fixture-signer"
            )


@pytest.mark.parametrize("source", ["main", "cla-signatures", "feat-abc"])
def test_reject_wrong_flow(source: str) -> None:
    with pytest.raises(ValueError):
        PR["gate"](fixture(), source, "develop", HEAD, BASE, verifier="fixture-signer")


def test_push_created_pr_ref() -> None:
    state = fixture()
    state["pr"]["head"]["ref"] = "refs/pull/1/head"
    PR["gate"](state, "feat-013", "develop", HEAD, BASE, verifier="fixture-signer")


def test_agent_setup_moved_to_the_ai_collection() -> None:
    """The agent's setup (account, token, tools) is in cookscodeinc.ai.forgejo_agent_access, not in this role."""
    for gone in ("tasks/agent_access.yml", "tasks/agent_tools.yml", "files/git-remote-forgejo"):
        assert not (ROLE / gone).exists(), gone
    specs = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text())
    assert "agent_access" not in specs["argument_specs"] and "agent_tools" not in specs["argument_specs"]


@pytest.mark.parametrize("tamper", ["writer", "base", "missing", "self"])
def test_untrusted_status_rejected(tamper: str) -> None:
    state = fixture()
    verifier = "fixture-signer"
    if tamper == "writer":
        state["status"]["statuses"][0]["creator"]["login"] = "fixture-agent"
    elif tamper == "base":
        state["status"]["statuses"][0]["description"] = "verified base " + "c" * 40
    elif tamper == "missing":
        del state["status"]["statuses"][0]["creator"]
    else:
        verifier = state["identity"]
    client = client_for(state)
    with pytest.raises(ValueError):
        PR["merge"](
            client, REPO, 1, "feat-013", "develop", HEAD, BASE, verifier=verifier
        )
    assert all(c.args[0] == "GET" for c in client.request.call_args_list)


def with_extra_check(status: str) -> dict[str, Any]:
    state = fixture()
    state["status"]["statuses"].append(
        {
            "context": "CLA Assistant / CLAAssistant (pull_request_target)",
            "status": status,
            "creator": None,
            "description": "imported GitHub workflow",
        }
    )
    state["status"]["total_count"] = 3
    state["status"]["state"] = "pending" if status == "pending" else status
    return state


def test_pending_non_required_check_does_not_block() -> None:
    state = with_extra_check("pending")
    PR["gate"](state, "feat-013", "develop", HEAD, BASE, verifier="fixture-signer")


@pytest.mark.parametrize("status", ["failure", "error"])
def test_failed_non_required_check_still_blocks(status: str) -> None:
    with pytest.raises(ValueError, match="Required checks"):
        PR["gate"](
            with_extra_check(status),
            "feat-013",
            "develop",
            HEAD,
            BASE,
            verifier="fixture-signer",
        )


def test_pending_required_check_blocks() -> None:
    state = fixture()
    state["status"]["statuses"][0]["status"] = "pending"
    with pytest.raises(ValueError, match="Required checks"):
        PR["gate"](state, "feat-013", "develop", HEAD, BASE, verifier="fixture-signer")
