# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Local synthetic contract tests; no real execution or remote access."""

from __future__ import annotations

import sys
from dataclasses import replace
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

if TYPE_CHECKING:
    from paperclip_controller.controller_run_contract import (
        Run as RunType,
        State as StateType,
    )

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "roles/paperclip/files"))
try:
    contract = import_module("paperclip_controller.controller_run_contract")
finally:
    sys.path.pop(0)
Admission, State = contract.Admission, contract.State
admit, terminal_http_result, transition = (
    contract.admit,
    contract.terminal_http_result,
    contract.transition,
)


REGISTRY = {"agent-a": "project-a", "agent-b": "project-b"}
TASK = {"fixture": "synthetic"}
EVIDENCE = "a" * 64


def queued() -> RunType:
    return cast(
        "RunType", admit(REGISTRY, Admission("agent-a", "run-a", TASK), 10, 100)
    )


def test_only_verified_terminal_success_returns_2xx() -> None:
    run = queued()
    with pytest.raises(ValueError, match="pending"):
        terminal_http_result(run)
    run = transition(run, State.RUNNING, 11)
    with pytest.raises(ValueError, match="pending"):
        terminal_http_result(run)
    with pytest.raises(ValueError, match="evidence"):
        transition(run, State.SUCCEEDED, 12)
    assert terminal_http_result(transition(run, State.SUCCEEDED, 12, EVIDENCE)) == 200


def test_idempotent_duplicate() -> None:
    run = transition(queued(), State.RUNNING, 11)
    assert admit(REGISTRY, Admission("agent-a", "run-a", TASK), 12, 100, run) is run


@pytest.mark.parametrize("agent,deadline", [("agent-b", 100), ("agent-a", 101)])
def test_reject_duplicate_scope_or_deadline_change(agent: str, deadline: int) -> None:
    with pytest.raises(ValueError, match="collision"):
        admit(REGISTRY, Admission(agent, "run-a", TASK), 12, deadline, queued())


def test_reject_caller_supplied_scope_and_unknown_agent() -> None:
    with pytest.raises(ValueError, match="shape"):
        admit(
            REGISTRY,
            Admission("agent-a", "run-a", {"fixture": "synthetic", "companyId": "x"}),
            10,
            100,
        )
    with pytest.raises(ValueError, match="Unknown"):
        admit(REGISTRY, Admission("unknown", "run-a", TASK), 10, 100)


@pytest.mark.parametrize("deadline", [0, 10, 3611])
def test_deadline_bounds(deadline: int) -> None:
    with pytest.raises(ValueError, match="deadline"):
        admit(REGISTRY, Admission("agent-a", "run-a", TASK), 10, deadline)


@pytest.mark.parametrize("state,code", [(State.FAILED, 500), (State.CANCELLED, 409)])
def test_negative_terminal_response_and_immutability(
    state: StateType, code: int
) -> None:
    run = transition(queued(), state, 11)
    assert terminal_http_result(run) == code
    with pytest.raises(ValueError, match="immutable"):
        transition(run, State.RUNNING, 12)


def test_late_success_expires() -> None:
    run = transition(queued(), State.RUNNING, 11)
    run = transition(run, State.SUCCEEDED, 100, EVIDENCE)
    assert run.state == State.EXPIRED
    assert terminal_http_result(run) == 504


def test_admission_cannot_skip_running() -> None:
    with pytest.raises(ValueError, match="transition"):
        transition(queued(), State.SUCCEEDED, 11, EVIDENCE)


def test_invalid_success_evidence_rejected() -> None:
    with pytest.raises(ValueError, match="evidence"):
        terminal_http_result(replace(queued(), state=State.SUCCEEDED))


def test_unknown_task_is_rejected() -> None:
    with pytest.raises(ValueError, match="fixture"):
        admit(REGISTRY, Admission("agent-a", "run-a", {"fixture": "unknown"}), 10, 100)


@pytest.mark.parametrize("state", [State.QUEUED, State.RUNNING])
def test_late_duplicate_expires_pending_run(state: StateType) -> None:
    run = queued()
    if state == State.RUNNING:
        run = transition(run, state, 11)
    replay = admit(REGISTRY, Admission("agent-a", "run-a", TASK), 100, 100, run)
    assert replay.state == State.EXPIRED
    assert terminal_http_result(replay) == 504


def test_late_duplicate_preserves_terminal_success() -> None:
    run = transition(queued(), State.RUNNING, 11)
    run = transition(run, State.SUCCEEDED, 12, EVIDENCE)
    assert admit(REGISTRY, Admission("agent-a", "run-a", TASK), 101, 100, run) is run


def test_late_duplicate_cannot_change_original_identity() -> None:
    with pytest.raises(ValueError, match="collision"):
        admit(REGISTRY, Admission("agent-b", "run-a", TASK), 101, 100, queued())


def test_late_duplicate_cannot_renew_original_deadline() -> None:
    with pytest.raises(ValueError, match="collision"):
        admit(REGISTRY, Admission("agent-a", "run-a", TASK), 101, 200, queued())
