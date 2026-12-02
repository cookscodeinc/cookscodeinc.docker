# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline decision model only; never executes operations."""

import re
from dataclasses import dataclass
from enum import StrEnum


class Decision(StrEnum):
    DENIED = "denied"
    CHECK_ONLY = "check_only"
    APPROVAL_REQUIRED = "approval_required"
    SIMULATED_APPROVED = "simulated_approved"


@dataclass(frozen=True)
class Request:
    operation: str
    target: str
    artifact_digest: str
    policy_version: int
    request_id: str


@dataclass(frozen=True)
class ApprovalFixture:
    """Synthetic record, not an authenticated approval."""

    request: Request
    approver_role: str
    expires_at: int


CATALOG = {
    "synthetic_check": ("disposable_test", False),
    "reviewed_service_deploy": ("synthetic_production", True),
}
POLICY_VERSION = 1


def evaluate(
    request: Request,
    *,
    enabled: bool,
    now: int,
    approval: ApprovalFixture | None = None,
    consumed: frozenset[str] = frozenset(),
) -> Decision:
    """Pure simulation: inputs represent hypothetical trusted facts."""
    if (
        not enabled
        or request.policy_version != POLICY_VERSION
        or request.request_id in consumed
        or not re.fullmatch(r"[a-f0-9]{32}", request.request_id)
        or not re.fullmatch(r"[a-f0-9]{64}", request.artifact_digest)
    ):
        return Decision.DENIED
    entry = CATALOG.get(request.operation)
    if entry is None or request.target != entry[0]:
        return Decision.DENIED
    if not entry[1]:
        return Decision.CHECK_ONLY
    if approval is None:
        return Decision.APPROVAL_REQUIRED
    if (
        approval.approver_role != "synthetic_operator"
        or approval.request != request
        or not now < approval.expires_at <= now + 900
    ):
        return Decision.DENIED
    return Decision.SIMULATED_APPROVED
