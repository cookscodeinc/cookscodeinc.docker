# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Verify the owner-only Claude Code sign-in contract without contacting providers."""

import importlib.util
import json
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
    "claude_code_enrollment", ROOT / "plugins/action/claude_code_enrollment.py"
)
assert SPEC is not None and SPEC.loader is not None
M = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(M)


def status(logged_in: bool, method: str, provider: str = "firstParty") -> str:
    return json.dumps(
        {"loggedIn": logged_in, "authMethod": method, "apiProvider": provider}
    )


@pytest.mark.parametrize(
    ("rc", "output", "state"),
    [
        (0, status(True, "claude.ai"), "subscription"),
        (1, status(False, "none"), "not-enrolled"),
        (1, status(False, "claude.ai"), "not-enrolled"),  # expired: renew
        (0, status(True, "api_key"), "unsupported"),
        (0, status(True, "apiKeyHelper"), "unsupported"),
        (0, status(True, "claude.ai", "bedrock"), "unsupported"),
        (1, "Error: daemon unavailable", "unsupported"),
        (125, status(False, "none"), "unsupported"),
    ],
)
def test_status_is_safe_and_explicit(
    monkeypatch: pytest.MonkeyPatch, rc: int, output: str, state: str
) -> None:
    run = MagicMock(return_value=subprocess.CompletedProcess([], rc, output))
    monkeypatch.setattr(M.subprocess, "run", run)
    assert M.login_state("desktop-commander") == state
    args = run.call_args.args[0]
    assert args[-3:] == ["claude", "auth", "status"]
    assert "--user" in args and "agent" in args
    assert "unix:///var/run/docker.sock" in args
    assert "--interactive" not in args


def test_existing_subscription_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(M, "login_state", lambda _, **__: "subscription")
    run = MagicMock()
    monkeypatch.setattr(M.subprocess, "run", run)
    assert M.enroll("desktop-commander") is False
    run.assert_not_called()


def test_other_authentication_is_not_replaced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(M, "login_state", lambda _, **__: "unsupported")
    with pytest.raises(ValueError, match="no replacement"):
        M.enroll("desktop-commander")


def test_owner_signs_in_through_the_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    states = iter(["not-enrolled", "subscription"])
    monkeypatch.setattr(M, "login_state", lambda _, **__: next(states))
    terminal = MagicMock()
    terminal.__enter__.return_value = terminal
    monkeypatch.setattr(M, "owner_terminal", MagicMock(return_value=terminal))
    run = MagicMock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(M.subprocess, "run", run)
    assert M.enroll("desktop-commander", "/dev/pts/123") is True
    args = run.call_args.args[0]
    assert args[-4:] == ["claude", "auth", "login", "--claudeai"]
    assert "--interactive" in args and "--tty" in args
    assert "--console" not in args
    for stream in ("stdin", "stdout", "stderr"):
        assert run.call_args.kwargs[stream] is terminal


def test_failed_sign_in_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(M, "login_state", lambda _, **__: "not-enrolled")
    terminal = MagicMock()
    terminal.__enter__.return_value = terminal
    monkeypatch.setattr(M, "owner_terminal", MagicMock(return_value=terminal))
    monkeypatch.setattr(
        M.subprocess, "run", MagicMock(return_value=subprocess.CompletedProcess([], 1))
    )
    with pytest.raises(M.EnrollmentError, match="sign-in failed"):
        M.enroll("desktop-commander", "/dev/pts/123")


def test_enrollment_scope_and_default_contract() -> None:
    role = ROOT / "roles/desktop_commander"
    defaults = yaml.safe_load((role / "defaults/main.yml").read_text())
    specs = yaml.safe_load((role / "meta/argument_specs.yml").read_text())
    for name in (
        "desktop_commander_install_claude_code",
        "desktop_commander_claude_code_auth_required",
        "desktop_commander_claude_code_enrollment_approved",
    ):
        assert defaults[name] is False
        for entry in ("main", "claude_enroll"):
            assert specs["argument_specs"][entry]["options"][name]["default"] is False
    entry = yaml.safe_load((role / "tasks/claude_enroll.yml").read_text())
    steps = {step["name"]: step for step in entry}
    that = steps["Require the exact local managed development runtime"][
        "ansible.builtin.assert"
    ]["that"]
    assert 'ansible_connection == "local"' in that
    assert "desktop_commander_claude_code_enrollment_approved is sameas true" in that
    assert entry[-1]["become"] is False
    assert "cookscodeinc.docker.claude_code_enrollment" in entry[-1]
    check = yaml.safe_load(
        (role / "tasks/configure/07_claude_code_auth.yml").read_text()
    )
    assert check[0]["no_log"] is True


@pytest.mark.parametrize("container", ["-bad", "other name", "x/y", ""])
def test_invalid_target_is_refused(container: str) -> None:
    with pytest.raises(ValueError):
        M.exec_prefix(container)


@pytest.mark.parametrize("path", ["", "/dev/tty", "/dev/null", "/tmp/file"])
def test_refuse_invalid_terminal(path: str) -> None:
    with pytest.raises(M.EnrollmentError):
        M.owner_terminal(path)


def test_detached_worker_can_use_only_the_explicit_owner_terminal() -> None:
    assert SPEC is not None and SPEC.origin is not None
    master, slave = pty.openpty()
    try:
        path = os.ttyname(slave)
        os.write(master, b"pasted-code\n")
        code = (
            "import importlib.util,os,sys;"
            "s=importlib.util.spec_from_file_location('enroll',sys.argv[1]);"
            "m=importlib.util.module_from_spec(s);s.loader.exec_module(m);"
            "assert not os.isatty(0);"
            "t=m.owner_terminal(sys.argv[2]);"
            "t.write(b'synthetic owner terminal test\\n');"
            "assert t.read(64).startswith(b'pasted-code');t.close()"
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
