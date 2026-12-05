# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Repository-policy integration: live native-CI and CLA proof, no per-PR receipt.

The owner approves a repository once: its identity, the reviewed native quality
workflow blob, the reviewed CLA agreement and workflow blobs, and the contributor
identities whose commit emails map to an upstream CLA identity. For every pull
request the verifier then proves, live and read-only:

* Forgejo's own Actions record shows the newest run of the pinned workflow on the
  exact head commit succeeded. Commit statuses are never accepted as quality
  evidence because any writer can post them; Actions run records cannot be posted.
* The pinned workflow is byte-identical on head and base, so a pull request
  cannot weaken its own checks. A head listed in ``bootstrap_heads`` may introduce
  the workflow to a base that does not have it yet (one-time owner approval).
* Every commit author and committer resolves to an owner-approved identity whose
  upstream login is in the pinned CLA allowlist or in the signature record.

Nothing here executes contribution code, creates signatures or bypasses branch
protection; the coordinator still merges only through the protected PR gate.
"""

import base64
import json
import re
from typing import Any, Protocol, cast

SHA = re.compile(r"[a-f0-9]{40}\Z")
REPO = re.compile(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+\Z")
WORKFLOW_PATH = re.compile(r"\.forgejo/workflows/[A-Za-z0-9_.-]+\.ya?ml\Z")
LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\[\]-]{0,63}\Z")
EMAIL = re.compile(r"[^@\s]{1,64}@[^@\s]{1,255}\Z")
KEYS = ("repository", "number", "source", "target", "head", "base")
MAX_COMMITS = 250
PAGE = 50


class ForgejoClient(Protocol):
    """Native JSON boundary; every response is validated here."""

    def request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> Any: ...


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def validate_repository_policy(entry: Any) -> dict[str, Any]:
    """Reject incomplete or ambiguous owner repository approvals."""
    require(isinstance(entry, dict), "Invalid repository policy")
    approved = cast(dict[str, Any], entry)
    entry = approved
    require(
        isinstance(entry.get("repository"), str)
        and REPO.fullmatch(entry["repository"]) is not None
        and type(entry.get("repository_id")) is int
        and entry["repository_id"] > 0
        and entry.get("target") == "develop",
        "Invalid repository identity",
    )
    quality = entry.get("quality")
    require(
        isinstance(quality, dict)
        and isinstance(quality.get("workflow"), str)
        and WORKFLOW_PATH.fullmatch(quality["workflow"]) is not None
        and isinstance(quality.get("workflow_blob"), str)
        and SHA.fullmatch(quality["workflow_blob"]) is not None
        and isinstance(quality.get("bootstrap_heads", []), list)
        and all(
            isinstance(head, str) and SHA.fullmatch(head)
            for head in quality.get("bootstrap_heads", [])
        ),
        "Invalid native quality policy",
    )
    cla = entry.get("cla")
    require(
        isinstance(cla, dict)
        and all(
            isinstance(cla.get(key), str) and SHA.fullmatch(cla[key])
            for key in ("agreement_blob", "workflow_blob")
        )
        and isinstance(cla.get("identities"), list)
        and len(cla["identities"]) > 0,
        "Invalid CLA policy",
    )
    seen: set[str] = set()
    for identity in cla["identities"]:
        require(
            isinstance(identity, dict)
            and isinstance(identity.get("upstream_login"), str)
            and LOGIN.fullmatch(identity["upstream_login"]) is not None
            and isinstance(identity.get("local_login"), str)
            and LOGIN.fullmatch(identity["local_login"]) is not None
            and type(identity.get("local_user_id")) is int
            and identity["local_user_id"] > 0
            and isinstance(identity.get("emails"), list)
            and len(identity["emails"]) > 0
            and all(
                isinstance(email, str) and EMAIL.fullmatch(email)
                for email in identity["emails"]
            ),
            "Invalid CLA identity mapping",
        )
        emails = {email.lower() for email in identity["emails"]}
        require(not emails & seen, "An email may map to only one identity")
        seen |= emails
    return approved


def repository_receipt(policy: dict[str, Any], request: dict[str, Any]) -> Any:
    """Derive a receipt from a once-approved repository policy, or return None."""
    matches = [
        entry
        for entry in policy.get("repositories", [])
        if isinstance(entry, dict) and entry.get("repository") == request["repository"]
    ]
    if not matches:
        return None
    require(len(matches) == 1, "Ambiguous repository policy")
    entry = validate_repository_policy(matches[0])
    require(request["target"] == entry["target"], "Policy permits develop only")
    for key in ("head", "base"):
        require(SHA.fullmatch(request[key]) is not None, "Invalid reviewed SHA")
    return {
        **{key: request[key] for key in KEYS},
        "mode": "repository",
        "policy": entry,
    }


def workflow_blob(client: ForgejoClient, root: str, path: str, ref: str) -> Any:
    """Return a file's blob SHA at an exact revision, or None when it is absent.

    Walk the tree from the repository root so a missing parent directory is an
    explicit absence rather than an error that could be confused with denial.
    """
    require(SHA.fullmatch(ref) is not None, "Invalid content revision")
    parts = path.split("/")
    prefix = ""
    for depth, name in enumerate(parts):
        route = (
            f"{root}/contents/{prefix}?ref={ref}"
            if prefix
            else (f"{root}/contents?ref={ref}")
        )
        listing = client.request("GET", route)
        require(isinstance(listing, list), "Unexpected directory listing")
        entries = [item for item in listing if item.get("name") == name]
        require(len(entries) <= 1, "Ambiguous tree listing")
        if not entries:
            return None
        last = depth == len(parts) - 1
        require(
            entries[0].get("type") == ("file" if last else "dir"),
            "Unexpected tree entry type",
        )
        prefix = f"{prefix}/{name}" if prefix else name
    require(SHA.fullmatch(str(entries[0].get("sha"))) is not None, "Invalid blob SHA")
    return entries[0]["sha"]


def verify_native_quality(
    client: ForgejoClient, receipt: dict[str, Any]
) -> dict[str, Any]:
    """Prove the newest pinned native workflow run on the exact head succeeded."""
    entry = receipt["policy"]
    quality = entry["quality"]
    root = "/api/v1/repos/" + receipt["repository"]
    repo = client.request("GET", root)
    require(
        repo["full_name"] == receipt["repository"]
        and repo["id"] == entry["repository_id"]
        and repo["private"] is True,
        "Repository identity changed",
    )
    pinned = quality["workflow_blob"]
    require(
        workflow_blob(client, root, quality["workflow"], receipt["head"]) == pinned,
        "Head does not carry the reviewed native quality workflow",
    )
    base_blob = workflow_blob(client, root, quality["workflow"], receipt["base"])
    require(
        base_blob == pinned
        or (
            base_blob is None and receipt["head"] in quality.get("bootstrap_heads", [])
        ),
        "Base does not carry the reviewed native quality workflow",
    )
    workflow_id = quality["workflow"].rpartition("/")[2]
    result = client.request(
        "GET", f"{root}/actions/runs?head_sha={receipt['head']}&limit={PAGE}"
    )
    runs = [
        run
        for run in result["workflow_runs"]
        if run["commit_sha"] == receipt["head"] and run["workflow_id"] == workflow_id
    ]
    require(
        type(result["total_count"]) is int and result["total_count"] <= PAGE,
        "Too many runs for one commit; inspect before merging",
    )
    require(runs, "No native quality run for the exact head")
    newest = max(runs, key=lambda run: int(run["id"]))
    require(
        newest["status"] == "success"
        and newest["repository"]["id"] == entry["repository_id"]
        and newest["is_fork_pull_request"] is False
        and newest["need_approval"] is False,
        "Newest native quality run on the exact head did not succeed",
    )
    return {"run": int(newest["id"]), "workflow_blob": pinned}


def signature_logins(client: ForgejoClient, root: str, ref: str) -> set[str]:
    """Read the CLA signature record at an exact revision."""
    entry = client.request("GET", f"{root}/contents/cla/v2/signatures.json?ref={ref}")
    require(
        entry["type"] == "file" and entry["encoding"] == "base64",
        "Unexpected signature storage",
    )
    records = json.loads(base64.b64decode("".join(entry["content"].split())))
    require(
        isinstance(records, dict)
        and isinstance(records.get("signedContributors"), list),
        "Invalid signature storage",
    )
    return {
        str(record.get("name"))
        for record in records["signedContributors"]
        if isinstance(record, dict) and record.get("name")
    }


def resolve(
    identities: list[dict[str, Any]], associated: Any, raw: dict[str, Any]
) -> dict[str, Any]:
    """Map one commit role to an owner-approved identity, failing closed."""
    if associated is not None:
        matches = [
            identity
            for identity in identities
            if identity["local_user_id"] == associated["id"]
            and identity["local_login"] == associated["login"]
        ]
    else:
        email = str(raw.get("email", "")).lower()
        matches = [
            identity
            for identity in identities
            if email in {value.lower() for value in identity["emails"]}
        ]
    require(len(matches) == 1, "Commit identity is not an approved CLA identity")
    return matches[0]


def verify_repository_cla(
    client: ForgejoClient, cla_module: dict[str, Any], receipt: dict[str, Any]
) -> dict[str, Any]:
    """Prove every contribution commit maps to a covered CLA identity."""
    entry, cla = receipt["policy"], receipt["policy"]["cla"]
    root = "/api/v1/repos/" + receipt["repository"]
    repo = client.request("GET", root)
    require(
        repo["full_name"] == receipt["repository"]
        and repo["id"] == entry["repository_id"]
        and repo["private"] is True
        and repo["default_branch"] == "main",
        "Repository identity or default branch changed",
    )
    pr = client.request("GET", f"{root}/pulls/{receipt['number']}")
    require(
        pr["number"] == receipt["number"]
        and pr["state"] == "open"
        and pr["merged"] is False
        and pr["base"]["ref"] == receipt["target"]
        and pr["head"]["sha"] == receipt["head"]
        and pr["base"]["sha"] == receipt["base"]
        and pr["base"]["repo_id"] == pr["head"]["repo_id"] == entry["repository_id"],
        "Pull request identity or revisions changed",
    )
    identities = cla["identities"]
    require(
        any(
            identity["local_user_id"] == pr["user"]["id"]
            and identity["local_login"] == pr["user"]["login"]
            for identity in identities
        ),
        "Pull request submitter is not an approved identity",
    )
    tips = {
        branch: client.request("GET", f"{root}/branches/{branch}")["commit"]["id"]
        for branch in ("main", "cla-signatures")
    }
    for ref in (tips["main"], receipt["base"], receipt["head"], tips["cla-signatures"]):
        blob, _ = cla_module["content"](client, root, cla_module["AGREEMENT"], ref)
        require(blob == cla["agreement_blob"], "Immutable agreement changed")
    workflow, raw = cla_module["content"](
        client, root, cla_module["WORKFLOW"], receipt["base"]
    )
    require(workflow == cla["workflow_blob"], "Reviewed CLA workflow changed")
    head_workflow, _ = cla_module["content"](
        client, root, cla_module["WORKFLOW"], receipt["head"]
    )
    require(head_workflow == workflow, "Feature changes CLA policy")
    lines = [
        line.strip()
        for line in raw.decode().splitlines()
        if line.strip().startswith("allowlist:")
    ]
    require(len(lines) == 1, "Expected one reviewed allowlist")
    match = re.fullmatch(r'allowlist:\s*"([^"]+)"', lines[0])
    require(match is not None, "Unreadable reviewed allowlist")
    covered = set(cast(re.Match[str], match).group(1).split(",")) | signature_logins(
        client, root, tips["cla-signatures"]
    )
    commits: list[dict[str, Any]] = []
    for page in range(1, MAX_COMMITS // PAGE + 2):
        rows = client.request(
            "GET",
            f"{root}/pulls/{receipt['number']}/commits?page={page}&limit={PAGE}",
        )
        require(isinstance(rows, list), "Unexpected commit listing")
        commits += rows
        if len(rows) < PAGE:
            break
    require(
        0 < len(commits) <= MAX_COMMITS
        and len({commit["sha"] for commit in commits}) == len(commits)
        and receipt["head"] in {commit["sha"] for commit in commits},
        "Unexpected or oversized contribution",
    )
    upstream: set[str] = set()
    for commit in commits:
        for role in ("author", "committer"):
            identity = resolve(identities, commit.get(role), commit["commit"][role])
            require(
                identity["upstream_login"] in covered,
                "Contributor identity is not covered by the CLA",
            )
            upstream.add(identity["upstream_login"])
    return {
        "result": "pass",
        "basis": "owner-approved repository identity mapping",
        "commits": len(commits),
        "identities": sorted(upstream),
    }
