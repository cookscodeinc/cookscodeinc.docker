# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only, exact-revision CLA verification for the designated automation pilot."""

import base64
import hashlib
import json
import re
from typing import Any, Protocol

SHA = re.compile(r"[a-f0-9]{40}\Z")
REPO = re.compile(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+\Z")
AGREEMENT = "cla/v2/agreement.md"
SIGNATURES = "cla/v2/signatures.json"
WORKFLOW = ".github/workflows/cla.yml"


class ForgejoClient(Protocol):
    """Native JSON boundary; responses are validated by the receipt checks."""

    def request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> Any: ...


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def content(client: ForgejoClient, root: str, file: str, ref: str) -> tuple[str, bytes]:
    """Read and independently verify the Git blob returned by the local API."""
    require(SHA.fullmatch(ref) is not None, "Invalid content revision")
    entry = client.request("GET", f"{root}/contents/{file}?ref={ref}")
    require(
        entry["type"] == "file" and entry["encoding"] == "base64",
        "Unexpected CLA content format",
    )
    raw = base64.b64decode("".join(entry["content"].split()), validate=True)
    require(len(raw) <= 262144, "CLA content exceeds limit")
    blob = hashlib.sha1(
        b"blob " + str(len(raw)).encode() + b"\0" + raw, usedforsecurity=False
    ).hexdigest()
    require(blob == entry["sha"], "CLA blob integrity mismatch")
    return blob, raw


def inspect_candidate(client: ForgejoClient, receipt: dict[str, Any]) -> dict[str, Any]:
    """Prove exact approved automation attribution, never create a signature.

    Only one reviewed commit is accepted by the pilot. Multi-author and
    historical signature cases remain outside this narrowly defined profile.
    A Git author name or matching email alone is not an identity proof.
    """
    repository = receipt["repository"]
    require(REPO.fullmatch(repository) is not None, "Invalid repository")
    for key in (
        "head",
        "base",
        "main",
        "signature_head",
        "agreement_blob",
        "workflow_blob",
    ):
        require(SHA.fullmatch(receipt[key]) is not None, "Invalid reviewed SHA")
    require(
        type(receipt["number"]) is int and receipt["number"] > 0,
        "Invalid pull request number",
    )
    root = f"/api/v1/repos/{repository}"
    repo = client.request("GET", root)
    require(
        repo["full_name"] == repository
        and repo["private"] is True
        and repo["id"] == receipt["repository_id"]
        and repo["default_branch"] == "main",
        "Repository identity or default branch changed",
    )
    pr = client.request("GET", f"{root}/pulls/{receipt['number']}")
    require(
        pr["number"] == receipt["number"]
        and pr["state"] == "open"
        and pr["merged"] is False
        and pr["base"]["ref"] == "develop"
        and pr["head"]["sha"] == receipt["head"]
        and pr["base"]["sha"] == receipt["base"]
        and pr["base"]["repo_id"] == pr["head"]["repo_id"] == receipt["repository_id"],
        "Reviewed pull request identity or revisions changed",
    )
    require(
        pr["user"]["id"] == receipt["local_user_id"]
        and pr["user"]["login"] == receipt["local_login"],
        "Authenticated submitting account changed",
    )
    for branch, key in (
        ("main", "main"),
        ("develop", "base"),
        ("cla-signatures", "signature_head"),
    ):
        live = client.request("GET", f"{root}/branches/{branch}")
        require(
            live["name"] == branch and live["commit"]["id"] == receipt[key],
            "Reviewed protected branch revision changed",
        )

    for key in ("main", "base", "head", "signature_head"):
        blob, _ = content(client, root, AGREEMENT, receipt[key])
        require(blob == receipt["agreement_blob"], "Immutable agreement changed")

    workflow, raw = content(client, root, WORKFLOW, receipt["base"])
    require(workflow == receipt["workflow_blob"], "Reviewed CLA workflow changed")
    # The exact trusted workflow blob is pinned. Parse its existing literal allowlist.
    lines = [
        line.strip()
        for line in raw.decode().splitlines()
        if line.strip().startswith("allowlist:")
    ]
    require(len(lines) == 1, "Expected one reviewed exact automation allowlist")
    match = re.fullmatch(r'allowlist:\s*"([^"]+)"', lines[0])
    require(
        match is not None and receipt["upstream_login"] in match.group(1).split(","),
        "Mapped automation not in the existing allowlist",
    )
    head_workflow, _ = content(client, root, WORKFLOW, receipt["head"])
    require(head_workflow == workflow, "Feature changes CLA policy")
    _, signatures = content(client, root, SIGNATURES, receipt["signature_head"])
    records = json.loads(signatures)
    require(
        isinstance(records, dict)
        and isinstance(records.get("signedContributors"), list),
        "Missing or invalid signature storage",
    )

    commits = client.request(
        "GET", f"{root}/pulls/{receipt['number']}/commits?limit=100"
    )
    require(
        isinstance(commits, list) and len(commits) == 1,
        "Pilot requires exactly one reviewed contribution",
    )
    commit = commits[0]
    require(
        commit["sha"] == receipt["head"]
        and [parent["sha"] for parent in commit["parents"]] == [receipt["base"]],
        "Contribution ancestry changed",
    )
    raw_commit = commit["commit"]
    associated_roles = []
    for key in ("author", "committer"):
        require(
            raw_commit[key]["name"] == receipt["upstream_login"]
            and raw_commit[key]["email"] == receipt["reviewed_email"],
            "Reviewed contribution attribution changed",
        )
        associated = commit.get(key)
        require(
            associated is None
            or (
                associated["id"] == receipt["local_user_id"]
                and associated["login"] == receipt["local_login"]
            ),
            "Conflicting forge account association",
        )
        if associated is not None:
            associated_roles.append(key)
    return {
        "result": "pending_owner_mapping",
        "basis": "exact designated automation attribution candidate; no status published",
        "repository": repository,
        "number": receipt["number"],
        "head": receipt["head"],
        "base": receipt["base"],
        "agreement_blob": receipt["agreement_blob"],
        "signature_head": receipt["signature_head"],
        "local_user_id": receipt["local_user_id"],
        "local_login": receipt["local_login"],
        "upstream_login": receipt["upstream_login"],
        "signature_count": len(records["signedContributors"]),
        "associated_roles": associated_roles,
    }


def verify(client: ForgejoClient, receipt: dict[str, Any]) -> dict[str, Any]:
    """Only an explicitly approved, trusted receipt can produce a pass."""
    require(
        receipt.get("automation_mapping_approved") is True,
        "Owner-approved automation mapping required",
    )
    result = inspect_candidate(client, receipt)
    require(
        result["associated_roles"] == ["author", "committer"],
        "Require Forgejo-associated author and committer; Git metadata is not identity proof",
    )
    return {
        **result,
        "result": "pass",
        "basis": "owner-approved exact designated automation mapping",
    }
