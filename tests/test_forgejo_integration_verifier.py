# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Independent quality and CLA status publication contract; no live writes."""

import copy
import hashlib
import json
import runpy
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

ROLE = Path(__file__).resolve().parents[1] / "roles" / "forgejo" / "files"
VERIFIER = runpy.run_path(str(ROLE / "integration_verifier.py"))
PR = runpy.run_path(str(ROLE / "forgejo-pr"))
ROOT = "/api/v1/repos/fixture-org/fixture-repo"
IDENTITY = "fixture-verifier"
REQUEST: dict[str, Any] = {
    "repository": "fixture-org/fixture-repo",
    "number": 1,
    "source": "feat-001",
    "target": "develop",
    "head": "a" * 40,
    "base": "b" * 40,
}
LOG = b"synthetic unit fixture, not runtime acceptance"
DIGEST = hashlib.sha256(LOG).hexdigest()
TREE_ENTRY = {"path": "README.md", "mode": "100644", "type": "blob", "sha": "c" * 40}
TREE_RAW = b"100644 README.md\0" + bytes.fromhex(TREE_ENTRY["sha"])
TREE_SHA = hashlib.sha1(
    b"tree " + str(len(TREE_RAW)).encode() + b"\0" + TREE_RAW
).hexdigest()
MANIFEST: dict[str, Any] = {
    **REQUEST,
    "profile": "fixture-quality",
    "runner": "fixture-independent-runner",
    "tree": TREE_SHA,
    "workflow_blob": "d" * 40,
    "result": "pass",
    "steps": {"build": 0, "test": 0},
    "log_sha256": DIGEST,
}
RECEIPT: dict[str, Any] = {
    **REQUEST,
    "cla": {**REQUEST, "automation_mapping_approved": True},
    "quality": {
        "profile": MANIFEST["profile"],
        "runner": MANIFEST["runner"],
        "tree": MANIFEST["tree"],
        "workflow_blob": MANIFEST["workflow_blob"],
        "required_steps": ["build", "test"],
        "manifest_sha256": "e" * 64,
        "log_sha256": DIGEST,
    },
}


class Fixture:
    def __init__(self) -> None:
        self.writes: list[dict[str, Any]] = []
        self.statuses: list[dict[str, Any]] = []
        self.empty_status_sha = REQUEST["head"]
        self.tree_entry = copy.deepcopy(TREE_ENTRY)
        self.tree_alias = REQUEST["head"]
        self.state: dict[str, Any] = {
            "identity": IDENTITY,
            "pr": {
                "state": "open",
                "draft": False,
                "merged": False,
                "head": {
                    "sha": REQUEST["head"],
                    "repo_id": 1,
                    "ref": REQUEST["source"],
                },
                "base": {
                    "sha": REQUEST["base"],
                    "repo_id": 1,
                    "ref": REQUEST["target"],
                },
            },
            "branch": {
                "name": REQUEST["target"],
                "commit": {"id": REQUEST["base"]},
                "protected": True,
                "user_can_push": False,
                "user_can_merge": False,
                "enable_status_check": True,
                "status_check_contexts": ["local-quality", "local-cla"],
            },
        }

    def inspect(self, *_args: object) -> dict[str, Any]:
        return {
            **copy.deepcopy(self.state),
            "status": {
                "sha": REQUEST["head"] if self.statuses else self.empty_status_sha,
                "statuses": copy.deepcopy(self.statuses),
                "total_count": len(self.statuses),
            },
        }

    def request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> Any:
        if method == "GET":
            if path == f"{ROOT}/branches/{REQUEST['source']}":
                return {"commit": {"id": REQUEST["head"]}}
            if path == f"{ROOT}/git/commits/{REQUEST['head']}":
                return {
                    "sha": REQUEST["head"],
                    "commit": {"tree": {"sha": self.tree_alias}},
                }
            if path == f"{ROOT}/git/trees/{REQUEST['head']}?recursive=false":
                return {
                    "sha": self.tree_alias,
                    "truncated": False,
                    "page": 1,
                    "total_count": 1,
                    "tree": [self.tree_entry],
                }
        assert method == "POST"
        assert path == f"{ROOT}/statuses/{REQUEST['head']}"
        assert payload is not None
        self.writes.append(payload.copy())
        result = {
            "context": payload["context"],
            "status": payload["state"],
            "creator": {"login": IDENTITY},
            "description": payload["description"],
        }
        self.statuses.append(result)
        return result


def setup(
    monkeypatch: pytest.MonkeyPatch, manifest: dict[str, Any] | None = None
) -> tuple[Fixture, dict[str, Any], dict[str, Mock]]:
    api = Fixture()
    pr = {**PR, "inspect": api.inspect}
    cla = {
        "verify": Mock(return_value={"result": "pass"}),
        "content": Mock(return_value=(MANIFEST["workflow_blob"], b"")),
    }
    data = copy.deepcopy(MANIFEST if manifest is None else manifest)

    def evidence(path: Path, digest: str, _maximum: int) -> bytes:
        if path.name == "quality.json":
            assert digest == RECEIPT["quality"]["manifest_sha256"]
            return json.dumps(data).encode()
        assert path.name == "quality.log" and digest == DIGEST
        return LOG

    monkeypatch.setitem(
        VERIFIER["verify_quality"].__globals__, "read_evidence", evidence
    )
    return api, pr, cla


def test_both_checks_and_repeat_convergence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    api, pr, cla = setup(monkeypatch)
    result = VERIFIER["publish"](
        api, {"pr": pr, "cla": cla}, RECEIPT, IDENTITY, tmp_path
    )
    assert result["result"] == "pass"
    assert result["quality_log_sha256"] == DIGEST
    assert [write["context"] for write in api.writes] == ["local-quality", "local-cla"]
    assert (
        VERIFIER["publish"](api, {"pr": pr, "cla": cla}, RECEIPT, IDENTITY, tmp_path)
        == result
    )
    assert len(api.writes) == 2


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("head", "f" * 40),
        ("base", "f" * 40),
        ("number", True),
        ("profile", "other-profile"),
        ("runner", "feature-writer"),
        ("tree", "f" * 40),
        ("workflow_blob", "f" * 40),
        ("result", "failed"),
        ("steps", {"build": 0}),
        ("steps", {"build": 0, "test": 1}),
        ("steps", {"build": 0, "test": False}),
        ("log_sha256", "f" * 64),
    ],
)
def test_quality_mismatch_never_publishes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, field: str, value: Any
) -> None:
    api, pr, cla = setup(monkeypatch, {**MANIFEST, field: value})
    with pytest.raises(ValueError):
        VERIFIER["publish"](api, {"pr": pr, "cla": cla}, RECEIPT, IDENTITY, tmp_path)
    assert not api.writes


def test_live_tree_drift_never_publishes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    api, pr, cla = setup(monkeypatch)
    api.tree_entry["sha"] = "f" * 40
    with pytest.raises(ValueError, match="Live quality"):
        VERIFIER["publish"](api, {"pr": pr, "cla": cla}, RECEIPT, IDENTITY, tmp_path)
    assert not api.writes


def test_cla_failure_never_publishes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    api, pr, cla = setup(monkeypatch)
    cla["verify"].side_effect = ValueError("Unassociated author")
    with pytest.raises(ValueError, match="Unassociated"):
        VERIFIER["publish"](api, {"pr": pr, "cla": cla}, RECEIPT, IDENTITY, tmp_path)
    assert not api.writes


def test_forged_status_never_overwritten(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    api, pr, cla = setup(monkeypatch)
    api.statuses.append(
        {
            "context": "local-quality",
            "status": "success",
            "creator": {"login": "feature-writer"},
            "description": f"verified base {REQUEST['base']}",
        }
    )
    with pytest.raises(ValueError, match="untrusted"):
        VERIFIER["publish"](api, {"pr": pr, "cla": cla}, RECEIPT, IDENTITY, tmp_path)
    assert not api.writes


@pytest.mark.parametrize("permission", ["user_can_push", "user_can_merge"])
def test_verifier_has_no_integration_authority(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, permission: str
) -> None:
    api, pr, cla = setup(monkeypatch)
    api.state["branch"][permission] = True
    with pytest.raises(ValueError, match="without integration authority"):
        VERIFIER["publish"](api, {"pr": pr, "cla": cla}, RECEIPT, IDENTITY, tmp_path)
    assert not api.writes


def test_untrusted_file_rejected(tmp_path: Path) -> None:
    path = tmp_path / "quality.json"
    path.write_bytes(LOG)
    path.chmod(0o666)
    with pytest.raises(ValueError, match="Untrusted"):
        VERIFIER["read_evidence"](path, DIGEST, 1024)


def test_duplicate_manifest_keys_rejected() -> None:
    with pytest.raises(ValueError, match="Duplicate"):
        json.loads(
            '{"result":"failed","result":"pass"}',
            object_pairs_hook=VERIFIER["unique_object"],
        )


def test_live_base_branch_drift_never_publishes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    api, pr, cla = setup(monkeypatch)
    api.state["branch"]["commit"]["id"] = "f" * 40
    with pytest.raises(ValueError, match="exact protected PR"):
        VERIFIER["publish"](api, {"pr": pr, "cla": cla}, RECEIPT, IDENTITY, tmp_path)
    assert not api.writes


def test_empty_native_combined_status_can_bootstrap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    api, pr, cla = setup(monkeypatch)
    api.empty_status_sha = ""
    result = VERIFIER["publish"](
        api, {"pr": pr, "cla": cla}, RECEIPT, IDENTITY, tmp_path
    )
    assert result["result"] == "pass"
    assert len(api.writes) == 2


def test_wrong_nonempty_status_revision_never_bootstraps(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    api, pr, cla = setup(monkeypatch)
    api.empty_status_sha = "f" * 40
    with pytest.raises(ValueError, match="Unexpected status revision"):
        VERIFIER["publish"](api, {"pr": pr, "cla": cla}, RECEIPT, IDENTITY, tmp_path)
    assert not api.writes


@pytest.mark.parametrize(
    "status",
    [
        {"sha": "", "total_count": 1, "statuses": []},
        {"sha": "", "total_count": 0, "statuses": [{"context": "local-quality"}]},
        {"sha": "", "total_count": False, "statuses": []},
        {"sha": None, "total_count": 0, "statuses": []},
        {"sha": "f" * 40, "total_count": 0, "statuses": []},
    ],
)
def test_malformed_or_nonempty_unbound_status_rejected(status: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="Unexpected status revision"):
        VERIFIER["require_status_revision"](
            {"status": status}, REQUEST["head"], allow_empty=True
        )


def test_empty_response_never_establishes_final_success() -> None:
    with pytest.raises(ValueError, match="Unexpected status revision"):
        VERIFIER["require_status_revision"](
            {"status": {"sha": "", "total_count": 0, "statuses": None}},
            REQUEST["head"],
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("truncated", True),
        ("page", 2),
        ("page", True),
        ("total_count", 2),
        ("total_count", True),
        ("sha", "f" * 40),
        ("tree", [TREE_ENTRY, TREE_ENTRY]),
    ],
)
def test_incomplete_or_unrelated_tree_rejected(field: str, value: Any) -> None:
    reply = {
        "sha": REQUEST["head"],
        "truncated": False,
        "page": 1,
        "total_count": 1,
        "tree": [TREE_ENTRY],
    }
    reply[field] = value
    client = Mock()
    client.request.return_value = reply
    with pytest.raises(ValueError):
        VERIFIER["verify_tree"](client, ROOT, REQUEST["head"], TREE_SHA)


@pytest.mark.parametrize(
    "field,value",
    [
        ("path", "a/b"),
        ("path", ".."),
        ("path", ""),
        ("path", "a\0b"),
        ("mode", "100600"),
        ("type", "tree"),
        ("sha", "not-a-hash"),
    ],
)
def test_invalid_tree_entry_rejected(field: str, value: Any) -> None:
    client = Mock()
    client.request.return_value = {
        "sha": REQUEST["head"],
        "truncated": False,
        "page": 1,
        "total_count": 1,
        "tree": [{**TREE_ENTRY, field: value}],
    }
    with pytest.raises(ValueError):
        VERIFIER["verify_tree"](client, ROOT, REQUEST["head"], TREE_SHA)


def test_tree_uses_git_order_and_directory_mode(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "name").mkdir()
    (tmp_path / "name" / "child").write_text("fixture child")
    (tmp_path / "name.txt").write_text("fixture peer")
    (tmp_path / "tool").write_text("fixture executable")
    (tmp_path / "tool").chmod(0o755)
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    expected = subprocess.check_output(
        ["git", "-C", str(tmp_path), "write-tree"], text=True
    ).strip()
    listing = subprocess.check_output(
        ["git", "-C", str(tmp_path), "ls-tree", expected], text=True
    )
    entries = []
    for line in listing.splitlines():
        prefix, name = line.split("\t")
        mode, kind, sha = prefix.split()
        entries.append({"path": name, "mode": mode, "type": kind, "sha": sha})
    client = Mock()
    client.request.return_value = {
        "sha": REQUEST["head"],
        "truncated": False,
        "page": 1,
        "total_count": len(entries),
        "tree": list(reversed(entries)),
    }
    assert VERIFIER["verify_tree"](client, ROOT, REQUEST["head"], expected) == expected


def collection_fixture() -> tuple[dict[str, Any], dict[str, Any]]:
    manifest = copy.deepcopy(MANIFEST)
    receipt = copy.deepcopy(RECEIPT)
    workflows = {
        path: hashlib.sha1(path.encode(), usedforsecurity=False).hexdigest()
        for path in VERIFIER["COLLECTION_WORKFLOWS"]
    }
    steps = sorted(VERIFIER["COLLECTION_STEPS"])
    manifest.pop("workflow_blob")
    receipt["quality"].pop("workflow_blob")
    manifest.update(
        profile=VERIFIER["COLLECTION_PROFILE"],
        workflow_blobs=workflows,
        steps=dict.fromkeys(steps, 0),
    )
    receipt["quality"].update(
        profile=manifest["profile"],
        workflow_blobs=copy.deepcopy(workflows),
        required_steps=steps,
    )
    return manifest, receipt


def test_collection_verifies_every_workflow_at_both_revisions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    manifest, receipt = collection_fixture()
    api, pr, cla = setup(monkeypatch, manifest)
    cla["content"].side_effect = lambda _client, _root, path, _ref: (
        manifest["workflow_blobs"][path],
        b"",
    )
    assert (
        VERIFIER["publish"](api, {"pr": pr, "cla": cla}, receipt, IDENTITY, tmp_path)[
            "result"
        ]
        == "pass"
    )
    assert len(cla["content"].call_args_list) == 14
    assert {call.args[2:] for call in cla["content"].call_args_list} == {
        (path, ref)
        for path in manifest["workflow_blobs"]
        for ref in (REQUEST["head"], REQUEST["base"])
    }
    assert len(api.writes) == 2


@pytest.mark.parametrize(
    "tamper",
    [
        "omitted-workflow",
        "extra-workflow",
        "omitted-step",
        "failed-step",
        "wrong-blob",
        "legacy-blob",
        "live-workflow-drift",
    ],
)
def test_collection_rejects_incomplete_or_drifted_quality(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tamper: str
) -> None:
    manifest, receipt = collection_fixture()
    path = ".github/workflows/tests.yml"
    if tamper == "omitted-workflow":
        manifest["workflow_blobs"].pop(path)
        receipt["quality"]["workflow_blobs"].pop(path)
    elif tamper == "extra-workflow":
        manifest["workflow_blobs"]["unreviewed.yml"] = "a" * 40
        receipt["quality"]["workflow_blobs"]["unreviewed.yml"] = "a" * 40
    elif tamper == "omitted-step":
        manifest["steps"].pop("security")
        receipt["quality"]["required_steps"].remove("security")
    elif tamper == "failed-step":
        manifest["steps"]["security"] = 1
    elif tamper == "wrong-blob":
        manifest["workflow_blobs"][path] = "a" * 40
    elif tamper == "legacy-blob":
        manifest["workflow_blob"] = "d" * 40
    api, pr, cla = setup(monkeypatch, manifest)
    cla["content"].side_effect = lambda _client, _root, workflow, ref: (
        (
            "f" * 40
            if tamper == "live-workflow-drift"
            and workflow == path
            and ref == REQUEST["base"]
            else manifest["workflow_blobs"][workflow]
        ),
        b"",
    )
    with pytest.raises(ValueError):
        VERIFIER["publish"](api, {"pr": pr, "cla": cla}, receipt, IDENTITY, tmp_path)
    assert not api.writes
