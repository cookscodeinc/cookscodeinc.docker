# SPDX-FileCopyrightText: Copyright © 2026, Cook's Code, Inc.
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Write the office's own fields from a Paperclip that a viewer account reads: seats (name, role) and states.

Runs on a timer as an account without a login. The key comes from systemd (LoadCredential=). Nothing else that the
account could read is written: agent and company names, one of three departments, one of the office's states, and an
identity made from a digest of Paperclip's. When Paperclip cannot be read, the company line says so and no state is
written, so the office shows every seat as paused and never an old state.
"""

import argparse
import hashlib
import http.client
import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

MAX_ANSWER = 4194304
MAX_SEATS = 128
RUN_LIMIT = 200
UNREACHABLE = "Paperclip cannot be reached"
REFUSED = "Paperclip refused the key"
NO_COMPANY = "Paperclip shows no company to this office"
DEPARTMENTS = {
    "cto": "engineering",
    "engineer": "engineering",
    "designer": "engineering",
    "devops": "engineering",
    "qa": "engineering",
    "security": "security",
}
RUN_STATES = {
    "queued": "queued",
    "scheduled_retry": "queued",
    "running": "running",
    "succeeded": "succeeded",
    "failed": "failed",
    "interrupted": "failed",
    "timed_out": "expired",
    "cancelled": "cancelled",
}


class RefusedError(Exception):
    """Paperclip answered, and not with what a viewer's key may read."""


def ask(url: str, path: str, key: str) -> Any:
    address = urlsplit(url)
    kind = (
        http.client.HTTPSConnection
        if address.scheme == "https"
        else http.client.HTTPConnection
    )
    connection = kind(address.hostname or "", address.port, timeout=8)
    try:
        connection.request(
            "GET",
            path,
            headers={"Accept": "application/json", "Authorization": f"Bearer {key}"},
        )
        answer = connection.getresponse()
        text = answer.read(MAX_ANSWER + 1)
    finally:
        connection.close()
    if answer.status in (401, 403):
        raise RefusedError(REFUSED)
    if answer.status != 200 or len(text) > MAX_ANSWER:
        raise OSError(UNREACHABLE)
    return json.loads(text)


def plain(value: Any, fallback: str) -> str:
    """A name the office accepts: letters, digits, space and . , ' - (at most 64)."""
    text = re.sub(r"[^A-Za-z0-9 .,'-]+", " ", str(value or ""))
    text = " ".join(text.split()).lstrip(" .,'-")[:64].rstrip()
    return text or fallback


def state(agent: dict[str, Any], run: dict[str, Any] | None) -> str:
    status = agent.get("status")
    if status == "paused":
        return "offline"
    if status == "pending_approval":
        return "awaiting_approval"
    latest = RUN_STATES.get(str(run.get("status"))) if run else None
    if latest:
        return latest
    return {"running": "running", "error": "failed"}.get(str(status), "idle")


def newest(runs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Each agent's run to show: one that runs, else one that waits, else the latest."""

    def rank(run: dict[str, Any]) -> tuple[int, str]:
        live = {"running": 2, "queued": 1, "scheduled_retry": 1}
        return live.get(str(run.get("status")), 0), str(run.get("createdAt") or "")

    chosen: dict[str, dict[str, Any]] = {}
    for run in runs:
        who = str(run.get("agentId"))
        if who not in chosen or rank(run) > rank(chosen[who]):
            chosen[who] = run
    return chosen


def read_office(url: str, key: str, now: int) -> tuple[dict[str, Any], dict[str, Any]]:
    """The registry and the observations, from what Paperclip says now."""
    companies = ask(url, "/api/companies", key)
    if not companies:
        raise RefusedError(NO_COMPANY)
    agents: dict[str, Any] = {}
    observations: dict[str, Any] = {}
    for company in companies:
        base = f"/api/companies/{company['id']}"
        runs = newest(
            ask(url, f"{base}/heartbeat-runs?limit={RUN_LIMIT}&summary=true", key)
        )
        for agent in ask(url, f"{base}/agents", key):
            if agent.get("status") == "terminated" or len(agents) >= MAX_SEATS:
                continue
            seat = hashlib.sha256(str(agent["id"]).encode()).hexdigest()[:16]
            agents[seat] = {
                "name": plain(agent.get("name"), "Agent"),
                "role": DEPARTMENTS.get(str(agent.get("role")), "operations"),
            }
            observations[seat] = {
                "state": state(agent, runs.get(str(agent["id"]))),
                "observed_at": now,
            }
    name = plain(companies[0].get("name"), "Agent office")
    return {"company": name, "agents": agents}, observations


def publish(folder: Path, name: str, data: dict[str, Any]) -> None:
    """Replace one file whole, readable by this account and root only."""
    payload = (json.dumps(data, sort_keys=True) + "\n").encode()
    temporary = folder / f".office-reader-{secrets.token_hex(16)}"
    handle = os.open(
        temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
    )
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(payload)
        os.replace(temporary, folder / name)
    finally:
        temporary.unlink(missing_ok=True)


def known_seats(folder: Path) -> dict[str, Any]:
    """The seats of the last good reading, so that trouble does not empty the office."""
    try:
        agents = json.loads((folder / "registry.json").read_bytes())["agents"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return agents if isinstance(agents, dict) else {}


def run(url: str, folder: Path, key: str, now: int) -> str:
    """One reading; returns the trouble in words, or an empty string."""
    try:
        registry, observations = read_office(url, key, now)
        trouble = ""
    except RefusedError as error:
        trouble = str(error)
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        trouble = UNREACHABLE
    if trouble:
        registry = {"company": trouble, "agents": known_seats(folder)}
        observations = {}
    publish(folder, "registry.json", registry)
    publish(folder, "observations.json", observations)
    return trouble


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--folder", type=Path, required=True)
    args = parser.parse_args()
    key = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "key").read_text().strip()
    trouble = run(args.url, args.folder, key, int(time.time()))
    if trouble:
        print(trouble)


if __name__ == "__main__":
    main()
