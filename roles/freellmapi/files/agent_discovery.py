# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only model discovery from the dedicated private agent network."""

from __future__ import annotations

import json
import os
import pwd
import re
import stat
import sys
from pathlib import Path
from typing import Any
from urllib import error, request

URL = "http://freellmapi:3001/v1/models?execution_status=ready"
MAX_BYTES = 2 * 1024 * 1024
KEY_PATTERN = re.compile(r"sk-cp-[A-Za-z0-9_-]{16,256}\Z")
MODEL_PATTERN = re.compile(r"[A-Za-z0-9_.:/@+-]{1,200}\Z")


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(  # noqa: PLR0913, PLR0917 - standard urllib override
        self,
        req: Any,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        raise ValueError("Unexpected gateway redirect")


def read_token(path: Path) -> str:
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError("Noncanonical client key path")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
        ):
            raise ValueError("Require owner-only regular client key")
        raw = stream.read(513)
    if len(raw) > 512:
        raise ValueError("Client key too large")
    token = raw.decode("ascii").removesuffix("\n")
    if not KEY_PATTERN.fullmatch(token):
        raise ValueError("Dedicated client-profile key required")
    return token


def unique_object(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def clean_inventory(payload: object) -> list[str]:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("Unexpected gateway model inventory")
    rows = payload["data"]
    if len(rows) > 4096:
        raise ValueError("Too many model entries")
    result: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise TypeError("Invalid model row")
        name = row.get("id")
        if row.get("execution_status") != "ready":
            continue
        if not isinstance(name, str) or not MODEL_PATTERN.fullmatch(name):
            continue
        kind = name.lower().split(":", 1)[0]
        if kind in {"auto", "fusion"}:
            continue
        if name in result:
            raise ValueError("Duplicate model identity")
        result.add(name)
    return sorted(result)


def inventory(token: str) -> list[str]:
    if not KEY_PATTERN.fullmatch(token):
        raise ValueError("Dedicated client-profile key required")
    opener = request.build_opener(request.ProxyHandler({}), NoRedirect())
    req = request.Request(
        URL,
        headers={"Authorization": "Bearer " + token, "Accept": "application/json"},
        method="GET",
    )
    with opener.open(req, timeout=10) as response:
        if response.status != 200:
            raise ValueError("Unexpected gateway status")
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Model inventory too large")
    return clean_inventory(json.loads(raw, object_pairs_hook=unique_object))


def main() -> int:
    try:
        if os.getuid() == 0 or os.geteuid() != os.getuid():
            raise ValueError("Require dedicated unprivileged agent")
        home = Path(pwd.getpwuid(os.getuid()).pw_dir)
        path = home / ".config/cookscodeinc/agent-worker/freellmapi.key"
        models = inventory(read_token(path))
    except (OSError, ValueError, TypeError, error.URLError):
        print("Gateway discovery failed; no inference attempted.", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "ready_model_ids": models,
                "free_route_verified": False,
                "inference_performed": False,
                "worker_authorized": False,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
