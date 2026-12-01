# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pure candidate contract for Paperclip HTTP run completion.

No HTTP listener, persistent service, credentials, shell, VM or network
operations. A real controller must authenticate and authorize before
admission and independently verify all worker outcomes.
"""

import json
import re
from dataclasses import dataclass, replace
from enum import StrEnum
from hashlib import sha256


class State(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


TERMINAL = frozenset({State.SUCCEEDED, State.FAILED, State.CANCELLED, State.EXPIRED})
TRANSITIONS = {
    State.QUEUED: frozenset(
        {State.RUNNING, State.CANCELLED, State.EXPIRED, State.FAILED}
    ),
    State.RUNNING: TERMINAL,
}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def identity(value: object) -> bool:
    return (
        isinstance(value, str)
        and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value) is not None
    )


@dataclass(frozen=True)
class Run:
    run_id: str
    agent_id: str
    project_id: str
    request_digest: str
    deadline: int
    state: State = State.QUEUED
    evidence_digest: str | None = None


@dataclass(frozen=True)
class Admission:
    agent_id: str
    run_id: str
    task: dict[str, str]


def admit(
    registry: dict[str, str],
    request: Admission,
    now: int,
    deadline: int,
    existing: Run | None = None,
) -> Run:
    """Bind identity to a trusted registry, not caller-supplied company scope.

    The task is a synthetic test descriptor only, not an execution request.
    Clock values represent trusted monotonic ticks in this prototype.
    """
    agent_id, run_id, task = request.agent_id, request.run_id, request.task
    require(identity(agent_id) and identity(run_id), "Invalid run identity")
    project = registry.get(agent_id)
    if project is None or not identity(project):
        raise ValueError("Unknown registered agent")
    require(isinstance(task, dict) and set(task) == {"fixture"}, "Unknown task shape")
    require(task["fixture"] == "synthetic", "Unknown synthetic fixture")
    require(type(now) is int and type(deadline) is int, "Invalid clock")
    require(now >= 0 and deadline > 0, "Invalid deadline")
    digest = sha256(
        json.dumps(task, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    candidate = Run(run_id, agent_id, project, digest, deadline)
    if existing is None:
        require(now < deadline and deadline - now <= 3600, "Invalid deadline")
        return candidate
    require(
        (
            existing.run_id,
            existing.agent_id,
            existing.project_id,
            existing.request_digest,
            existing.deadline,
        )
        == (
            candidate.run_id,
            candidate.agent_id,
            candidate.project_id,
            candidate.request_digest,
            candidate.deadline,
        ),
        "Run identity collision",
    )
    # Replays do not renew deadlines or overwrite terminal results. A pending
    # run observed after its original deadline expires, even without a worker
    # event. A real controller must persist this observation atomically.
    if existing.state not in TERMINAL and now >= existing.deadline:
        return replace(existing, state=State.EXPIRED)
    return existing


def transition(
    run: Run,
    target: State,
    now: int,
    verified_evidence_digest: str | None = None,
) -> Run:
    require(type(now) is int and now >= 0, "Invalid clock")
    require(run.state not in TERMINAL, "Terminal run is immutable")
    if now >= run.deadline:
        return replace(run, state=State.EXPIRED)
    require(target in TRANSITIONS[run.state], "Invalid state transition")
    if target == State.SUCCEEDED:
        require(
            isinstance(verified_evidence_digest, str)
            and re.fullmatch(r"[0-9a-f]{64}", verified_evidence_digest) is not None,
            "Missing independently verified completion evidence",
        )
    else:
        require(verified_evidence_digest is None, "Unexpected success evidence")
    return replace(run, state=target, evidence_digest=verified_evidence_digest)


def terminal_http_result(run: Run) -> int:
    """Candidate adapter mapping; no status for an incomplete run.

    Paperclip's reviewed adapter treats any 2xx as completed success.
    The caller must not return an admission/queue acknowledgement as 2xx.
    """
    require(run.state in TERMINAL, "No terminal response for pending work")
    if run.state == State.SUCCEEDED:
        require(
            isinstance(run.evidence_digest, str)
            and re.fullmatch(r"[0-9a-f]{64}", run.evidence_digest) is not None,
            "Missing completion evidence",
        )
        return 200
    return {
        State.FAILED: 500,
        State.CANCELLED: 409,
        State.EXPIRED: 504,
    }[run.state]
