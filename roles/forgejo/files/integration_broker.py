# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""One-request coordinator transport for an owner-approved integration.

Two approval forms exist. A per-PR receipt pins one exact integration. A
repository policy (integration_native.py) is approved once per repository and
proves native CI and CLA coverage live for each pull request. Exact receipts
always win when both match.
"""

import json
import os
import pwd
import runpy
import stat
import sys
from pathlib import Path
from typing import Any, Protocol, cast

MAX_REQUEST = 8192
KEYS = ("repository", "number", "source", "target", "head", "base")


class ForgejoClient(Protocol):
    """Native JSON boundary; responses are validated by the receipt checks."""

    def request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> Any: ...


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def load_policy(path: Path) -> dict[str, Any]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 0
            and not info.st_mode & 0o022
            and info.st_nlink == 1
            and info.st_size <= 65536,
            "Untrusted integration policy",
        )
        return cast(dict[str, Any], json.load(stream))


class Adapter:
    """Use the existing bounded loopback client with a service-owned credential."""

    def __init__(
        self, source: dict[str, Any], policy: dict[str, Any], identity: dict[str, Any]
    ) -> None:
        account = pwd.getpwuid(os.getuid())
        require(account.pw_name == identity["host_user"], "Wrong service account")
        directory = Path(account.pw_dir) / ".forgejo-agent"
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            require(
                info.st_uid == account.pw_uid and stat.S_IMODE(info.st_mode) == 0o700,
                "Untrusted service credential directory",
            )
            token = source["read_credential"](fd, account.pw_name, identity["username"])
        finally:
            os.close(fd)
        require(token is not None, "Service credential missing")
        self.client = source["Client"](policy["port"], "token " + token)

    def request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> Any:
        expected = {200} if method == "GET" else {200, 201, 204}
        _, result = self.client.request(method, path, expected, payload)
        return result


def exact_receipt(
    policy: dict[str, Any], request: Any, native: dict[str, Any] | None = None
) -> dict[str, Any]:
    require(
        isinstance(request, dict) and set(request) == set(KEYS),
        "Require exact merge request fields",
    )
    for key in KEYS:
        require(
            type(request[key]) is (int if key == "number" else str),
            "Invalid request field type",
        )
    matches = [
        receipt
        for receipt in policy.get("receipts", [])
        if all(
            type(receipt[key]) is type(request[key]) and receipt[key] == request[key]
            for key in KEYS
        )
    ]
    if not matches and native is not None:
        derived = native["repository_receipt"](policy, request)
        require(derived is not None, "No approved exact integration receipt")
        return cast(dict[str, Any], derived)
    require(len(matches) == 1, "No approved exact integration receipt")
    receipt = matches[0]
    require(receipt["target"] == "develop", "Pilot permits feature to develop only")
    return cast(dict[str, Any], receipt)


def integrate(  # noqa: PLR0913, PLR0917 - each module boundary is explicit
    client: ForgejoClient,
    pr_module: dict[str, Any],
    cla_module: dict[str, Any],
    policy: dict[str, Any],
    request: Any,
    native: dict[str, Any] | None = None,
) -> dict[str, Any]:
    receipt = exact_receipt(policy, request, native)
    path = pr_module["repository_path"](receipt["repository"])
    state = pr_module["inspect"](client, receipt["repository"], receipt["number"])
    require(
        state["identity"] == policy["coordinator"]["username"],
        "Unexpected coordinator identity",
    )
    if state["pr"]["merged"]:
        result = state["pr"]
        require(result["head"]["sha"] == receipt["head"], "Merged PR head differs")
        merge_commit = result["merge_commit_sha"]
    elif receipt.get("mode") == "repository":
        require(native is not None, "Repository policy support missing")
        native = cast(dict[str, Any], native)
        # Defense in depth: re-prove the live evidence the verifier relied on.
        native["verify_native_quality"](client, receipt)
        proof = native["verify_repository_cla"](client, cla_module, receipt)
        require(proof.get("result") == "pass", "CLA verification did not pass")
        result = pr_module["merge"](
            client,
            *(receipt[key] for key in KEYS),
            verifier=policy["verifier"]["username"],
        )
        merge_commit = result["merge_commit"]
    else:
        cla_receipt = receipt.get("cla")
        require(isinstance(cla_receipt, dict), "Missing exact CLA receipt")
        cla_receipt = cast(dict[str, Any], cla_receipt)
        require(
            all(
                cla_receipt.get(key) == receipt[key]
                for key in ("repository", "number", "head", "base")
            ),
            "CLA receipt does not match integration",
        )
        proof = cla_module["verify"](client, cla_receipt)
        require(proof.get("result") == "pass", "CLA verification did not pass")
        result = pr_module["merge"](
            client,
            *(receipt[key] for key in KEYS),
            verifier=policy["verifier"]["username"],
        )
        merge_commit = result["merge_commit"]
    require(
        pr_module["SHA"].fullmatch(merge_commit) is not None, "Invalid merge commit"
    )
    commit = client.request("GET", f"{path}/git/commits/{merge_commit}")
    require(
        commit["sha"] == merge_commit
        and [parent["sha"] for parent in commit["parents"]]
        == [receipt["base"], receipt["head"]],
        "Merge ancestry differs; inspect before retrying",
    )
    return {
        "merged": True,
        "merge_commit": merge_commit,
        **{key: receipt[key] for key in KEYS},
    }


def main() -> int:
    try:
        root = Path(__file__).resolve().parent
        policy = load_policy(root / "policy.json")
        source = runpy.run_path(str(root / "agent_access.py"))
        pr_module = runpy.run_path(str(root / "forgejo-pr"))
        cla_module = runpy.run_path(str(root / "integration_cla.py"))
        native = runpy.run_path(str(root / "integration_native.py"))
        line = sys.stdin.buffer.readline(MAX_REQUEST + 1)
        require(
            0 < len(line) <= MAX_REQUEST and line.endswith(b"\n"),
            "Invalid request length",
        )
        request = json.loads(line)
        exact_receipt(policy, request, native)
        client = Adapter(source, policy, policy["coordinator"])
        result = integrate(client, pr_module, cla_module, policy, request, native)
        print(json.dumps(result, sort_keys=True), flush=True)
        return 0
    except (ValueError, KeyError, TypeError, OSError):
        # Do not emit API response bodies, file contents or credential material.
        print(
            json.dumps(
                {
                    "merged": False,
                    "error": "Integration rejected or uncertain; inspect live PR",
                }
            ),
            flush=True,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
