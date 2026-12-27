# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Verify the owner-only native enrollment contract without contacting providers."""

import importlib.util
import os
import pty
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "codex_device_enrollment", ROOT / "plugins/action/codex_device_enrollment.py"
)
assert SPEC is not None and SPEC.loader is not None
M = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(M)


@pytest.mark.parametrize(
    ("rc", "output", "state"),
    [
        (0, "Logged in using ChatGPT\n", "chatgpt"),
        (1, "Not logged in\n", "not-enrolled"),
        (0, "Logged in using an API key\n", "unsupported"),
        (1, "Error: daemon unavailable", "unsupported"),
    ],
)
def test_status_is_safe_and_explicit(
    monkeypatch: pytest.MonkeyPatch, rc: int, output: str, state: str
) -> None:
    run = MagicMock(return_value=subprocess.CompletedProcess([], rc, output))
    monkeypatch.setattr(M.subprocess, "run", run)
    assert M.login_state("desktop-commander") == state
    args = run.call_args.args[0]
    assert args[-3:] == ["codex", "login", "status"]
    assert "--user" in args and "agent" in args
    assert "unix:///var/run/docker.sock" in args


def test_existing_subscription_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(M, "login_state", lambda _, **__: "chatgpt")
    run = MagicMock()
    monkeypatch.setattr(M.subprocess, "run", run)
    assert M.enroll("desktop-commander") is False
    run.assert_not_called()


def test_other_authentication_is_not_replaced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(M, "login_state", lambda _, **__: "unsupported")
    with pytest.raises(ValueError, match="no replacement"):
        M.enroll("desktop-commander")


def test_owner_consent_uses_terminal_not_result_capture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    states = iter(["not-enrolled", "chatgpt"])
    monkeypatch.setattr(M, "login_state", lambda _, **__: next(states))
    terminal = MagicMock()
    terminal.__enter__.return_value = terminal
    monkeypatch.setattr(M, "owner_terminal", MagicMock(return_value=terminal))
    run = MagicMock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(M.subprocess, "run", run)
    assert M.enroll("desktop-commander", "/dev/pts/123") is True
    assert run.call_args.args[0][-3:] == ["codex", "login", "--device-auth"]
    assert run.call_args.kwargs["stdin"] == subprocess.DEVNULL
    assert "-it" not in run.call_args.args[0]
    for stream in ("stdout", "stderr"):
        assert run.call_args.kwargs[stream] is terminal


def test_enrollment_scope_and_default_contract() -> None:
    role = ROOT / "roles/desktop_commander"
    defaults = yaml.safe_load((role / "defaults/main.yml").read_text())
    specs = yaml.safe_load((role / "meta/argument_specs.yml").read_text())
    for name in (
        "desktop_commander_codex_auth_required",
        "desktop_commander_codex_enrollment_approved",
    ):
        assert defaults[name] is False
        for entry in ("main", "codex_enroll"):
            assert specs["argument_specs"][entry]["options"][name]["default"] is False
    entry = yaml.safe_load((role / "tasks/codex_enroll.yml").read_text())
    assert 'ansible_connection == "local"' in entry[0]["ansible.builtin.assert"]["that"]
    assert entry[-1]["become"] is False
    assert "cookscodeinc.docker.codex_device_enrollment" in entry[-1]


@pytest.mark.parametrize("container", ["-bad", "other name", "x/y", ""])
def test_invalid_target_is_refused(container: str) -> None:
    with pytest.raises(ValueError):
        M.exec_prefix(container)


@pytest.mark.parametrize("path", ["", "/dev/tty", "/dev/null", "/tmp/file"])
def test_refuse_invalid_terminal(path: str) -> None:
    with pytest.raises(M.EnrollmentError):
        M.owner_terminal(path)


def test_detached_worker_can_write_only_to_explicit_owner_terminal() -> None:
    assert SPEC is not None and SPEC.origin is not None
    master, slave = pty.openpty()
    try:
        path = os.ttyname(slave)
        code = (
            "import importlib.util,os,sys;"
            "s=importlib.util.spec_from_file_location('enroll',sys.argv[1]);"
            "m=importlib.util.module_from_spec(s);s.loader.exec_module(m);"
            "assert not os.isatty(0);"
            "t=m.owner_terminal(sys.argv[2]);"
            "t.write(b'synthetic owner terminal test\\n');t.close()"
        )
        result = subprocess.run(
            [sys.executable, "-c", code, str(SPEC.origin), path],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            start_new_session=True,
            timeout=10,
            check=False,
        )
        assert result.returncode == 0, result.stderr.decode()
        assert result.stdout == b""
        assert b"synthetic owner terminal test" in os.read(master, 4096)
    finally:
        os.close(slave)
        os.close(master)


def test_the_account_comes_from_the_task() -> None:
    args = M.exec_prefix("desktop-commander", user="ops-bot", home="/srv/ops-bot")
    assert args[args.index("--user") + 1] == "ops-bot"
    assert "HOME=/srv/ops-bot" in args


@pytest.mark.parametrize(
    ("user", "home"),
    [
        ("root", "/root"),
        ("Bad Name", "/home/x"),
        ("ops-bot", "relative"),
        ("ops-bot", "/srv/../etc"),
    ],
)
def test_a_bad_account_is_refused(user: str, home: str) -> None:
    with pytest.raises(ValueError, match="account"):
        M.exec_prefix("desktop-commander", user=user, home=home)
