# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Local Forgejo client shared by the role's programs (Pages, the Flatpak mirror, the integration pipeline), and the
integration identity and branch-policy operations. The agent setup moved to cookscodeinc.ai.forgejo_agent_access."""

import base64
import http.client
import json
import os
import pwd
import re
import stat
import sys
from typing import Any
from urllib.parse import quote

NAME = re.compile(r"[A-Za-z0-9_.-]{1,100}\Z")
TOKEN = re.compile(r"[a-f0-9]{40}\Z")


def require(value: bool, message: str) -> None:
    if not value:
        raise ValueError(message)


class Client:
    """Bounded local-only authenticated requests, without redirects or logging."""

    def __init__(self, port: int, auth: str) -> None:
        require(1024 <= port <= 65535, "Invalid loopback port")
        self.port = port
        self.auth = auth

    @classmethod
    def basic(cls, port: int, username: str, password: str) -> "Client":
        return cls(
            port,
            "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode(),
        )

    def request(
        self,
        method: str,
        path: str,
        expected: set[int],
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, Any]:
        require(
            path.startswith("/api/v1/") and "\r" not in path and "\n" not in path,
            "Invalid API path",
        )
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            conn.request(
                method,
                path,
                body=None if payload is None else json.dumps(payload),
                headers={
                    "Authorization": self.auth,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "Connection": "close",
                },
            )
            response = conn.getresponse()
            raw = response.read(262145)
            require(
                response.status in expected and len(raw) <= 262144,
                "Unexpected local API response",
            )
            return response.status, json.loads(raw) if raw else None
        finally:
            conn.close()


def validate_name(name: str) -> str:
    require(
        isinstance(name, str)
        and NAME.fullmatch(name) is not None
        and name not in (".", "..")
        and not name.endswith(".git"),
        "Invalid local identity or repository",
    )
    return name


def read_credential(fd: int, user: str, username: str) -> str | None:
    try:
        handle = os.open(
            "credentials.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd
        )
    except FileNotFoundError:
        return None
    with os.fdopen(handle, "rb") as stream:
        info = os.fstat(stream.fileno())
        account = pwd.getpwnam(user)
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == account.pw_uid
            and info.st_gid == account.pw_gid
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_size <= 4096,
            "Unexpected credential file",
        )
        data = json.load(stream)
    require(
        isinstance(data, dict)
        and data.get("username") == username
        and isinstance(data.get("token"), str)
        and TOKEN.fullmatch(data["token"]) is not None,
        "Unexpected credential identity",
    )
    return str(data["token"])


INTEGRATION_CHECKS = ["local-quality", "local-cla"]


def desired_protection(branch: str, signer: str, coordinator: str) -> dict[str, Any]:
    common = {
        "rule_name": branch,
        "apply_to_admins": True,
        "enable_push_whitelist": False,
        "enable_merge_whitelist": True,
        "merge_whitelist_usernames": [coordinator],
        "merge_whitelist_teams": [],
        "enable_status_check": True,
        "status_check_contexts": INTEGRATION_CHECKS,
        "block_on_outdated_branch": True,
        "block_on_rejected_reviews": True,
        "block_on_official_review_requests": True,
        "required_approvals": 0,
        "enable_push": False,
    }
    if branch == "cla-signatures":
        return {
            **common,
            "enable_push": True,
            "enable_push_whitelist": True,
            "push_whitelist_usernames": [signer],
            "merge_whitelist_usernames": [signer],
            "push_whitelist_teams": [],
            "push_whitelist_deploy_keys": False,
            "enable_status_check": False,
            "status_check_contexts": [],
            "block_on_outdated_branch": False,
        }
    return common


def policy_matches(actual: dict[str, Any], expected: dict[str, Any]) -> bool:
    return all(
        (
            sorted(actual.get(key) or []) == sorted(value)
            if isinstance(value, list)
            else actual.get(key) == value
        )
        for key, value in expected.items()
    )


def integration_policy(data: dict[str, Any], admin: Client) -> int:
    """Create missing exact rules only; never overwrite an existing rule."""
    require(data.get("integration_approved") is True, "Approval required")
    _, identity = admin.request("GET", "/api/v1/user", {200})
    require(
        identity["login"] == data["admin_username"] and identity["is_admin"] is True,
        "Expected owner administrator",
    )
    repositories = data["integration_repositories"]
    require(
        isinstance(repositories, list) and 0 < len(repositories) <= 100,
        "Invalid integration repository scope",
    )
    plans = []
    seen = set()
    # Preflight the complete selection before mutating anything.
    for row in repositories:
        namespace = validate_name(row["namespace"])
        name = validate_name(row["repository"])
        signer = validate_name(row["signature_writer"])
        coordinator = validate_name(row["coordinator"])
        require(
            len({signer, coordinator, data["admin_username"], data["username"]}) == 4,
            "Separate local feature writer, coordinator and signature writer required",
        )
        require((namespace, name) not in seen, "Duplicate repository")
        seen.add((namespace, name))
        path = f"/api/v1/repos/{namespace}/{name}"
        _, repo = admin.request("GET", path, {200})
        require(
            repo["full_name"] == f"{namespace}/{name}" and repo["private"] is True,
            "Unexpected private repository",
        )
        _, writer = admin.request("GET", f"/api/v1/users/{signer}", {200})
        require(
            writer["login"] == signer and writer.get("is_admin") is False,
            "Unexpected signature writer",
        )
        _, integration_user = admin.request(
            "GET", f"/api/v1/users/{coordinator}", {200}
        )
        require(
            integration_user["login"] == coordinator
            and integration_user.get("is_admin") is False,
            "Unexpected integration identity",
        )
        for name_ in (signer, coordinator):
            _, permission = admin.request(
                "GET", f"{path}/collaborators/{name_}/permission", {200}
            )
            require(
                permission.get("permission") == "write",
                "Require scoped non-admin writer",
            )
        _, rules = admin.request("GET", path + "/branch_protections", {200})
        require(isinstance(rules, list), "Unexpected protection response")
        # An overlapping wildcard rule needs explicit review, not replacement.
        require(
            all(r["rule_name"] in ("main", "develop", "cla-signatures") for r in rules),
            "Existing custom rule requires review",
        )
        for branch in ("main", "develop", "cla-signatures"):
            _, existing_branch = admin.request(
                "GET", path + "/branches/" + branch, {200}
            )
            require(existing_branch["name"] == branch, "Required branch missing")
            expected = desired_protection(branch, signer, coordinator)
            matches = [r for r in rules if r["rule_name"] == branch]
            require(len(matches) <= 1, "Duplicate protection rule")
            if matches:
                require(
                    policy_matches(matches[0], expected),
                    "Existing rule requires review",
                )
            else:
                require(
                    existing_branch.get("protected") is False, "Overlapping protection"
                )
                plans.append((path, expected))
    changed = 0
    for path, expected in plans:
        _, actual = admin.request("POST", path + "/branch_protections", {201}, expected)
        require(policy_matches(actual, expected), "Created protection mismatch")
        changed += 1
    return changed


def exact_email_search(admin: Client, address: str) -> list[dict[str, Any]]:
    _, matches = admin.request(
        "GET",
        f"/api/v1/admin/emails/search?q={quote(address, safe='')}&page=1&limit=100",
        {200},
    )
    require(isinstance(matches, list) and len(matches) < 100, "Incomplete email search")
    return [row for row in matches if row["email"].casefold() == address.casefold()]


def identity_snapshot(
    data: dict[str, Any], admin: Client
) -> tuple[dict[str, Any], dict[str, bool], dict[str, str]]:
    """Read only the exact existing account, email associations and declared access."""
    username = validate_name(data["username"])
    _, user = admin.request("GET", f"/api/v1/users/{username}", {200})
    fields = (
        "id",
        "login",
        "login_name",
        "source_id",
        "active",
        "is_admin",
        "restricted",
        "prohibit_login",
        "visibility",
    )
    account = {key: user[key] for key in fields}
    require(
        account["id"] == data["user_id"]
        and account["login"] == username
        and account["is_admin"] is False
        and account["restricted"] is True
        and account["active"] is True
        and account["prohibit_login"] is False
        and account["source_id"] == 0,
        "Unexpected existing restricted automation account",
    )
    _, records = admin.request("GET", f"/api/v1/admin/users/{username}/emails", {200})
    require(isinstance(records, list), "Invalid account email response")
    emails = {}
    for row in records:
        address = row["email"]
        require(
            isinstance(address, str)
            and address.casefold() not in emails
            and row["user_id"] in (0, data["user_id"])
            and row["username"] in ("", username)
            and type(row["verified"]) is bool,
            "Unexpected existing email association",
        )
        # Forgejo 15's per-account endpoint may omit owner metadata (0/"").
        # Independently corroborate the address against the global admin search.
        matches = exact_email_search(admin, address)
        require(
            len(matches) == 1
            and matches[0]["user_id"] == data["user_id"]
            and matches[0]["username"] == username
            and matches[0]["verified"] is row["verified"],
            "Global verified email ownership does not match",
        )
        emails[address.casefold()] = row["verified"]
    scope = data["repositories"]
    require(
        isinstance(scope, list) and 0 < len(scope) <= 100, "Invalid repository scope"
    )
    pairs = [
        (validate_name(row["namespace"]), validate_name(row["repository"]))
        for row in scope
    ]
    require(len(set(pairs)) == len(pairs), "Duplicate repository scope")
    permissions = {}
    for namespace, name in pairs:
        repository = f"{namespace}/{name}"
        _, repo = admin.request("GET", f"/api/v1/repos/{repository}", {200})
        require(
            repo["private"] is True and repo["full_name"] == repository,
            "Unexpected repository",
        )
        _, access = admin.request(
            "GET",
            f"/api/v1/repos/{repository}/collaborators/{username}/permission",
            {200},
        )
        require(
            access["permission"] == "write",
            "Unexpected existing automation permissions",
        )
        permissions[repository] = access["permission"]
    return account, emails, permissions


def reconcile_identity(data: dict[str, Any], admin: Client) -> bool:
    """Candidate email-only reconciliation; requires native runtime acceptance before use."""
    require(data.get("identity_approved") is True, "Exact identity approval required")
    username = validate_name(data["username"])
    owner = validate_name(data["admin_username"])
    require(username != owner, "Separate owner and automation required")
    require(type(data["user_id"]) is int and data["user_id"] > 0, "Invalid account ID")
    old, canonical = data["expected_email"], data["canonical_email"]
    for address in (old, canonical):
        require(
            isinstance(address, str)
            and len(address) <= 254
            and re.fullmatch(r"[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+", address) is not None,
            "Invalid approved email",
        )
    require(old.casefold() != canonical.casefold(), "Require distinct approved emails")
    _, identity = admin.request("GET", "/api/v1/user", {200})
    require(
        identity["login"] == owner and identity["is_admin"] is True,
        "Expected owner administrator",
    )
    account, emails, permissions = identity_snapshot(data, admin)
    require(emails.get(old.casefold()) is True, "Prior verified address missing")
    matches = exact_email_search(admin, canonical)
    require(
        all(
            row["user_id"] == data["user_id"] and row["username"] == username
            for row in matches
        ),
        "Approved address belongs to another account",
    )
    if emails.get(canonical.casefold()) is True:
        return False
    require(
        canonical.casefold() not in emails,
        "Existing unverified address requires owner review",
    )
    # Only the native email field changes; never send a password, token, permission or other user field.
    admin.request(
        "PATCH", f"/api/v1/admin/users/{username}", {200}, {"email": canonical}
    )
    after, addresses, after_permissions = identity_snapshot(data, admin)
    require(
        after == account
        and after_permissions == permissions
        and all(
            addresses.get(address) is verified for address, verified in emails.items()
        )
        and addresses.get(canonical.casefold()) is True
        and set(addresses) == set(emails) | {canonical.casefold()},
        "Identity reconciliation uncertain; owner must inspect before retrying",
    )
    return True


def main() -> None:
    try:
        data = json.load(sys.stdin)
        require(
            isinstance(data, dict) and data.get("approved") is True,
            "Require explicit owner authorization",
        )
        require(
            data["username"] != data["admin_username"], "Separate identities required"
        )
        if data.get("operation") == "integration_identity":
            admin = Client.basic(
                int(data["port"]), data["admin_username"], data["admin_password"]
            )
            identity_changed = reconcile_identity(data, admin)
            print(json.dumps({"changed": identity_changed, "identity_verified": True}))
            return
        if data.get("operation") == "integration_policy":
            admin = Client.basic(
                int(data["port"]), data["admin_username"], data["admin_password"]
            )
            changed = integration_policy(data, admin)
            print(json.dumps({"changed": bool(changed), "rules_created": changed}))
            return
        require(False, "Unknown operation")
    except (ValueError, KeyError, TypeError, OSError, http.client.HTTPException):
        print(
            "Local integration operation failed; nothing was reset.",
            file=sys.stderr,
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
