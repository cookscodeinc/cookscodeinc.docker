# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Owner-interactive enrollment for an existing managed local Codex runtime."""

from __future__ import annotations

import os
import re
import socket
import stat
import subprocess
from typing import TYPE_CHECKING, Any, BinaryIO, Protocol

if TYPE_CHECKING:
    # Ansible ships no typed ActionBase interface. Describe only the attributes
    # used by this action; the actual Ansible base remains authoritative at runtime.
    class _ActionTask(Protocol):
        args: dict[str, Any]
        check_mode: bool

    class ActionBase:
        _task: _ActionTask

        def run(
            self,
            tmp: str | None = None,
            task_vars: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            raise NotImplementedError

else:
    from ansible.plugins.action import ActionBase

DOCKER = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]


def exec_prefix(container: str) -> list[str]:
    """Use the dedicated account and local daemon only."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", container):
        raise ValueError("Invalid managed container name")
    return [
        *DOCKER,
        "exec",
        "--user",
        "chat-gpt",
        "--env",
        "HOME=/home/chat-gpt",
        "--env",
        "CODEX_HOME=/home/chat-gpt/.codex",
        container,
        "codex",
    ]


def login_state(container: str) -> str:
    """Return only the authentication category, not CLI output."""
    result = subprocess.run(
        [*exec_prefix(container), "login", "status"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=30,
        check=False,
    )
    status = result.stdout.strip().casefold()
    if result.returncode == 0 and "logged in using chatgpt" in status:
        return "chatgpt"
    if result.returncode != 0 and status == "not logged in":
        return "not-enrolled"
    return "unsupported"


class EnrollmentError(ValueError):
    """Fixed safe diagnostic, never carrying CLI output or credentials."""


def owner_terminal(path: str) -> BinaryIO:
    """Open only the operator's explicitly selected private terminal for output."""
    if not re.fullmatch(r"/dev/pts/[0-9]+", path):
        raise EnrollmentError("Start enrollment from a local interactive terminal.")
    fd = os.open(path, os.O_WRONLY | os.O_NOCTTY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISCHR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o007
            or not os.isatty(fd)
        ):
            raise EnrollmentError("The selected terminal is not owned by the operator.")
        return os.fdopen(fd, "wb", buffering=0)
    except BaseException:
        os.close(fd)
        raise


def enroll(container: str, terminal_path: str = "") -> bool:
    """Request native device consent directly in the operator terminal."""
    state = login_state(container)
    if state == "chatgpt":
        return False
    if state != "not-enrolled":
        raise EnrollmentError(
            "Existing login or runtime differs; no replacement attempted."
        )
    # Ansible 2.19 detaches task workers from their controlling terminal.
    # Device authorization needs output only; the owner consents in the browser.
    with owner_terminal(terminal_path) as terminal:
        result = subprocess.run(
            [*exec_prefix(container), "login", "--device-auth"],
            stdin=subprocess.DEVNULL,
            stdout=terminal,
            stderr=terminal,
            timeout=600,
            check=False,
        )
    if result.returncode != 0:
        raise EnrollmentError(
            "Codex device authorization failed; see the native CLI error in your terminal."
        )
    if login_state(container) != "chatgpt":
        raise EnrollmentError("Device authorization did not establish a ChatGPT login.")
    return True


class ActionModule(ActionBase):
    """Require owner authorization and local execution before invoking consent."""

    TRANSFERS_FILES = False

    def run(
        self,
        tmp: str | None = None,
        task_vars: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        result = super().run(tmp, task_vars)
        variables = task_vars or {}
        args = self._task.args
        if self._task.check_mode:
            return {**result, "changed": False, "skipped": True}
        if (
            set(args) != {"container", "approved", "terminal"}
            or args["approved"] is not True
            or variables.get("ansible_connection") != "local"
            or variables.get("inventory_hostname") != socket.getfqdn()
            or variables.get("ansible_play_hosts_all") != [socket.getfqdn()]
        ):
            return {
                **result,
                "failed": True,
                "msg": "Require an explicitly approved local operator enrollment",
            }
        try:
            changed = enroll(args["container"], args["terminal"])
        except EnrollmentError as exc:
            return {**result, "failed": True, "msg": str(exc)}
        except OSError:
            return {
                **result,
                "failed": True,
                "msg": "Could not open the owner terminal or execute the local runtime.",
            }
        except (ValueError, TypeError, subprocess.SubprocessError):
            return {
                **result,
                "failed": True,
                "msg": "Codex enrollment unavailable or incomplete; no existing login replaced.",
            }
        return {**result, "changed": changed, "authentication": "chatgpt"}
