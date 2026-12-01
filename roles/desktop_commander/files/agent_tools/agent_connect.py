#!/usr/bin/env python3
"""Noninteractive, local access to explicitly assigned service credentials."""

# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import os
import re
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

LIMIT = 8192
FIELDS = {
    "cloudflare": {"account_id", "api_token"},
    "spaceship": {"api_key", "api_secret"},
    "facebook": {"account_id", "api_token", "api_version"},
    "instagram": {"account_id", "api_token", "api_version"},
}
TOOLS = {"cf": "/usr/local/bin/cf", "wrangler": "/usr/local/bin/wrangler"}


class NoRedirect(HTTPRedirectHandler):
    """Do not forward authentication headers to a redirect destination."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        """Reject redirects."""
        return None


def validate(service: str, value: Any) -> dict[str, str]:
    """Accept only the specified service fields and printable token characters."""
    if service not in FIELDS or not isinstance(value, dict):
        raise ValueError("Invalid service credentials")
    if set(value) != FIELDS[service]:
        raise ValueError("Invalid credential fields")
    for key, item in value.items():
        if not isinstance(item, str):
            raise ValueError("Invalid credential value")
        if key == "account_id":
            pattern = r"[a-f0-9]{32}" if service == "cloudflare" else r"[0-9]{5,30}"
        elif key == "api_version":
            pattern = r"v[0-9]{1,2}\.0"
        elif service in {"facebook", "instagram"}:
            pattern = r"[A-Za-z0-9_+=/.-]{16,2048}"
        else:
            pattern = r"[A-Za-z0-9_+=/.-]{16,512}"
        if not re.fullmatch(pattern, item):
            raise ValueError("Invalid credential value")
    return dict(value)


def request_json(url: str, headers: dict[str, str]) -> Any:
    """Request a fixed HTTPS endpoint without exposing upstream errors."""
    request = Request(url, headers=headers, method="GET")
    try:
        with build_opener(NoRedirect()).open(request, timeout=20) as response:
            raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError("Service response exceeds limit")
        return json.loads(raw)
    except (URLError, OSError, ValueError) as error:
        raise ValueError("Service request failed") from error


def verify_cloudflare(value: dict[str, str]) -> None:
    """Require a valid account-owned Cloudflare token before storing it."""
    checked = validate("cloudflare", value)
    result = request_json(
        "https://api.cloudflare.com/client/v4/accounts/"
        + checked["account_id"]
        + "/tokens/verify",
        {"Authorization": "Bearer " + checked["api_token"]},
    )
    if not (
        isinstance(result, dict)
        and result.get("success") is True
        and isinstance(result.get("result"), dict)
        and result["result"].get("status") == "active"
    ):
        raise ValueError("Cloudflare account token is not active")


def directory(home: Path) -> Path:
    """Require real, current-user-owned configuration directories."""
    config = home / ".config"
    target = config / "cookscodeinc"
    for path in (home, config, target):
        path.mkdir(mode=0o700, exist_ok=True)
        info = path.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o022
            or (path == target and stat.S_IMODE(info.st_mode) != 0o700)
        ):
            raise ValueError("Unsafe credential directory")
    return target


def load(service: str, home: Path) -> dict[str, str]:
    """Read only an owner-only regular file, never a symlink or FIFO."""
    if service not in FIELDS:
        raise ValueError("Unknown service")
    path = directory(home) / (service + ".json")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "r", encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
            or info.st_size > LIMIT
        ):
            raise ValueError("Unsafe credential file")
        return validate(service, json.loads(stream.read(LIMIT + 1)))


def configure(service: str, value: Any, home: Path) -> bool:
    """Verify Cloudflare and atomically replace only the assigned credential."""
    checked = validate(service, value)
    if service == "cloudflare":
        verify_cloudflare(checked)
    target = directory(home) / (service + ".json")
    try:
        current = load(service, home)
    except FileNotFoundError:
        current = None
    if current == checked:
        return False
    fd, name = tempfile.mkstemp(prefix=".credential-", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(checked, stream)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, target)
    finally:
        Path(name).unlink(missing_ok=True)
    return True


def cloudflare_environment(value: dict[str, str]) -> dict[str, str]:
    """Supply the selected credential only to the requested CLI process."""
    checked = validate("cloudflare", value)
    env = os.environ.copy()
    for key in (
        "CF_API_TOKEN",
        "CF_ACCOUNT_ID",
        "CF_API_KEY",
        "CF_EMAIL",
        "CLOUDFLARE_API_KEY",
        "CLOUDFLARE_EMAIL",
        "CLOUDFLARE_API_BASE_URL",
        "CLOUDFLARE_BASE_URL",
        "CF_API_BASE_URL",
        "WRANGLER_API_BASE_URL",
    ):
        env.pop(key, None)
    env.update(
        CLOUDFLARE_API_TOKEN=checked["api_token"],
        CLOUDFLARE_ACCOUNT_ID=checked["account_id"],
        WRANGLER_SEND_METRICS="false",
        CF_SEND_TELEMETRY="0",
        DO_NOT_TRACK="1",
    )
    return env


def availability(value: dict[str, str], domain: str) -> Any:
    """Check a single domain through the read-only registrar API."""
    checked = validate("spaceship", value)
    name = domain.rstrip(".").encode("idna").decode("ascii").lower()
    if len(name) > 253 or not re.fullmatch(
        r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
        r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?",
        name,
    ):
        raise ValueError("Invalid domain name")
    return request_json(
        "https://spaceship.dev/api/v1/domains/" + name + "/available",
        {"X-API-Key": checked["api_key"], "X-API-Secret": checked["api_secret"]},
    )


def main(args: list[str], home: Path) -> int:
    """Dispatch only documented commands; never print credentials."""
    if len(args) < 2 or args[0] not in FIELDS:
        print("Usage: agent-connect SERVICE configure|verify|cf|wrangler|availability")
        return 2
    service, action, *rest = args
    try:
        if action == "configure" and not rest:
            raw = sys.stdin.read(LIMIT + 1)
            if len(raw) > LIMIT:
                raise ValueError("Credential input exceeds limit")
            changed = configure(service, json.loads(raw), home)
            print("changed" if changed else "unchanged")
        elif service == "cloudflare" and action == "verify" and not rest:
            verify_cloudflare(load(service, home))
            print("Cloudflare account token verified")
        elif service == "cloudflare" and action in TOOLS:
            executable = TOOLS[action]
            os.execve(
                executable,
                [executable, *rest],
                cloudflare_environment(load(service, home)),
            )
        elif service == "spaceship" and action == "availability" and len(rest) == 1:
            print(json.dumps(availability(load(service, home), rest[0])))
        else:
            raise ValueError("Unsupported service operation")
    except (OSError, ValueError):
        print(
            "Agent integration failed; check assigned credentials and command.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:], Path.home()))
