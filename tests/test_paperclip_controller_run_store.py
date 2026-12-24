# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Local synthetic tests, including restart and concurrent admission."""

from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

if TYPE_CHECKING:
    from paperclip_controller.controller_run_store import Store as StoreType

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "roles/paperclip/files"))
try:
    contract = import_module("paperclip_controller.controller_run_contract")
    storage = import_module("paperclip_controller.controller_run_store")
finally:
    sys.path.pop(0)
Admission, State, terminal_http_result = (
    contract.Admission,
    contract.State,
    contract.terminal_http_result,
)
Store = storage.Store


REGISTRY = {"agent-a": "project-a", "agent-b": "project-b"}
TASK = {"fixture": "synthetic"}
DIGEST = "a" * 64


@pytest.fixture
def store(tmp_path: Path) -> StoreType:
    tmp_path.chmod(0o700)
    return cast("StoreType", Store(tmp_path, "epoch-a"))


def test_durable_success_and_idempotency(store: StoreType) -> None:
    first = store.admit(REGISTRY, Admission("agent-a", "run-1", TASK), 1, 100)
    assert first.state == State.QUEUED
    store.advance("run-1", "agent-a", State.RUNNING, 2)
    done = store.advance("run-1", "agent-a", State.SUCCEEDED, 3, DIGEST)
    reopened = Store(store.path.parent, "epoch-a")
    assert reopened.admit(REGISTRY, Admission("agent-a", "run-1", TASK), 4, 100) == done
    assert terminal_http_result(done) == 200
    assert [x["state"] for x in reopened.audit()] == ["queued", "running", "succeeded"]


def test_recovery_expires_old_epoch_and_preserves_terminal(store: StoreType) -> None:
    store.admit(REGISTRY, Admission("agent-a", "pending", TASK), 1, 100)
    store.admit(REGISTRY, Admission("agent-a", "done", TASK), 1, 100)
    store.advance("done", "agent-a", State.RUNNING, 2)
    done = store.advance("done", "agent-a", State.SUCCEEDED, 3, DIGEST)
    reopened = Store(store.path.parent, "epoch-b")
    result = {r.run_id: r for r in reopened.recover(0)}
    assert result["pending"].state == State.EXPIRED
    assert result["done"] == done
    assert (
        reopened.admit(REGISTRY, Admission("agent-a", "pending", TASK), 1, 100).state
        == State.EXPIRED
    )


def test_recovery_expires_same_epoch_deadline(store: StoreType) -> None:
    store.admit(REGISTRY, Admission("agent-a", "pending", TASK), 1, 100)
    assert store.recover(100)[0].state == State.EXPIRED
    assert store.recover(101)[0].state == State.EXPIRED
    assert [x["state"] for x in store.audit()] == ["queued", "expired"]


def test_transaction_rollback_and_scope_rejection(store: StoreType) -> None:
    store.admit(REGISTRY, Admission("agent-a", "run-1", TASK), 1, 100)
    with pytest.raises(ValueError):
        store.advance("run-1", "agent-b", State.RUNNING, 2)
    with pytest.raises(ValueError):
        store.admit(REGISTRY, Admission("agent-b", "run-1", TASK), 2, 100)
    with pytest.raises(ValueError):
        store.advance("run-1", "agent-a", State.SUCCEEDED, 2, DIGEST)
    assert [x["state"] for x in store.audit()] == ["queued"]


def test_clock_rollback_rejected(store: StoreType) -> None:
    store.admit(REGISTRY, Admission("agent-a", "run-1", TASK), 10, 100)
    with pytest.raises(ValueError, match="regressed"):
        store.advance("run-1", "agent-a", State.RUNNING, 9)
    with pytest.raises(ValueError, match="regressed"):
        store.recover(9)


def test_late_event_never_returns_success(store: StoreType) -> None:
    store.admit(REGISTRY, Admission("agent-a", "run-1", TASK), 1, 100)
    store.advance("run-1", "agent-a", State.RUNNING, 2)
    assert (
        terminal_http_result(
            store.advance("run-1", "agent-a", State.SUCCEEDED, 100, DIGEST)
        )
        == 504
    )


def test_concurrent_duplicate_admission(store: StoreType) -> None:
    def submit(_: int) -> str:
        return cast(
            str,
            store.admit(
                REGISTRY, Admission("agent-a", "run-1", TASK), 1, 100
            ).state.value,
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(submit, range(8))) == ["queued"] * 8
    assert len(store.audit()) == 1


def test_unsafe_database_rejected(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    other = tmp_path / "other"
    other.write_text("preserve")
    (tmp_path / "controller.sqlite3").symlink_to(other)
    with pytest.raises(ValueError):
        Store(tmp_path, "epoch-a")
    assert other.read_text() == "preserve"


def test_wrong_directory_mode(tmp_path: Path) -> None:
    tmp_path.chmod(0o755)
    with pytest.raises(ValueError):
        Store(tmp_path, "epoch-a")
