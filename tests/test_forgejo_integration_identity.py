# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Synthetic identity reconciliation contract; never contact a real account."""

import copy
import runpy
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest

ACCESS = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "roles/forgejo/files/agent_access.py")
)
DATA: dict[str, Any] = {
    "identity_approved": True,
    "username": "fixture-writer",
    "admin_username": "fixture-owner",
    "user_id": 17,
    "expected_email": "old@example.invalid",
    "canonical_email": "approved@example.invalid",
    "repositories": [{"namespace": "fixture-org", "repository": "fixture-repo"}],
}
USER: dict[str, Any] = {
    "id": 17,
    "login": "fixture-writer",
    "login_name": "fixture-writer",
    "source_id": 0,
    "active": True,
    "is_admin": False,
    "restricted": True,
    "prohibit_login": False,
    "visibility": "private",
}
ROOT = "/api/v1/repos/fixture-org/fixture-repo"


def email(
    address: str,
    *,
    verified: bool = True,
    uid: int = 17,
    username: str = "fixture-writer",
) -> dict[str, Any]:
    return {
        "email": address,
        "user_id": uid,
        "username": username,
        "verified": verified,
    }


class Fixture:
    def __init__(self) -> None:
        self.user = dict(USER)
        self.emails = [email(DATA["expected_email"])]
        self.matches: list[dict[str, Any]] = []
        self.scoped_placeholders = True
        self.writes: list[dict[str, Any] | None] = []
        self.permission = "write"
        self.effect: Callable[[], None] = lambda: None

    def request(
        self,
        method: str,
        path: str,
        expected: set[int],
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, Any]:
        if method == "PATCH":
            assert path == "/api/v1/admin/users/fixture-writer"
            assert payload == {"email": DATA["canonical_email"]}
            assert expected == {200}
            self.writes.append(copy.deepcopy(payload))
            self.emails.append(email(DATA["canonical_email"]))
            self.effect()
            return 200, {}
        assert method == "GET" and expected == {200}
        search_prefix = "/api/v1/admin/emails/search?q="
        if path.startswith(search_prefix):
            if (
                path
                == search_prefix
                + quote(DATA["canonical_email"], safe="")
                + "&page=1&limit=100"
            ):
                return 200, copy.deepcopy(
                    self.matches
                    or [
                        row
                        for row in self.emails
                        if row["email"] == DATA["canonical_email"]
                    ]
                )
            return 200, [
                copy.deepcopy(row)
                for row in self.emails
                if path
                == search_prefix + quote(row["email"], safe="") + "&page=1&limit=100"
            ]
        scoped = copy.deepcopy(self.emails)
        if self.scoped_placeholders:
            for row in scoped:
                row.update(user_id=0, username="")
        routes = {
            "/api/v1/user": {"login": "fixture-owner", "is_admin": True},
            "/api/v1/users/fixture-writer": dict(self.user),
            "/api/v1/admin/users/fixture-writer/emails": scoped,
            ROOT: {"full_name": "fixture-org/fixture-repo", "private": True},
            ROOT
            + "/collaborators/fixture-writer/permission": {
                "permission": self.permission
            },
            "/api/v1/admin/emails/search?q="
            + quote(DATA["canonical_email"], safe="")
            + "&page=1&limit=100": copy.deepcopy(self.matches),
        }
        return 200, routes[path]


def test_exact_email_only_and_idempotence() -> None:
    api = Fixture()
    assert ACCESS["reconcile_identity"](DATA, api) is True
    assert ACCESS["reconcile_identity"](DATA, api) is False
    assert api.writes == [{"email": DATA["canonical_email"]}]


@pytest.mark.parametrize(
    "field,value",
    [
        ("identity_approved", False),
        ("user_id", 99),
        ("expected_email", "missing@example.invalid"),
        ("canonical_email", "bad\nemail"),
        ("admin_username", "other-owner"),
    ],
)
def test_invalid_approval_or_identity_no_write(field: str, value: Any) -> None:
    api = Fixture()
    with pytest.raises(ValueError):
        ACCESS["reconcile_identity"]({**DATA, field: value}, api)
    assert not api.writes


def test_conflicting_email_no_write() -> None:
    api = Fixture()
    api.matches = [email(DATA["canonical_email"], uid=19, username="other")]
    with pytest.raises(ValueError, match="another account"):
        ACCESS["reconcile_identity"](DATA, api)
    assert not api.writes


def test_unverified_existing_address_no_write() -> None:
    api = Fixture()
    api.emails.append(email(DATA["canonical_email"], verified=False))
    with pytest.raises(ValueError, match="unverified"):
        ACCESS["reconcile_identity"](DATA, api)
    assert not api.writes


def test_excessive_permissions_no_write() -> None:
    api = Fixture()
    api.permission = "admin"
    with pytest.raises(ValueError, match="permissions"):
        ACCESS["reconcile_identity"](DATA, api)
    assert not api.writes


@pytest.mark.parametrize("mutation", ["old-email", "permission", "account"])
def test_fail_closed_on_postcondition_drift(mutation: str) -> None:
    api = Fixture()

    def drift() -> None:
        if mutation == "old-email":
            api.emails.pop(0)
        elif mutation == "permission":
            api.permission = "admin"
        else:
            api.user["visibility"] = "public"

    api.effect = drift
    with pytest.raises(ValueError):
        ACCESS["reconcile_identity"](DATA, api)
    assert len(api.writes) == 1  # Never retry or attempt implicit rollback.
