# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Validate first-run account state for an operator-owned Forgejo deployment."""

import base64
import fcntl
import http.client
import json
import re
import secrets
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

HEADER = ["ID", "Username", "Email", "IsActive", "IsAdmin", "2FA"]
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
ENV = {"PATH": "/usr/bin:/bin", "HOME": "/root", "LANG": "C.UTF-8"}
DOCKER = ["/usr/bin/docker", "--host=unix:///var/run/docker.sock"]


class EnrollmentError(ValueError):
    """An explicitly safe, fixed diagnostic message."""


class LoginRejectedError(EnrollmentError):
    """The local service rejected the configured account credentials."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise EnrollmentError(message)


def validate_inputs(data: Any) -> tuple[str, str, str]:
    """Validate inputs without ever echoing them."""
    require(isinstance(data, dict), "Invalid initialization inputs")
    username, email, password = (
        data.get(key) for key in ("username", "email", "password")
    )
    if not all(isinstance(value, str) for value in (username, email, password)):
        raise EnrollmentError("Invalid initialization inputs")
    assert (
        isinstance(username, str)
        and isinstance(email, str)
        and isinstance(password, str)
    )
    require(
        bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}", username)),
        "Invalid username",
    )
    require(bool(re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email)), "Invalid email")
    require(
        8 <= len(password) <= 255 and not any(c in password for c in "\r\n\0"),
        "Require a single-line password of at least 8 characters",
    )
    return username, email, password


def inspect_path(path: Path, mode: int, directory: bool = False) -> None:
    """Require root ownership and exact permissions before using an existing project."""
    info = path.lstat()
    require(path.resolve() == path and info.st_uid == 0, "Unexpected project ownership")
    require(stat.S_IMODE(info.st_mode) == mode, "Unexpected project permissions")
    require(
        stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode),
        "Unexpected project path type",
    )


def project(base: Path) -> list[str]:
    """Select the exact managed Compose project, including the accepted override."""
    require(
        base.is_absolute() and base != Path("/") and ".." not in base.parts,
        "Invalid project path",
    )
    inspect_path(base, 0o700, True)
    marker = base / ".cookscodeinc-managed"
    inspect_path(marker, 0o600)
    require(
        marker.read_text().strip() == "cookscodeinc.docker.forgejo",
        "Unexpected project marker",
    )
    compose = base / "compose.yml"
    inspect_path(compose, 0o600)
    args = [
        *DOCKER,
        "compose",
        "--project-directory",
        str(base),
        "--project-name",
        "cookscodeinc-forgejo",
        "-f",
        str(compose),
    ]
    override = base / "compose.override.yml"
    if override.exists() or override.is_symlink():
        inspect_path(override, 0o600)
        args.extend(["-f", str(override)])
    return args


def run(argv: list[str], input_text: str | None = None) -> str:
    """Use bounded subprocesses and never include command output in errors."""
    result = subprocess.run(
        argv,
        input=input_text,
        stdin=None if input_text is not None else subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        env=ENV,
        check=False,
    )
    if result.returncode != 0:
        if "create" in argv:
            raise EnrollmentError("Forgejo account creation command failed")
        if "change-password" in argv:
            raise EnrollmentError("Forgejo bootstrap password reconciliation failed")
        if "list" in argv:
            raise EnrollmentError("Forgejo account listing command failed")
        raise EnrollmentError("Forgejo version command failed")
    return result.stdout


def parse_users(output: str) -> list[tuple[str, str, bool, bool]]:
    """Parse the version-checked native CLI table; reject ambiguous output."""
    lines = [line.split() for line in output.splitlines() if line.strip()]
    require(bool(lines) and lines[0] == HEADER, "Unrecognized user list")
    users = []
    for row in lines[1:]:
        require(
            len(row) == 6
            and row[0].isdigit()
            and all(x in ("true", "false") for x in row[3:]),
            "Unrecognized user list row",
        )
        users.append((row[1], row[2], row[3] == "true", row[4] == "true"))
    require(
        len({u[0].casefold() for u in users}) == len(users), "Duplicate user identity"
    )
    return users


def existing_state(
    users: list[tuple[str, str, bool, bool]], username: str, email: str
) -> str:
    """Only permit first-run initialization or an existing matching active admin."""
    matches = [row for row in users if row[0].casefold() == username.casefold()]
    if matches:
        require(
            matches == [(username, email, True, True)],
            "Existing account differs; no promotion, password reset or email change",
        )
        return "already-initialized"
    require(not users, "Instance already has users; refusing automatic account changes")
    return "initialization-required"


def api(
    port: int,
    credentials: tuple[str, str],
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Use only the authorized loopback service; never follow redirects."""
    username, password = credentials
    require(1024 <= port <= 65535, "Invalid loopback port")
    require(
        method in ("GET", "PATCH")
        and path in ("/api/v1/user", f"/api/v1/admin/users/{username}"),
        "Unexpected administrative endpoint",
    )
    auth = base64.b64encode(f"{username}:{password}".encode()).decode()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request(
            method,
            path,
            body=None if payload is None else json.dumps(payload),
            headers={
                "Authorization": f"Basic {auth}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Connection": "close",
            },
        )
        response = conn.getresponse()
        if response.status != 200:
            if method == "PATCH":
                raise EnrollmentError("New administrator password update failed")
            if response.status in (401, 403):
                raise LoginRejectedError("Administrator login verification failed")
            raise EnrollmentError("Administrator login endpoint unavailable")
        body = response.read(131073)
        require(len(body) <= 131072, "Unexpected administrator response size")
        identity = json.loads(body)
        require(
            isinstance(identity, dict)
            and identity.get("login") == username
            and identity.get("is_admin") is True,
            "Unexpected administrator identity",
        )
        return cast(dict[str, Any], identity)
    finally:
        conn.close()


def initialize(
    base: Path,
    port: int,
    account: tuple[str, str, str],
    version: str,
    reconcile: bool = False,
) -> str:
    """Initialize the designated account or reconcile an authorized bootstrap login."""
    username, email, password = account
    args = project(base)
    with (base / ".cookscodeinc-managed").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        cli = [*args, "exec", "-T", "web", "forgejo"]
        require(
            VERSION.findall(run([*cli, "--version"]))[:1] == [version],
            "Unsupported initialization CLI version",
        )
        config = [
            "--work-path",
            "/var/lib/gitea",
            "--config",
            "/var/lib/gitea/custom/conf/app.ini",
        ]
        users = parse_users(run([*cli, "admin", "user", "list", *config]))
        state = existing_state(users, username, email)
        temporary = secrets.token_urlsafe(36)
        if state == "already-initialized":
            try:
                api(port, (username, password), "GET", "/api/v1/user")
                return state
            except LoginRejectedError:
                require(reconcile, "Administrator login verification failed")
                require(
                    len(users) == 1,
                    "Bootstrap reconciliation requires exactly the intended administrator",
                )
            run(
                [
                    *cli,
                    "admin",
                    "user",
                    "change-password",
                    *config,
                    "--username",
                    username,
                    "--password",
                    temporary,
                    "--must-change-password=false",
                ]
            )
            outcome = "reconciled"
        else:
            run(
                [
                    *cli,
                    "admin",
                    "user",
                    "create",
                    *config,
                    "--username",
                    username,
                    "--email",
                    email,
                    "--admin",
                    "--password",
                    temporary,
                    "--must-change-password=false",
                ]
            )
            outcome = "initialized"
        api(port, (username, temporary), "GET", "/api/v1/user")
        api(
            port,
            (username, temporary),
            "PATCH",
            f"/api/v1/admin/users/{username}",
            {
                "source_id": 0,
                "login_name": username,
                "password": password,
                "must_change_password": False,
            },
        )
        api(port, (username, password), "GET", "/api/v1/user")
        require(
            existing_state(
                parse_users(run([*cli, "admin", "user", "list", *config])),
                username,
                email,
            )
            == "already-initialized",
            "Unexpected account state after native enrollment",
        )
        return outcome


def main() -> None:
    """Run only under the owner-authorized Ansible role; never emit credentials."""
    try:
        require(
            len(sys.argv) == 4 and VERSION.fullmatch(sys.argv[3]) is not None,
            "Require managed project directory, local port and exact version",
        )
        data = json.load(sys.stdin)
        username, email, password = validate_inputs(data)
        reconcile = data.get("reconcile", False)
        require(type(reconcile) is bool, "Invalid reconciliation approval")
        print(
            initialize(
                Path(sys.argv[1]),
                int(sys.argv[2]),
                (username, email, password),
                sys.argv[3],
                reconcile,
            )
        )
    except EnrollmentError as exc:
        # Only literal, deliberately safe messages may be raised by our checks.
        print("Enrollment failed: " + str(exc))
        sys.exit(1)
    except (OSError, subprocess.SubprocessError, http.client.HTTPException):
        print("Enrollment failed: Local deployment or transport operation failed")
        sys.exit(1)
    except (ValueError, TypeError, KeyError):
        print("Enrollment failed: Unexpected input or service response")
        sys.exit(1)


if __name__ == "__main__":
    main()
