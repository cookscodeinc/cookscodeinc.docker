# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
import importlib.util
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

SOURCE = Path(__file__).parent / "fixtures/operations_policy/policy.py"
SPEC = importlib.util.spec_from_file_location("operations_policy_fixture", SOURCE)
assert SPEC is not None and SPEC.loader is not None
M = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = M
SPEC.loader.exec_module(M)
ApprovalFixture, Decision, Request, evaluate = (
    M.ApprovalFixture,
    M.Decision,
    M.Request,
    M.evaluate,
)

REQUEST = Request(
    "reviewed_service_deploy", "synthetic_production", "a" * 64, 1, "b" * 32
)
APPROVAL = ApprovalFixture(REQUEST, "synthetic_operator", 150)
NOW = 100


def test_no_approval() -> None:
    assert evaluate(REQUEST, enabled=True, now=NOW) == Decision.APPROVAL_REQUIRED


def test_exact_approval_simulates_only() -> None:
    assert (
        evaluate(REQUEST, enabled=True, now=NOW, approval=APPROVAL)
        == Decision.SIMULATED_APPROVED
    )


def test_check_only() -> None:
    request = replace(REQUEST, operation="synthetic_check", target="disposable_test")
    assert evaluate(request, enabled=True, now=NOW) == Decision.CHECK_ONLY


@pytest.mark.parametrize(
    "changes",
    [
        {"operation": "arbitrary_command"},
        {"target": "personal_host"},
        {"artifact_digest": "invalid"},
        {"policy_version": 2},
        {"request_id": "../invalid"},
    ],
)
def test_unknown_request_denied(changes: dict[str, Any]) -> None:
    assert (
        evaluate(replace(REQUEST, **changes), enabled=True, now=NOW) == Decision.DENIED
    )


@pytest.mark.parametrize(
    "changes",
    [{"artifact_digest": "c" * 64}, {"request_id": "d" * 32}],
)
def test_approval_does_not_transfer(changes: dict[str, Any]) -> None:
    assert (
        evaluate(replace(REQUEST, **changes), enabled=True, now=NOW, approval=APPROVAL)
        == Decision.DENIED
    )


@pytest.mark.parametrize("role", ["agent", "requester", "unknown"])
def test_self_approval_denied(role: str) -> None:
    assert (
        evaluate(
            REQUEST,
            enabled=True,
            now=NOW,
            approval=replace(APPROVAL, approver_role=role),
        )
        == Decision.DENIED
    )


@pytest.mark.parametrize("expiry", [99, 100, 1001])
def test_expired_or_unbounded_approval(expiry: int) -> None:
    assert (
        evaluate(
            REQUEST,
            enabled=True,
            now=NOW,
            approval=replace(APPROVAL, expires_at=expiry),
        )
        == Decision.DENIED
    )


def test_replay_denied() -> None:
    assert (
        evaluate(
            REQUEST,
            enabled=True,
            now=NOW,
            approval=APPROVAL,
            consumed=frozenset({REQUEST.request_id}),
        )
        == Decision.DENIED
    )


def test_emergency_stop() -> None:
    assert (
        evaluate(REQUEST, enabled=False, now=NOW, approval=APPROVAL) == Decision.DENIED
    )
