# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exercise authenticated loopback HTTP admission and real database integrity."""

import http.client
import json
import sys
from collections.abc import Iterator
from importlib import import_module
from pathlib import Path
from threading import Thread
from typing import Any
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "roles/paperclip/files"))
try:
    service = import_module("paperclip_controller.service")
    contract = import_module("paperclip_controller.controller_run_contract")
finally:
    sys.path.pop(0)

TOKEN = "a" * 64
REGISTRY = {"test-agent": "test-project", "other-agent": "other-project"}
REQUEST = {"agentId": "test-agent", "runId": "test-run", "fixture": "synthetic"}


@pytest.fixture
def controller(tmp_path: Path) -> Iterator[Any]:
    tmp_path.chmod(0o700)
    instance = service.Controller(tmp_path, REGISTRY, TOKEN)
    try:
        yield instance
    finally:
        instance.close()


@pytest.fixture
def endpoint(controller: Any) -> Iterator[tuple[str, int]]:
    with service.ProbeServer(("127.0.0.1", 0), controller) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_address
        finally:
            server.shutdown()
            thread.join(timeout=5)
            assert not thread.is_alive()


def post(
    endpoint: tuple[str, int],
    payload: bytes,
    token: str = TOKEN,
    path: str = "/v1/controller-probe",
) -> tuple[int, dict[str, Any]]:
    conn = http.client.HTTPConnection(*endpoint, timeout=5)
    try:
        conn.request(
            "POST",
            path,
            payload,
            {"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        response = conn.getresponse()
        assert response.getheader("Cache-Control") == "no-store"
        return response.status, json.loads(response.read())
    finally:
        conn.close()


def test_authenticated_probe_commits_verified_terminal_result(
    endpoint: tuple[str, int], controller: Any
) -> None:
    data = json.dumps(REQUEST).encode()
    status, body = post(endpoint, data)
    assert status == 200
    assert body == {
        "runId": "test-run",
        "state": "succeeded",
        "probe": "controller-integrity",
        "workerAuthorized": False,
    }
    assert post(endpoint, data) == (status, body)
    assert [r["state"] for r in controller.store.audit()] == [
        "queued",
        "running",
        "succeeded",
    ]
    with pytest.raises(ValueError, match="collision"):
        controller.probe({**REQUEST, "agentId": "other-agent"})


@pytest.mark.parametrize(
    "case",
    [
        (b"{}", "b" * 64, "/v1/controller-probe", 401),
        (b"{}", TOKEN, "/v1/execute", 404),
        (
            b'{"agentId":"test-agent","agentId":"other-agent"}',
            TOKEN,
            "/v1/controller-probe",
            400,
        ),
        (
            b'{"agentId":"test-agent","runId":"test-run","fixture":"synthetic","command":"id"}',
            TOKEN,
            "/v1/controller-probe",
            400,
        ),
        (
            b'{"agentId":"unknown","runId":"test-run","fixture":"synthetic"}',
            TOKEN,
            "/v1/controller-probe",
            400,
        ),
        (
            b'{"agentId":"test-agent","runId":"test-run","fixture":"worker"}',
            TOKEN,
            "/v1/controller-probe",
            400,
        ),
        (b" " * 16385, TOKEN, "/v1/controller-probe", 400),
    ],
)
def test_rejected_requests_do_not_admit(
    endpoint: tuple[str, int],
    controller: Any,
    case: tuple[bytes, str, str, int],
) -> None:
    payload, token, path, status = case
    assert post(endpoint, payload, token, path)[0] == status
    assert controller.store.audit() == []


def test_failed_integrity_probe_is_not_success(
    endpoint: tuple[str, int], controller: Any
) -> None:
    with patch.object(
        controller.store, "check_health", side_effect=ValueError("internal failure")
    ):
        status, body = post(endpoint, json.dumps(REQUEST).encode())
    assert status == 500
    assert body["state"] == "failed"
    assert "internal failure" not in str(body)
    assert post(endpoint, json.dumps(REQUEST).encode())[0] == 500


def test_exclusive_instance_and_restart(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    first = service.Controller(tmp_path, REGISTRY, TOKEN)
    try:
        with pytest.raises(BlockingIOError):
            service.Controller(tmp_path, REGISTRY, TOKEN)
        now = service.tick()
        first.store.admit(
            REGISTRY,
            contract.Admission("test-agent", "pending", {"fixture": "synthetic"}),
            now,
            now + 30,
        )
        assert first.probe(REQUEST)[0] == 200
    finally:
        first.close()
    reopened = service.Controller(tmp_path, REGISTRY, TOKEN)
    try:
        assert reopened.probe({**REQUEST, "runId": "pending"})[0] == 504
        assert reopened.probe(REQUEST)[0] == 200
    finally:
        reopened.close()


def test_private_files_and_nonloopback_rejected(
    tmp_path: Path, controller: Any
) -> None:
    token = tmp_path / "token"
    token.write_text(TOKEN + "\n")
    token.chmod(0o600)
    assert service.load_token(token) == TOKEN
    token.chmod(0o644)
    with pytest.raises(ValueError):
        service.load_token(token)
    with pytest.raises(ValueError, match="loopback"):
        service.ProbeServer(("0.0.0.0", 0), controller)


def test_duplicate_authorization_headers_not_accepted(
    endpoint: tuple[str, int], controller: Any
) -> None:
    conn = http.client.HTTPConnection(*endpoint, timeout=5)
    try:
        data = json.dumps(REQUEST).encode()
        conn.putrequest("POST", "/v1/controller-probe")
        conn.putheader("Authorization", "Bearer " + TOKEN)
        conn.putheader("Authorization", "Bearer " + TOKEN)
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", str(len(data)))
        conn.endheaders(data)
        response = conn.getresponse()
        assert response.status == 401
        assert controller.store.audit() == []
    finally:
        conn.close()


def test_packaged_acceptance() -> None:
    acceptance = import_module("paperclip_controller.acceptance")
    result = acceptance.run_acceptance()
    assert result == {
        "authentication": True,
        "scope": True,
        "durability": True,
        "idempotency": True,
        "restartRecovery": True,
        "officeProbeStatus": True,
        "workerAuthorized": False,
    }
