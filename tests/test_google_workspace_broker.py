# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Validate the local Google Workspace broker using synthetic data only."""

import io
import json
import os
import socket
from importlib import import_module
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

import pytest


@pytest.fixture
def broker(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(
        str(
            Path(__file__).resolve().parents[1]
            / "roles/desktop_commander/files/agent_tools"
        )
    )
    return import_module("google_workspace_broker")


def test_read_allowlist_and_no_flag_injection(broker: ModuleType) -> None:
    req = {
        "operation": "gmail_search",
        "arguments": {"query": "--oauth_token=synthetic"},
    }
    assert broker.command(req) == [
        "gmail",
        "search_threads",
        "--pageSize=10",
        "--query=--oauth_token=synthetic",
    ]
    for invalid in [
        {"operation": "send_message", "arguments": {}},
        {
            "operation": "gmail_search",
            "arguments": {"query": "ok", "oauth_token": "bad"},
        },
        {"operation": "gmail_read", "arguments": {"messageId": "--bad=1"}},
        {"operation": "gmail_search", "arguments": {"query": "a\nb"}},
        {"operation": "gmail_search", "arguments": {"query": ""}},
    ]:
        with pytest.raises(ValueError):
            broker.command(invalid)


def test_structured_flags_are_encoded(broker: ModuleType) -> None:
    args = broker.command(
        {"operation": "chat_search", "arguments": {"query": '"test"'}}
    )
    assert json.loads(args[-1].split("=", 1)[1]) == {"keywords": ['"test"']}
    args = broker.command(
        {"operation": "tasks_read", "arguments": {"taskListId": "~default"}}
    )
    assert json.loads(args[-1].split("=", 1)[1]) == {"taskListId": "~default"}


def test_request_and_response_must_both_be_approved(broker: ModuleType) -> None:
    req = {"operation": "gmail_search", "arguments": {"query": "subject:synthetic"}}
    help_text = b"  --pageSize int\n  --query string\n"
    payload = b'{"synthetic":"untrusted"}'
    with patch.object(broker, "run_cli", side_effect=[help_text, payload]) as call:
        approve = Mock(side_effect=[True, True])
        result = broker.execute(req, Path("/fake"), {}, approve)
        assert result["result"] == {"synthetic": "untrusted"}
        assert call.call_count == 2
        assert approve.call_args_list[0].args == ("request", req)
        assert approve.call_args_list[1].args == (
            "response",
            {"synthetic": "untrusted"},
        )
    with patch.object(broker, "run_cli") as call:
        assert (
            broker.execute(req, Path("/fake"), {}, Mock(return_value=False))
            == broker.DENIED
        )
        call.assert_not_called()
    with patch.object(broker, "run_cli", side_effect=[help_text, payload]):
        assert (
            broker.execute(req, Path("/fake"), {}, Mock(side_effect=[True, False]))
            == broker.DENIED
        )


def test_cli_contract_or_response_failure_is_closed(broker: ModuleType) -> None:
    req = {"operation": "calendar_list", "arguments": {}}
    for result in [
        b"wrong",
        b'{"x":NaN}',
        b'{"x":"' + b"x" * broker.MAX_RESPONSE + b'"}',
    ]:
        with patch.object(
            broker, "run_cli", side_effect=[b"  --pageSize int\n", result]
        ):
            assert (
                broker.execute(req, Path("/fake"), {}, Mock(return_value=True))
                == broker.DENIED
            )
    with patch.object(broker, "run_cli", return_value=b"no expected flag") as run:
        assert (
            broker.execute(req, Path("/fake"), {}, Mock(return_value=True))
            == broker.DENIED
        )
        assert run.call_count == 1


def test_terminal_control_characters_escaped(broker: ModuleType) -> None:
    out = io.StringIO()
    with patch.object(broker.secrets, "token_hex", return_value="01234567"):
        assert broker.review(
            io.StringIO("ALLOW 01234567\n"), out, "response", {"text": "\x1b[2J"}
        )
        assert not broker.review(
            io.StringIO("ALLOW wrong\n"), io.StringIO(), "request", {}
        )
    assert "\x1b" not in out.getvalue()
    assert "\\u001b" in out.getvalue()
    assert not broker.review(io.StringIO("allow\n"), io.StringIO(), "request", {})


def test_socket_framing_rejects_large_or_extra_data(broker: ModuleType) -> None:
    for payload in (b'{"a":1}\nextra', b"x" * 20, b"invalid\n"):
        first, second = socket.socketpair()
        with first, second:
            first.sendall(payload)
            first.shutdown(socket.SHUT_WR)
            with pytest.raises(ValueError):
                broker.receive(second, 10)


def test_subprocess_is_bounded_and_no_approval_input(broker: ModuleType) -> None:
    assert broker.run_cli(Path("/bin/cat"), [], {}) == b""
    with pytest.raises(ValueError):
        broker.run_cli(Path("/bin/false"), [], {})
    with patch.object(broker, "MAX_RESPONSE", 4):
        with pytest.raises(ValueError):
            broker.run_cli(Path("/usr/bin/printf"), ["12345"], {})
    with patch.object(broker, "TIMEOUT", 0.1):
        with pytest.raises(TimeoutError):
            broker.run_cli(Path("/bin/sleep"), ["2"], {})


def test_kernel_peer_identity(broker: ModuleType) -> None:
    first, second = socket.socketpair()
    with first, second:
        assert broker.authorized_peer(first, os.getuid())
        assert not broker.authorized_peer(first, os.getuid() + 1)


def test_same_identity_and_empty_service_set_cannot_start(
    broker: ModuleType, tmp_path: Path
) -> None:
    tmp_path.chmod(0o750)
    for uid, services in (
        (os.getuid(), frozenset({"gmail"})),
        (os.getuid() + 1, frozenset()),
    ):
        with pytest.raises(ValueError):
            broker.serve(
                tmp_path / "review.sock",
                uid,
                Path("/fake"),
                (io.StringIO(), io.StringIO()),
                services,
            )
        assert not (tmp_path / "review.sock").exists()
