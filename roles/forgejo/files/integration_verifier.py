# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Independent receipt verification; never execute contribution code here.

The approved policy and evidence must originate in a trusted, separate CI
execution boundary. This module does not establish that boundary, create a
quality receipt, or accept evidence from the feature writer.
"""

import hashlib
import json
import os
import re
import runpy
import stat
import sys
from pathlib import Path
from typing import Any, Protocol, cast

SHA256 = re.compile(r"[a-f0-9]{64}\Z")
SHA1 = re.compile(r"[a-f0-9]{40}\Z")
KEYS = ("repository", "number", "source", "target", "head", "base")
CONTEXTS = ("local-quality", "local-cla")
MAX_MANIFEST = 65536
MAX_LOG = 8 * 1024 * 1024

COLLECTION_PROFILE = "collection-reviewed-pr-quality"
COLLECTION_WORKFLOWS = frozenset(
    f".github/workflows/{name}.yml"
    for name in (
        "tests",
        "dependency-check",
        "format-check",
        "lint-check",
        "security-audit",
        "spellcheck",
        "typecheck",
    )
)
# Names are fixed by the independently reviewed execution profile.
# Checkout and tool setup must occur within the trusted execution boundary.
COLLECTION_STEPS = frozenset(
    {
        "source-and-dependencies",
        "python-install",
        "test",
        "molecule-contracts",
        "compose-runtime",
        "node-install",
        "node-test",
        "cloudflare-cli",
        "wrangler-cli",
        "desktop-commander-image",
        "dependency-check",
        "black-formatter-check",
        "ruff-lint-check",
        "toml-lint-check",
        "yaml-lint-check",
        "actionlint-check",
        "ansible-lint-check",
        "security",
        "spellcheck",
        "typecheck",
    }
)


class ForgejoClient(Protocol):
    """Native JSON boundary; responses are validated by the receipt checks."""

    def request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> Any: ...


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        require(key not in result, "Duplicate quality evidence key")
        result[key] = value
    return result


def read_evidence(path: Path, digest: str, maximum: int) -> bytes:
    """Require a bounded immutable owner-managed evidence file."""
    require(
        isinstance(digest, str) and SHA256.fullmatch(digest), "Invalid evidence digest"
    )
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 0
            and not info.st_mode & 0o022
            and info.st_nlink == 1
            and 0 < info.st_size <= maximum,
            "Untrusted quality evidence",
        )
        raw = stream.read(maximum + 1)
    require(
        len(raw) <= maximum and hashlib.sha256(raw).hexdigest() == digest,
        "Quality evidence digest mismatch",
    )
    return raw


def verify_tree(client: ForgejoClient, root: str, revision: str, expected: str) -> str:
    """Verify the actual Git tree object, not Forgejo's commit-SHA tree alias.

    The pinned API returns the requested commit ID as the top-level tree SHA.
    Reconstruct the canonical Git tree bytes from complete nonrecursive entries.
    Reject paginated, ambiguous or unrepresentable listings rather than guessing.
    """
    require(
        SHA1.fullmatch(revision) and SHA1.fullmatch(expected),
        "Invalid reviewed tree identity",
    )
    result = client.request("GET", f"{root}/git/trees/{revision}?recursive=false")
    entries = result["tree"]
    require(
        result["sha"] in (revision, expected)
        and result["truncated"] is False
        and type(result["page"]) is int
        and result["page"] == 1
        and isinstance(entries, list)
        and type(result["total_count"]) is int
        and result["total_count"] == len(entries),
        "Incomplete or unrelated live tree",
    )
    modes = {
        "040000": "tree",
        "100644": "blob",
        "100755": "blob",
        "120000": "blob",
        "160000": "commit",
    }
    seen = set()
    objects = []
    for entry in entries:
        name, mode, sha = entry["path"], entry["mode"], entry["sha"]
        require(
            isinstance(name, str)
            and name not in ("", ".", "..")
            and "/" not in name
            and "\0" not in name
            and name not in seen
            and mode in modes
            and entry["type"] == modes[mode]
            and isinstance(sha, str)
            and SHA1.fullmatch(sha),
            "Invalid or ambiguous live tree entry",
        )
        seen.add(name)
        encoded = name.encode("utf-8")
        key = encoded + (b"/" if mode == "040000" else b"")
        raw = (
            mode.lstrip("0").encode("ascii")
            + b" "
            + encoded
            + b"\0"
            + bytes.fromhex(sha)
        )
        objects.append((key, raw))
    tree = b"".join(raw for _, raw in sorted(objects))
    actual = hashlib.sha1(
        b"tree " + str(len(tree)).encode("ascii") + b"\0" + tree
    ).hexdigest()
    require(actual == expected, "Live quality tree differs from reviewed Git object")
    return actual


def verify_quality(
    client: ForgejoClient,
    cla_module: dict[str, Any],
    receipt: dict[str, Any],
    evidence_dir: Path,
) -> dict[str, Any]:
    """Validate the separately produced and owner-pinned exact quality result."""
    approved = receipt["quality"]
    manifest = json.loads(
        read_evidence(
            evidence_dir / "quality.json", approved["manifest_sha256"], MAX_MANIFEST
        ),
        object_pairs_hook=unique_object,
    )
    require(
        all(
            type(manifest[k]) is type(receipt[k]) and manifest[k] == receipt[k]
            for k in KEYS
        ),
        "Quality evidence does not match integration",
    )
    require(
        manifest["profile"] == approved["profile"]
        and manifest["runner"] == approved["runner"]
        and manifest["tree"] == approved["tree"]
        and manifest["result"] == "pass",
        "Quality execution profile or reviewed tree changed",
    )
    steps = manifest["steps"]
    expected = approved["required_steps"]
    if approved["profile"] == COLLECTION_PROFILE:
        workflows = approved.get("workflow_blobs")
        require(
            isinstance(workflows, dict)
            and set(workflows) == COLLECTION_WORKFLOWS
            and all(
                isinstance(blob, str) and SHA1.fullmatch(blob)
                for blob in workflows.values()
            )
            and manifest.get("workflow_blobs") == workflows
            and "workflow_blob" not in approved
            and "workflow_blob" not in manifest
            and isinstance(expected, list)
            and set(expected) == COLLECTION_STEPS,
            "Incomplete or mismatched collection quality profile",
        )
    else:
        require(
            "workflow_blobs" not in approved
            and "workflow_blobs" not in manifest
            and manifest["workflow_blob"] == approved["workflow_blob"],
            "Reviewed quality workflow changed",
        )
        workflows = {".github/workflows/quality.yml": approved["workflow_blob"]}
    require(
        isinstance(expected, list)
        and len(expected) > 0
        and len(set(expected)) == len(expected)
        and isinstance(steps, dict)
        and set(steps) == set(expected)
        and all(type(value) is int and value == 0 for value in steps.values()),
        "Required independent quality steps did not all pass",
    )
    require(
        manifest["log_sha256"] == approved["log_sha256"],
        "Quality log digest differs from approved evidence",
    )
    read_evidence(evidence_dir / "quality.log", approved["log_sha256"], MAX_LOG)
    root = "/api/v1/repos/" + receipt["repository"]
    commit = client.request("GET", f"{root}/git/commits/{receipt['head']}")
    require(commit["sha"] == receipt["head"], "Live quality commit differs")
    verify_tree(client, root, receipt["head"], approved["tree"])
    for revision in (receipt["head"], receipt["base"]):
        for path, expected_blob in sorted(workflows.items()):
            blob, _ = cla_module["content"](client, root, path, revision)
            require(blob == expected_blob, "Reviewed quality workflow changed")
    return cast(dict[str, Any], manifest)


def verify_live(
    client: ForgejoClient,
    pr_module: dict[str, Any],
    receipt: dict[str, Any],
    verifier: str,
) -> dict[str, Any]:
    state = pr_module["inspect"](client, receipt["repository"], receipt["number"])
    require(state["identity"] == verifier, "Unexpected independent verifier identity")
    pr, branch = state["pr"], state["branch"]
    require(
        pr["state"] == "open"
        and pr["merged"] is False
        and pr["draft"] is False
        and pr["head"]["sha"] == receipt["head"]
        and pr["base"]["sha"] == receipt["base"]
        and pr["base"]["ref"] == receipt["target"]
        and pr["base"]["repo_id"] == pr["head"]["repo_id"]
        and pr["head"]["ref"]
        in (receipt["source"], f"refs/pull/{receipt['number']}/head")
        and branch["name"] == receipt["target"]
        and branch["commit"]["id"] == receipt["base"]
        and branch["protected"] is True
        and branch["user_can_push"] is False
        and branch["user_can_merge"] is False
        and branch["enable_status_check"] is True
        and set(branch["status_check_contexts"]) == set(CONTEXTS),
        "Verifier requires exact protected PR without integration authority",
    )
    root = pr_module["repository_path"](receipt["repository"])
    source = client.request("GET", f"{root}/branches/{receipt['source']}")
    require(source["commit"]["id"] == receipt["head"], "Source branch changed")
    return cast(dict[str, Any], state)


def require_status_revision(
    state: dict[str, Any], head: str, *, allow_empty: bool = False
) -> None:
    """Forgejo may omit the SHA in the empty combined-status response.

    Only an explicitly empty response on the independently checked live
    head is eligible for first publication. Never treat an empty response
    as successful evidence or accept a different nonempty revision.
    """
    status = state["status"]
    empty = (
        status["sha"] == ""
        and type(status["total_count"]) is int
        and status["total_count"] == 0
        and status["statuses"] in (None, [])
    )
    require(
        status["sha"] == head or (allow_empty and empty),
        "Unexpected status revision",
    )


def check_statuses(state: dict[str, Any], verifier: str, base: str) -> set[str]:
    """Reject forged, failed, stale or duplicate statuses; do not overwrite them."""
    status = state["status"]
    checks = status.get("statuses") or []
    require(status["total_count"] == len(checks), "Incomplete status response")
    present = set()
    for check in checks:
        context = check["context"]
        if context not in CONTEXTS:
            continue
        require(
            context not in present
            and check["status"] == "success"
            and (check.get("creator") or {}).get("login") == verifier
            and check["description"] == f"verified base {base}",
            "Existing required status is untrusted or ambiguous",
        )
        present.add(context)
    return present


def publish(
    client: ForgejoClient,
    modules: dict[str, dict[str, Any]],
    receipt: dict[str, Any],
    verifier: str,
    evidence_dir: Path,
) -> dict[str, Any]:
    """Publish only after exact independent quality and CLA proof both pass."""
    pr_module, cla_module = modules["pr"], modules["cla"]
    state = verify_live(client, pr_module, receipt, verifier)
    require_status_revision(state, receipt["head"], allow_empty=True)
    check_statuses(state, verifier, receipt["base"])
    if receipt.get("mode") == "repository":
        native = modules["native"]
        cla = native["verify_repository_cla"](client, cla_module, receipt)
        require(cla["result"] == "pass", "CLA did not pass")
        proof = native["verify_native_quality"](client, receipt)
        evidence = {"native_run": proof["run"], "workflow_blob": proof["workflow_blob"]}
    else:
        cla_receipt = receipt["cla"]
        require(
            all(
                cla_receipt.get(k) == receipt[k]
                for k in ("repository", "number", "head", "base")
            ),
            "CLA receipt does not match integration",
        )
        require(
            cla_module["verify"](client, cla_receipt)["result"] == "pass",
            "CLA did not pass",
        )
        quality = verify_quality(client, cla_module, receipt, evidence_dir)
        evidence = {
            "quality_manifest_sha256": receipt["quality"]["manifest_sha256"],
            "quality_log_sha256": quality["log_sha256"],
        }
    root = pr_module["repository_path"](receipt["repository"])
    for context in CONTEXTS:
        # Revalidate on every write; repeat invocations are read-only if accepted.
        state = verify_live(client, pr_module, receipt, verifier)
        require_status_revision(state, receipt["head"], allow_empty=True)
        if context not in check_statuses(state, verifier, receipt["base"]):
            result = client.request(
                "POST",
                f"{root}/statuses/{receipt['head']}",
                {
                    "context": context,
                    "state": "success",
                    "description": f"verified base {receipt['base']}",
                },
            )
            require(
                result["context"] == context
                and result["status"] == "success"
                and result["creator"]["login"] == verifier
                and result["description"] == f"verified base {receipt['base']}",
                "Status creation uncertain; inspect before retrying",
            )
    state = verify_live(client, pr_module, receipt, verifier)
    require_status_revision(state, receipt["head"])
    require(
        check_statuses(state, verifier, receipt["base"]) == set(CONTEXTS),
        "Required independent statuses not accepted",
    )
    return {
        "result": "pass",
        **{key: receipt[key] for key in KEYS},
        **evidence,
        "verifier": verifier,
    }


def approved_evidence_directory(root: Path, receipt: dict[str, Any]) -> Path:
    """The client never controls an evidence path."""
    head = receipt["head"]
    require(
        isinstance(head, str) and re.fullmatch(r"[a-f0-9]{40}", head), "Invalid head"
    )
    parent = root / "evidence"
    directory = parent / cast(str, head)
    for path in (root, parent, directory):
        info = path.lstat()
        require(
            stat.S_ISDIR(info.st_mode)
            and info.st_uid == 0
            and not info.st_mode & 0o022,
            "Untrusted evidence directory",
        )
    return directory


def main() -> int:
    try:
        root = Path(__file__).resolve().parent
        broker = runpy.run_path(str(root / "integration_broker.py"))
        policy = broker["load_policy"](root / "policy.json")
        line = sys.stdin.buffer.readline(broker["MAX_REQUEST"] + 1)
        require(
            0 < len(line) <= broker["MAX_REQUEST"] and line.endswith(b"\n"),
            "Invalid verifier request length",
        )
        request = json.loads(line, object_pairs_hook=unique_object)
        native = runpy.run_path(str(root / "integration_native.py"))
        receipt = broker["exact_receipt"](policy, request, native)
        evidence = (
            root
            if receipt.get("mode") == "repository"
            else approved_evidence_directory(root, receipt)
        )
        source = runpy.run_path(str(root / "agent_access.py"))
        modules = {
            "pr": runpy.run_path(str(root / "forgejo-pr")),
            "cla": runpy.run_path(str(root / "integration_cla.py")),
            "native": native,
        }
        identity = policy["verifier"]
        require(
            identity["host_user"] != policy["coordinator"]["host_user"]
            and identity["username"] != policy["coordinator"]["username"],
            "Require separate verifier and coordinator",
        )
        client = broker["Adapter"](source, policy, identity)
        result = publish(client, modules, receipt, identity["username"], evidence)
        print(json.dumps(result, sort_keys=True), flush=True)
        return 0
    except (ValueError, KeyError, TypeError, OSError):
        print(
            json.dumps(
                {"result": "rejected", "error": "Verification rejected or uncertain"}
            ),
            flush=True,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
