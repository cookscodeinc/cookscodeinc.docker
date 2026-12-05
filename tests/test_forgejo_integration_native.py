# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Repository-policy integration: live native CI and CLA proof without receipts."""

import base64
import copy
import hashlib
import json
import runpy
from pathlib import Path
from typing import Any

import pytest

FILES = Path(__file__).resolve().parents[1] / "roles" / "forgejo" / "files"
NATIVE = runpy.run_path(str(FILES / "integration_native.py"))
CLA = runpy.run_path(str(FILES / "integration_cla.py"))
BROKER = runpy.run_path(str(FILES / "integration_broker.py"))
VERIFIER = runpy.run_path(str(FILES / "integration_verifier.py"))
REPOSITORY = "fixture-org/fixture-repo"
ROOT = f"/api/v1/repos/{REPOSITORY}"
HEAD, BASE, MAIN, SIGS = "a" * 40, "b" * 40, "c" * 40, "d" * 40
WORKFLOW = ".forgejo/workflows/native-quality.yml"
WORKFLOW_BLOB = "e" * 40
AGREEMENT = b"fixture agreement\n"
CLA_YML = b'name: cla\n        allowlist: "fixture-bot,dependabot[bot]"\n'
SIGNATURES = json.dumps({"signedContributors": [{"name": "fixture-human"}]}).encode()
REQUEST: dict[str, Any] = {
    "repository": REPOSITORY,
    "number": 6,
    "source": "feat-068",
    "target": "develop",
    "head": HEAD,
    "base": BASE,
}
BOT = {
    "upstream_login": "fixture-bot",
    "local_login": "fixture-agent",
    "local_user_id": 2,
    "emails": ["bot+github@example.invalid", "bot@example.invalid"],
}
HUMAN = {
    "upstream_login": "fixture-human",
    "local_login": "fixture-owner",
    "local_user_id": 3,
    "emails": ["owner@example.invalid"],
}


def blob(raw: bytes) -> str:
    return hashlib.sha1(
        b"blob " + str(len(raw)).encode() + b"\0" + raw, usedforsecurity=False
    ).hexdigest()


ENTRY: dict[str, Any] = {
    "repository": REPOSITORY,
    "repository_id": 1,
    "target": "develop",
    "quality": {"workflow": WORKFLOW, "workflow_blob": WORKFLOW_BLOB},
    "cla": {
        "agreement_blob": blob(AGREEMENT),
        "workflow_blob": blob(CLA_YML),
        "identities": [BOT, HUMAN],
    },
}
POLICY: dict[str, Any] = {"receipts": [], "repositories": [ENTRY]}


def file_entry(raw: bytes) -> dict[str, Any]:
    return {
        "type": "file",
        "encoding": "base64",
        "content": base64.b64encode(raw).decode(),
        "sha": blob(raw),
    }


class Forge:
    """Fake read-only Forgejo API for one repository."""

    def __init__(self) -> None:
        self.workflow = {HEAD: WORKFLOW_BLOB, BASE: WORKFLOW_BLOB}
        self.cla_yml = dict.fromkeys((HEAD, BASE), CLA_YML)
        self.runs: list[dict[str, Any]] = [self.run(10, "success")]
        self.user = {"id": 2, "login": "fixture-agent"}
        self.commits: list[dict[str, Any]] = [
            self.commit(HEAD, None, "bot+github@example.invalid")
        ]

    @staticmethod
    def run(run_id: int, status: str, sha: str = HEAD) -> dict[str, Any]:
        return {
            "id": run_id,
            "commit_sha": sha,
            "workflow_id": "native-quality.yml",
            "status": status,
            "repository": {"id": 1},
            "is_fork_pull_request": False,
            "need_approval": False,
        }

    @staticmethod
    def commit(sha: str, associated: Any, email: str) -> dict[str, Any]:
        raw = {"name": "x", "email": email}
        return {
            "sha": sha,
            "author": associated,
            "committer": associated,
            "commit": {"author": raw, "committer": raw},
        }

    def listing(self, ref: str, prefix: str) -> list[dict[str, Any]]:
        present = self.workflow.get(ref)
        if prefix == "":
            return [{"name": "README.md", "type": "file", "sha": "f" * 40}] + (
                [{"name": ".forgejo", "type": "dir", "sha": "0" * 40}]
                if present
                else []
            )
        if prefix == ".forgejo":
            return [{"name": "workflows", "type": "dir", "sha": "1" * 40}]
        return [{"name": "native-quality.yml", "type": "file", "sha": present}]

    def request(  # noqa: PLR0911 - one fake route per API endpoint
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> Any:
        assert method == "GET", "repository policy checks are read-only"
        route, _, query = path.partition("?")
        params = dict(item.split("=", 1) for item in query.split("&") if item)
        if route == ROOT:
            return {
                "full_name": REPOSITORY,
                "id": 1,
                "private": True,
                "default_branch": "main",
            }
        if route == f"{ROOT}/contents":
            return self.listing(params["ref"], "")
        if route.startswith(f"{ROOT}/contents/.forgejo"):
            return self.listing(params["ref"], route.split("/contents/")[1])
        if route == f"{ROOT}/contents/{CLA['AGREEMENT']}":
            return file_entry(AGREEMENT)
        if route == f"{ROOT}/contents/{CLA['WORKFLOW']}":
            return file_entry(self.cla_yml[params["ref"]])
        if route == f"{ROOT}/contents/cla/v2/signatures.json":
            return file_entry(SIGNATURES)
        if route == f"{ROOT}/actions/runs":
            assert params["head_sha"] == HEAD
            return {"total_count": len(self.runs), "workflow_runs": self.runs}
        if route == f"{ROOT}/pulls/6":
            return {
                "number": 6,
                "state": "open",
                "merged": False,
                "user": self.user,
                "head": {"sha": HEAD, "repo_id": 1, "ref": "feat-068"},
                "base": {"sha": BASE, "repo_id": 1, "ref": "develop"},
            }
        if route == f"{ROOT}/pulls/6/commits":
            return self.commits if params["page"] == "1" else []
        if route == f"{ROOT}/branches/main":
            return {"commit": {"id": MAIN}}
        if route == f"{ROOT}/branches/cla-signatures":
            return {"commit": {"id": SIGS}}
        raise AssertionError(path)


def receipt() -> dict[str, Any]:
    result = NATIVE["repository_receipt"](POLICY, dict(REQUEST))
    assert result is not None
    return dict(result)


def test_receipt_is_derived_only_for_an_approved_repository() -> None:
    assert receipt()["mode"] == "repository"
    other = {**REQUEST, "repository": "fixture-org/other"}
    assert NATIVE["repository_receipt"](POLICY, other) is None


def test_policy_permits_develop_only() -> None:
    with pytest.raises(ValueError):
        NATIVE["repository_receipt"](POLICY, {**REQUEST, "target": "main"})


@pytest.mark.parametrize(
    "change",
    [
        {"repository_id": 0},
        {"target": "main"},
        {"quality": {"workflow": ".github/workflows/x.yml", "workflow_blob": "e" * 40}},
        {"quality": {"workflow": WORKFLOW, "workflow_blob": "short"}},
        {"cla": {**ENTRY["cla"], "identities": []}},
        {
            "cla": {
                **ENTRY["cla"],
                "identities": [BOT, {**HUMAN, "emails": BOT["emails"]}],
            }
        },
        {"cla": {**ENTRY["cla"], "identities": [{**BOT, "emails": ["not-an-email"]}]}},
    ],
)
def test_rejects_incomplete_or_ambiguous_policy(change: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        NATIVE["validate_repository_policy"]({**ENTRY, **change})


def test_native_quality_passes_on_successful_pinned_run() -> None:
    proof = NATIVE["verify_native_quality"](Forge(), receipt())
    assert proof == {"run": 10, "workflow_blob": WORKFLOW_BLOB}


def test_newest_run_failure_overrides_older_success() -> None:
    forge = Forge()
    forge.runs.append(forge.run(11, "failure"))
    with pytest.raises(ValueError, match="did not succeed"):
        NATIVE["verify_native_quality"](forge, receipt())


@pytest.mark.parametrize("status", ["running", "waiting", "cancelled", "failure"])
def test_unfinished_or_failed_run_is_not_evidence(status: str) -> None:
    forge = Forge()
    forge.runs = [forge.run(10, status)]
    with pytest.raises(ValueError):
        NATIVE["verify_native_quality"](forge, receipt())


def test_missing_run_is_rejected() -> None:
    forge = Forge()
    forge.runs = [forge.run(10, "success", sha="9" * 40)]
    with pytest.raises(ValueError, match="No native quality run"):
        NATIVE["verify_native_quality"](forge, receipt())


@pytest.mark.parametrize("field", ["is_fork_pull_request", "need_approval"])
def test_fork_or_unapproved_runs_are_rejected(field: str) -> None:
    forge = Forge()
    forge.runs[0][field] = True
    with pytest.raises(ValueError):
        NATIVE["verify_native_quality"](forge, receipt())


@pytest.mark.parametrize("ref", [HEAD, BASE])
def test_changed_quality_workflow_is_rejected(ref: str) -> None:
    forge = Forge()
    forge.workflow[ref] = "9" * 40
    with pytest.raises(ValueError, match="workflow"):
        NATIVE["verify_native_quality"](forge, receipt())


def test_missing_base_workflow_requires_explicit_bootstrap_head() -> None:
    forge = Forge()
    del forge.workflow[BASE]
    with pytest.raises(ValueError, match="Base"):
        NATIVE["verify_native_quality"](forge, receipt())
    bootstrap = copy.deepcopy(receipt())
    bootstrap["policy"]["quality"]["bootstrap_heads"] = [HEAD]
    assert NATIVE["verify_native_quality"](forge, bootstrap)["run"] == 10


def test_bootstrap_never_excuses_a_head_without_the_workflow() -> None:
    forge = Forge()
    del forge.workflow[HEAD]
    bootstrap = copy.deepcopy(receipt())
    bootstrap["policy"]["quality"]["bootstrap_heads"] = [HEAD]
    with pytest.raises(ValueError, match="Head"):
        NATIVE["verify_native_quality"](forge, bootstrap)


def test_cla_passes_for_mapped_unassociated_automation_email() -> None:
    proof = NATIVE["verify_repository_cla"](Forge(), CLA, receipt())
    assert proof["result"] == "pass"
    assert proof["identities"] == ["fixture-bot"]


def test_cla_passes_for_forge_associated_signed_human() -> None:
    forge = Forge()
    forge.commits.append(
        forge.commit("7" * 40, {"id": 3, "login": "fixture-owner"}, "any@x.invalid")
    )
    proof = NATIVE["verify_repository_cla"](forge, CLA, receipt())
    assert proof["identities"] == ["fixture-bot", "fixture-human"]


def test_unknown_commit_email_fails_closed() -> None:
    forge = Forge()
    forge.commits.append(forge.commit("7" * 40, None, "stranger@example.invalid"))
    with pytest.raises(ValueError, match="not an approved CLA identity"):
        NATIVE["verify_repository_cla"](forge, CLA, receipt())


def test_mismatched_forge_association_fails_closed() -> None:
    forge = Forge()
    forge.commits.append(
        forge.commit("7" * 40, {"id": 3, "login": "someone-else"}, "owner@x.invalid")
    )
    with pytest.raises(ValueError):
        NATIVE["verify_repository_cla"](forge, CLA, receipt())


def test_identity_must_be_covered_by_allowlist_or_signature() -> None:
    uncovered = copy.deepcopy(receipt())
    uncovered["policy"]["cla"]["identities"][0]["upstream_login"] = "unsigned-bot"
    with pytest.raises(ValueError, match="not covered"):
        NATIVE["verify_repository_cla"](Forge(), CLA, uncovered)


def test_feature_cannot_change_cla_policy() -> None:
    forge = Forge()
    forge.cla_yml[HEAD] = CLA_YML + b"# widened\n"
    with pytest.raises(ValueError):
        NATIVE["verify_repository_cla"](forge, CLA, receipt())


def test_unapproved_submitter_is_rejected() -> None:
    forge = Forge()
    forge.user = {"id": 99, "login": "stranger"}
    with pytest.raises(ValueError, match="submitter"):
        NATIVE["verify_repository_cla"](forge, CLA, receipt())


def test_exact_receipt_prefers_legacy_and_falls_back_to_repository_policy() -> None:
    legacy = {**REQUEST, "cla": {}, "quality": {}}
    both = {"receipts": [legacy], "repositories": [ENTRY]}
    assert BROKER["exact_receipt"](both, dict(REQUEST), NATIVE) is legacy
    derived = BROKER["exact_receipt"](POLICY, dict(REQUEST), NATIVE)
    assert derived["mode"] == "repository"
    with pytest.raises(ValueError):
        BROKER["exact_receipt"](POLICY, dict(REQUEST))


def test_broker_reproves_evidence_then_merges_through_protected_gate() -> None:
    calls: list[str] = []
    merged = {"merge_commit": "8" * 40}

    def merge(*args: Any, verifier: str) -> dict[str, Any]:
        calls.append(f"merge:{verifier}:{args[1:]}")
        return merged

    class MergeForge(Forge):
        def request(
            self, method: str, path: str, payload: dict[str, Any] | None = None
        ) -> Any:
            if path == f"{ROOT}/git/commits/{'8' * 40}":
                return {"sha": "8" * 40, "parents": [{"sha": BASE}, {"sha": HEAD}]}
            return super().request(method, path, payload)

    pr_module = {
        "repository_path": lambda repo: f"/api/v1/repos/{repo}",
        "inspect": lambda *_: {
            "identity": "fixture-coordinator",
            "pr": {"merged": False},
        },
        "merge": merge,
        "SHA": NATIVE["SHA"],
    }
    policy = {
        **POLICY,
        "coordinator": {"username": "fixture-coordinator"},
        "verifier": {"username": "fixture-verifier"},
    }
    result = BROKER["integrate"](
        MergeForge(), pr_module, CLA, policy, dict(REQUEST), NATIVE
    )
    assert result["merged"] is True
    assert calls and calls[0].startswith("merge:fixture-verifier")


def test_broker_refuses_merge_when_native_quality_is_missing() -> None:
    forge = Forge()
    forge.runs = []
    pr_module = {
        "repository_path": lambda repo: f"/api/v1/repos/{repo}",
        "inspect": lambda *_: {"identity": "c", "pr": {"merged": False}},
        "merge": lambda *_, **__: pytest.fail("must not merge"),
        "SHA": NATIVE["SHA"],
    }
    policy = {**POLICY, "coordinator": {"username": "c"}, "verifier": {"username": "v"}}
    with pytest.raises(ValueError):
        BROKER["integrate"](forge, pr_module, CLA, policy, dict(REQUEST), NATIVE)


def test_verifier_publishes_both_statuses_from_live_native_proof() -> None:
    statuses: list[dict[str, Any]] = []

    class StatusForge(Forge):
        def request(
            self, method: str, path: str, payload: dict[str, Any] | None = None
        ) -> Any:
            if method == "POST":
                assert path == f"{ROOT}/statuses/{HEAD}" and payload is not None
                row = {
                    "context": payload["context"],
                    "status": payload["state"],
                    "creator": {"login": "fixture-verifier"},
                    "description": payload["description"],
                }
                statuses.append(row)
                return row
            if path == f"{ROOT}/branches/feat-068":
                return {"commit": {"id": HEAD}}
            return super().request(method, path, payload)

    def inspect(*_: Any) -> dict[str, Any]:
        return {
            "identity": "fixture-verifier",
            "pr": {
                "state": "open",
                "merged": False,
                "draft": False,
                "head": {"sha": HEAD, "repo_id": 1, "ref": "feat-068"},
                "base": {"sha": BASE, "repo_id": 1, "ref": "develop"},
            },
            "branch": {
                "name": "develop",
                "commit": {"id": BASE},
                "protected": True,
                "user_can_push": False,
                "user_can_merge": False,
                "enable_status_check": True,
                "status_check_contexts": ["local-quality", "local-cla"],
            },
            "status": {
                "sha": HEAD if statuses else "",
                "statuses": copy.deepcopy(statuses),
                "total_count": len(statuses),
            },
        }

    modules = {
        "pr": {
            "inspect": inspect,
            "repository_path": lambda repo: f"/api/v1/repos/{repo}",
        },
        "cla": CLA,
        "native": NATIVE,
    }
    result = VERIFIER["publish"](
        StatusForge(), modules, receipt(), "fixture-verifier", Path("/nonexistent")
    )
    assert result["result"] == "pass" and result["native_run"] == 10
    assert sorted(row["context"] for row in statuses) == ["local-cla", "local-quality"]
    assert all(row["description"] == f"verified base {BASE}" for row in statuses)
