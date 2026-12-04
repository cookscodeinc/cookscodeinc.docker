# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exact automation mapping tests; synthetic identities only."""

import base64
import hashlib
import json
import runpy
from pathlib import Path
from typing import Any

import pytest

CLA = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "roles/forgejo/files/integration_cla.py")
)
ROOT = "/api/v1/repos/fixture-org/fixture-repo"


def blob(raw: bytes) -> dict[str, str]:
    return {
        "type": "file",
        "encoding": "base64",
        "sha": hashlib.sha1(
            b"blob " + str(len(raw)).encode() + b"\0" + raw,
            usedforsecurity=False,
        ).hexdigest(),
        "content": base64.b64encode(raw).decode(),
    }


def fixture() -> tuple[Any, dict[str, Any], dict[str, Any]]:
    agreement = blob(b"Reviewed fixture agreement")
    workflow = blob(b'allowlist: "fixture-owner,fixture-bot"\n')
    signatures = blob(json.dumps({"signedContributors": []}).encode())
    receipt: dict[str, Any] = {
        "automation_mapping_approved": True,
        "repository": "fixture-org/fixture-repo",
        "repository_id": 19,
        "number": 1,
        "head": "a" * 40,
        "base": "b" * 40,
        "main": "c" * 40,
        "signature_head": "d" * 40,
        "agreement_blob": agreement["sha"],
        "workflow_blob": workflow["sha"],
        "local_user_id": 17,
        "local_login": "fixture-writer",
        "upstream_login": "fixture-bot",
        "reviewed_email": "fixture@example.invalid",
    }
    user = {"id": 17, "login": "fixture-writer"}
    author = {"name": "fixture-bot", "email": "fixture@example.invalid"}
    routes: dict[str, Any] = {
        ROOT: {
            "full_name": receipt["repository"],
            "private": True,
            "id": 19,
            "default_branch": "main",
        },
        ROOT
        + "/pulls/1": {
            "number": 1,
            "state": "open",
            "merged": False,
            "head": {"sha": receipt["head"], "repo_id": 19},
            "base": {"ref": "develop", "sha": receipt["base"], "repo_id": 19},
            "user": user,
        },
        ROOT
        + "/pulls/1/commits?limit=100": [
            {
                "sha": receipt["head"],
                "parents": [{"sha": receipt["base"]}],
                "commit": {"author": author, "committer": author},
                "author": user.copy(),
                "committer": user.copy(),
            }
        ],
    }
    for branch, key in (
        ("main", "main"),
        ("develop", "base"),
        ("cla-signatures", "signature_head"),
    ):
        routes[f"{ROOT}/branches/{branch}"] = {
            "name": branch,
            "commit": {"id": receipt[key]},
        }
    for ref in ("main", "base", "head", "signature_head"):
        routes[f"{ROOT}/contents/cla/v2/agreement.md?ref={receipt[ref]}"] = agreement
    for ref in ("base", "head"):
        routes[f"{ROOT}/contents/.github/workflows/cla.yml?ref={receipt[ref]}"] = (
            workflow
        )
    routes[
        f'{ROOT}/contents/cla/v2/signatures.json?ref={receipt["signature_head"]}'
    ] = signatures

    class API:
        def request(self, method: str, path: str) -> Any:
            assert method == "GET"
            return routes[path]

    return API(), receipt, routes


def test_candidate_is_not_pass() -> None:
    client, receipt, _ = fixture()
    receipt["automation_mapping_approved"] = False
    assert (
        CLA["inspect_candidate"](client, receipt)["result"] == "pending_owner_mapping"
    )
    with pytest.raises(ValueError, match="Owner-approved"):
        CLA["verify"](client, receipt)


def test_exact_approved_automation() -> None:
    client, receipt, _ = fixture()
    proof = CLA["verify"](client, receipt)
    assert proof["result"] == "pass" and proof["signature_count"] == 0


@pytest.mark.parametrize(
    "field",
    [
        "local_user_id",
        "local_login",
        "upstream_login",
        "reviewed_email",
        "agreement_blob",
        "workflow_blob",
        "base",
        "head",
        "signature_head",
        "repository_id",
    ],
)
def test_reject_identity_or_revision_drift(field: str) -> None:
    client, receipt, _ = fixture()
    receipt[field] = 99 if field in ("local_user_id", "repository_id") else "e" * 40
    with pytest.raises(ValueError):
        CLA["verify"](client, receipt)


def test_unmapped_author_is_rejected() -> None:
    client, receipt, routes = fixture()
    routes[ROOT + "/pulls/1/commits?limit=100"][0]["author"] = {
        "id": 99,
        "login": "different-writer",
    }
    with pytest.raises(ValueError, match="Conflicting"):
        CLA["verify"](client, receipt)


def test_unreviewed_second_commit_rejected() -> None:
    client, receipt, routes = fixture()
    commits = routes[ROOT + "/pulls/1/commits?limit=100"]
    commits.append(commits[0].copy())
    with pytest.raises(ValueError, match="exactly one"):
        CLA["verify"](client, receipt)


@pytest.mark.parametrize("role", ["author", "committer"])
def test_missing_forge_association_never_passes(role: str) -> None:
    client, receipt, routes = fixture()
    routes[ROOT + "/pulls/1/commits?limit=100"][0][role] = None
    candidate = CLA["inspect_candidate"](client, receipt)
    assert candidate["result"] == "pending_owner_mapping"
    assert role not in candidate["associated_roles"]
    with pytest.raises(ValueError, match="Forgejo-associated"):
        CLA["verify"](client, receipt)
