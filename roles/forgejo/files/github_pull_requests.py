# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Close the stale pull requests of listed authors on GitHub and remove their branches. Plan by default; --apply changes.

    github_pull_requests.py SETTINGS.json [--apply]

SETTINGS.json: {"organization": ..., "repositories": [...], "authors": [...], "branch_prefixes": [...],
"opened_before": "YYYY-MM-DDTHH:MM:SSZ"}.

A pull request is stale, and only then touched, when all of this holds:
  * it is open;
  * it was opened by one of `authors` (for example "dependabot[bot]");
  * its branch is in the same repository (not in a fork) and starts with one of `branch_prefixes`;
  * it was opened before `opened_before` (UTC).
One JSON line is printed per pull request. The plan changes nothing. --apply closes each stale pull request and
then removes its branch; the branch's last commit is printed first, so the branch can be made again. A branch is
removed only after its pull request was closed. Every other open pull request is printed with "action": "keep"
and the reason, and is never changed: another author, a fork, another branch name, or opened at or after
`opened_before`. No repository, no other branch and no setting is changed.
Nothing is changed at all, and the run fails, when `opened_before` is missing or not a UTC time in the form
above, when `authors` or `branch_prefixes` is empty, or when a named repository cannot be read.
GitHub keeps the commits of a closed pull request reachable by its number; this program cannot remove those.
The GitHub token comes from GH_TOKEN (the owner's `gh auth token`); it is never printed.
"""

import datetime
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

API = "https://api.github.com"
Call = Callable[[str, str, dict[str, Any] | None], tuple[int, Any]]
MOMENT = "%Y-%m-%dT%H:%M:%SZ"
CHANGES = ("close_pull_request", "delete_branch")
GONE = (404, 422)  # GitHub's answers for a branch that is no longer there


class UnreadableError(Exception):
    """GitHub did not answer a read."""


def http_call(token: str) -> Call:
    def call(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        request = urllib.request.Request(
            API + path,
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
                return response.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as error:
            raw = error.read()
            try:
                return error.code, json.loads(raw) if raw else None
            except ValueError:
                return error.code, None

    return call


def quote(value: str) -> str:
    return urllib.parse.quote(value, safe="")


def pages(call: Call, path: str) -> list[dict[str, Any]]:
    """Every item of a list GitHub answers in pages."""
    items: list[dict[str, Any]] = []
    page = 1
    while True:
        status, answer = call("GET", f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}", None)
        if status != 200 or not isinstance(answer, list):
            raise UnreadableError(f"cannot read {path} (HTTP {status})")
        items += answer
        if len(answer) < 100:
            return items
        page += 1


def refusals(settings: dict[str, Any]) -> list[str]:
    """Why nothing may be done with these settings."""
    found = []
    try:
        datetime.datetime.strptime(str(settings.get("opened_before") or ""), MOMENT)
    except ValueError:
        found.append("opened_before must be a UTC time such as 2030-01-31T00:00:00Z")
    for name in ("authors", "branch_prefixes"):
        values = settings.get(name)
        if not isinstance(values, list) or not values or not all(isinstance(v, str) and v for v in values):
            found.append(f"{name} must name at least one value")
    return found


def kept(settings: dict[str, Any], repository: str, pull: dict[str, Any]) -> str:
    """Why a pull request is not stale; empty when it is."""
    head = pull.get("head") or {}
    branch = str(head.get("ref") or "")
    if ((pull.get("user") or {}).get("login") or "") not in settings["authors"]:
        return "another author"
    if ((head.get("repo") or {}).get("full_name") or "").lower() != f"{settings['organization']}/{repository}".lower():
        return "its branch is in another repository"
    if not any(branch.startswith(prefix) for prefix in settings["branch_prefixes"]):
        return "another branch name"
    if str(pull.get("created_at") or "") >= settings["opened_before"]:
        return "opened at or after opened_before"
    return ""


def plan(call: Call, settings: dict[str, Any]) -> list[dict[str, Any]]:
    problems = refusals(settings)
    if problems:
        return [{"action": "refuse", "reason": reason} for reason in problems]
    actions: list[dict[str, Any]] = []
    org = settings["organization"]
    for repository in settings.get("repositories") or []:
        try:
            pulls = pages(call, f"/repos/{quote(org)}/{quote(repository)}/pulls?state=open")
        except UnreadableError as error:
            actions.append({"action": "error", "repository": repository, "reason": str(error)})
            continue
        for pull in sorted(pulls, key=lambda item: int(item["number"])):
            record = {"repository": repository, "number": int(pull["number"])}
            reason = kept(settings, repository, pull)
            if reason:
                actions.append({"action": "keep", **record, "reason": reason})
                continue
            head = pull["head"]
            actions.append({"action": "close_pull_request", **record, "opened": pull["created_at"]})
            actions.append({"action": "delete_branch", **record, "branch": head["ref"], "sha": head.get("sha", "")})
    return actions


def apply(call: Call, org: str, action: dict[str, Any]) -> tuple[int, Any]:
    base = f"/repos/{quote(org)}/{quote(action['repository'])}"
    if action["action"] == "close_pull_request":
        return call("PATCH", f"{base}/pulls/{action['number']}", {"state": "closed"})
    return call("DELETE", f"{base}/git/refs/heads/{urllib.parse.quote(action['branch'], safe='/')}", None)


def run(call: Call, settings: dict[str, Any], do_apply: bool, emit: Callable[[dict[str, Any]], None]) -> int:
    """Plan; with do_apply, close each stale pull request and then remove its branch."""
    failures = 0
    closed: set[tuple[str, int]] = set()
    for action in plan(call, settings):
        record = dict(action)
        kind = action["action"]
        key = (str(action.get("repository")), int(action.get("number", 0)))
        if kind in ("refuse", "error"):
            failures += 1
        elif do_apply and kind == "delete_branch" and key not in closed:
            record["skipped"] = "its pull request was not closed"
        elif do_apply and kind in CHANGES:
            status, answer = apply(call, settings["organization"], action)
            record["status"] = status
            if kind == "close_pull_request" and status == 200:
                closed.add(key)
            elif kind == "delete_branch" and status in GONE:
                record["note"] = "the branch was already gone"
            elif status != 204:
                failures += 1
                if isinstance(answer, dict):
                    record["error"] = answer.get("message", "")
        emit(record)
    return failures


def main(argv: list[str]) -> int:
    if not argv or argv[0].startswith("-"):
        print(__doc__, file=sys.stderr)
        return 2
    settings = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    token = os.environ.get("GH_TOKEN", "").strip()
    if not token:
        print("GH_TOKEN is empty: run `gh auth login`.", file=sys.stderr)
        return 2
    do_apply = "--apply" in argv[1:]
    failures = run(http_call(token), settings, do_apply, lambda r: print(json.dumps(r), flush=True))
    print(json.dumps({"action": "done", "applied": do_apply, "failures": failures}), flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
