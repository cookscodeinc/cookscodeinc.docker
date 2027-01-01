# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Make the details and settings of GitHub repositories match the settings. Plan by default; --apply changes.

    github_details.py SETTINGS.json [--apply]

SETTINGS.json: {"every": {...}, "repositories": [{"name": "owner/name", ...}], "visibility_changes": [...],
"backup_file": ...}. `every` holds what is the same in all repositories; a repository's own entry adds to it and
wins. What can be named:
  description, homepage (text); topics (a list);
  visibility (public or private);
  has_issues, has_projects, has_wiki, has_discussions, has_sponsorships, is_template, allow_forking,
  web_commit_signoff_required (true or false);
  allow_squash_merge, allow_merge_commit, allow_rebase_merge, allow_auto_merge, allow_update_branch,
  delete_branch_on_merge (true or false);
  squash_merge_commit_title (PR_TITLE, COMMIT_OR_PR_TITLE), squash_merge_commit_message (PR_BODY,
  COMMIT_MESSAGES, BLANK), merge_commit_title (PR_TITLE, MERGE_MESSAGE), merge_commit_message (PR_BODY, PR_TITLE,
  BLANK);
  vulnerability_alerts, automated_security_fixes, secret_scanning, secret_scanning_push_protection (true or
  false);
  archived (true or false).
What is not named is left as GitHub has it.

One JSON line is printed per difference: "set_details" (the plain details of one repository, with what each was
and becomes), "set_topics", "set_sponsorships", "set_alerts", "set_scanning", "set_visibility" and
"set_archived". A repository without a line prints "ok". Everything above that GitHub holds and the settings do
not name is printed as "unnamed": one line per repository, whose "github" holds each such detail with GitHub's
value, always in the same order (a text or a topic list only when it is not empty; a switch or a choice also
when it is false). That is what a person copies into the settings of that repository, so that a repository
made again gets everything back. An unnamed detail is never changed, and one that cannot be read is left out
without an error. The plan changes nothing. --apply appends
what each change replaces to backup_file and then makes it.
A repository's visibility is changed only in a direction that `visibility_changes` names ("to_public",
"to_private"); otherwise the line is printed with "skipped" and nothing is changed. It is changed last, after
the other details of that repository.
GitHub refuses a change of automated_security_fixes while vulnerability_alerts is off. So vulnerability_alerts
is turned on before automated_security_fixes, and automated_security_fixes is turned off before
vulnerability_alerts.
GitHub refuses most changes to an archived repository. So `archived: false` is made first and alone, before the
other changes of that repository, and `archived: true` last and alone, after all of them (after the visibility
too). While a repository is archived on GitHub and the settings do not un-archive it, every other difference of
it is printed with "skipped": "archived" and not made; that is not a failure. Archiving deletes nothing and is
undone by `archived: false`.
Nothing is changed at all, and the run fails, when the settings name something this program does not set (for
example the name, the owner or the default branch), give the wrong kind of value, or name a topic GitHub would
refuse. A repository that cannot be read is an error; the others go on.
Never changed: a repository's name, owner, default branch, branches, teams or secrets.
No repository is created or deleted.
The GitHub token comes from GH_TOKEN (the owner's `gh auth token`); it is never printed.
"""

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

API = "https://api.github.com"
Call = Callable[[str, str, dict[str, Any] | None], tuple[int, Any]]
TEXTS = ("description", "homepage")
SWITCHES = ("has_issues", "has_projects", "has_wiki", "has_discussions", "is_template", "allow_forking",
            "web_commit_signoff_required", "allow_squash_merge", "allow_merge_commit", "allow_rebase_merge",
            "allow_auto_merge", "allow_update_branch", "delete_branch_on_merge")
CHOICES = {
    "squash_merge_commit_title": ("PR_TITLE", "COMMIT_OR_PR_TITLE"),
    "squash_merge_commit_message": ("PR_BODY", "COMMIT_MESSAGES", "BLANK"),
    "merge_commit_title": ("PR_TITLE", "MERGE_MESSAGE"),
    "merge_commit_message": ("PR_BODY", "PR_TITLE", "BLANK"),
}
PLAIN = (*TEXTS, *SWITCHES, *CHOICES)  # one call sets all of these
ALERTS = {"vulnerability_alerts": "/vulnerability-alerts", "automated_security_fixes": "/automated-security-fixes"}
SCANNING = ("secret_scanning", "secret_scanning_push_protection")
VISIBILITY = ("public", "private")
DIRECTIONS = ("to_public", "to_private")
KNOWN = (*PLAIN, "topics", "visibility", "has_sponsorships", *ALERTS, *SCANNING, "archived")
TOPIC = re.compile(r"[a-z0-9][a-z0-9-]{0,49}")
MOST_TOPICS = 20
DONE = (200, 204)
READ_SPONSORSHIPS = "query($id: ID!) { node(id: $id) { ... on Repository { hasSponsorshipsEnabled } } }"
SET_SPONSORSHIPS = (
    "mutation($id: ID!, $on: Boolean!) { updateRepository(input: {repositoryId: $id, hasSponsorshipsEnabled: $on})"
    " { repository { hasSponsorshipsEnabled } } }"
)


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


def path_of(name: str) -> str:
    owner, _, repository = name.partition("/")
    return f"/repos/{urllib.parse.quote(owner, safe='')}/{urllib.parse.quote(repository, safe='')}"


def wanted(settings: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Per repository: the details of `every`, then its own."""
    every = settings.get("every") or {}
    return {
        str(entry["name"]): {**every, **{key: value for key, value in entry.items() if key != "name"}}
        for entry in settings.get("repositories") or []
    }


def wrong(key: str, value: Any) -> str:
    """Why a detail's value cannot be used; empty when it can."""
    if key not in KNOWN:
        return "is not something this program sets"
    if key in TEXTS:
        return "" if isinstance(value, str) else "must be text"
    if key in CHOICES:
        return "" if value in CHOICES[key] else f"must be one of {', '.join(CHOICES[key])}"
    if key == "visibility":
        return "" if value in VISIBILITY else "must be public or private"
    if key == "topics":
        if not isinstance(value, list) or not all(isinstance(topic, str) for topic in value):
            return "must be a list of topics"
        bad = sorted(topic for topic in value if not TOPIC.fullmatch(topic))
        if bad:
            return f"names a topic GitHub refuses (small letters, digits and hyphens, at most 50): {', '.join(bad)}"
        return f"names more than {MOST_TOPICS} topics" if len(set(value)) > MOST_TOPICS else ""
    return "" if isinstance(value, bool) else "must be true or false"


def refusals(settings: dict[str, Any]) -> list[str]:
    found = []
    names = [str(entry.get("name", "")) for entry in settings.get("repositories") or []]
    found += [f"{name or 'a repository'}: the name must be owner/name" for name in names if name.count("/") != 1
              or not all(name.split("/"))]
    found += [f"{name}: named twice" for name in sorted({name for name in names if names.count(name) > 1})]
    found += [f"visibility_changes: {direction} is not one of {', '.join(DIRECTIONS)}"
              for direction in settings.get("visibility_changes") or [] if direction not in DIRECTIONS]
    for key, value in (settings.get("every") or {}).items():
        if wrong(key, value):
            found.append(f"every: {key} {wrong(key, value)}")
    for entry in settings.get("repositories") or []:
        for key, value in entry.items():
            if key != "name" and wrong(key, value):
                found.append(f"{entry.get('name')}: {key} {wrong(key, value)}")
    return found


def sponsorships(call: Call, node: str) -> bool | None:
    status, answer = call("POST", "/graphql", {"query": READ_SPONSORSHIPS, "variables": {"id": node}})
    if status != 200 or not isinstance(answer, dict) or answer.get("errors"):
        return None
    return bool(((answer.get("data") or {}).get("node") or {}).get("hasSponsorshipsEnabled"))


def alerts(call: Call, name: str, key: str) -> bool | None:
    """Whether GitHub's alerts (or its automated fixes) are on; None when that cannot be read."""
    status, answer = call("GET", path_of(name) + ALERTS[key], None)
    if status == 404:
        return False
    if status == 204:
        return True
    if status == 200:
        return bool(answer.get("enabled", True)) if isinstance(answer, dict) else True
    return None


def plain_value(now: dict[str, Any], key: str) -> Any:
    return (now.get(key) or "") if key in TEXTS else now.get(key)


def unnamed(call: Call, name: str, now: dict[str, Any], want: dict[str, Any]) -> list[dict[str, Any]]:
    """One line with what GitHub holds and the settings do not name, in the order of KNOWN; what cannot be read
    is left out, and there is no line when nothing is left."""
    found: dict[str, Any] = {}
    for key in KNOWN:
        if key in want:
            continue
        if key in TEXTS:
            has = now.get(key) or None
        elif key == "topics":
            has = sorted(now.get("topics") or []) or None
        elif key == "has_sponsorships":
            has = sponsorships(call, str(now.get("node_id") or ""))
        elif key in ALERTS:
            has = alerts(call, name, key)
        elif key in SCANNING:
            held = ((now.get("security_and_analysis") or {}).get(key) or {}).get("status")
            has = held == "enabled" if held in ("enabled", "disabled") else None
        else:
            has = now.get(key)
        if has is not None:
            found[key] = has
    return [{"action": "unnamed", "repository": name, "github": found}] if found else []


def repository_actions(call: Call, name: str, want: dict[str, Any]) -> list[dict[str, Any]]:
    status, now = call("GET", path_of(name), None)
    if status != 200 or not isinstance(now, dict):
        return [{"action": "error", "repository": name, "reason": f"cannot read the repository (HTTP {status})"}]
    actions: list[dict[str, Any]] = []
    changes = {key: {"from": plain_value(now, key), "to": want[key]}
               for key in PLAIN if key in want and plain_value(now, key) != want[key]}
    if changes:
        actions.append({"action": "set_details", "repository": name, "changes": changes})
    topics = sorted(now.get("topics") or [])
    if "topics" in want and sorted(set(want["topics"])) != topics:
        actions.append({"action": "set_topics", "repository": name, "from": topics, "to": sorted(set(want["topics"]))})
    if "has_sponsorships" in want:
        shown = sponsorships(call, str(now.get("node_id") or ""))
        if shown is None:
            actions.append({"action": "error", "repository": name, "reason": "cannot read the sponsorships switch"})
        elif shown != want["has_sponsorships"]:
            actions.append({"action": "set_sponsorships", "repository": name, "from": shown,
                            "to": want["has_sponsorships"], "node": now["node_id"]})
    first = len(actions)
    for key in ALERTS:
        if key in want:
            on = alerts(call, name, key)
            if on is None:
                actions.append({"action": "error", "repository": name, "reason": f"cannot read {key}"})
            elif on != want[key]:
                change = {"action": "set_alerts", "repository": name, "detail": key, "from": on, "to": want[key]}
                actions.insert(len(actions) if want[key] else first, change)
    for key in SCANNING:
        if key in want:
            held = ((now.get("security_and_analysis") or {}).get(key) or {}).get("status")
            if held not in ("enabled", "disabled"):
                actions.append({"action": "error", "repository": name, "reason": f"cannot read {key}"})
            elif (held == "enabled") != want[key]:
                actions.append({"action": "set_scanning", "repository": name, "detail": key,
                                "from": held == "enabled", "to": want[key]})
    if "visibility" in want and now.get("visibility") != want["visibility"]:
        actions.append({"action": "set_visibility", "repository": name, "from": now.get("visibility"),
                        "to": want["visibility"]})
    archived = bool(now.get("archived"))
    if "archived" in want and want["archived"] != archived:
        change = {"action": "set_archived", "repository": name, "from": archived, "to": want["archived"]}
        actions.insert(0 if archived else len(actions), change)
    elif archived:
        for action in actions:
            if action["action"].startswith("set_"):
                action["skipped"] = "archived"
    actions += unnamed(call, name, now, want)
    return actions or [{"action": "ok", "repository": name}]


def plan(call: Call, settings: dict[str, Any]) -> list[dict[str, Any]]:
    problems = refusals(settings)
    if problems:
        return [{"action": "refuse", "reason": reason} for reason in problems]
    return [action for name, want in wanted(settings).items() for action in repository_actions(call, name, want)]


def apply(call: Call, action: dict[str, Any]) -> tuple[int, Any]:
    kind, base = action["action"], path_of(action["repository"])
    if kind == "set_details":
        return call("PATCH", base, {key: change["to"] for key, change in action["changes"].items()})
    if kind == "set_topics":
        return call("PUT", base + "/topics", {"names": action["to"]})
    if kind == "set_alerts":
        return call("PUT" if action["to"] else "DELETE", base + ALERTS[action["detail"]], None)
    if kind == "set_scanning":
        status = "enabled" if action["to"] else "disabled"
        return call("PATCH", base, {"security_and_analysis": {action["detail"]: {"status": status}}})
    if kind == "set_visibility":
        return call("PATCH", base, {"visibility": action["to"]})
    if kind == "set_archived":
        return call("PATCH", base, {"archived": action["to"]})
    status, answer = call("POST", "/graphql", {"query": SET_SPONSORSHIPS,
                                                "variables": {"id": action["node"], "on": action["to"]}})
    if status == 200 and isinstance(answer, dict) and answer.get("errors"):
        return 422, {"message": "; ".join(str(e.get("message", "")) for e in answer["errors"])}
    return status, answer


def run(
    call: Call,
    settings: dict[str, Any],
    do_apply: bool,
    emit: Callable[[dict[str, Any]], None],
    backup: Callable[[dict[str, Any]], None] = lambda record: None,
) -> int:
    """Plan; with do_apply, back up what each change replaces, then make it."""
    failures = 0
    allowed = settings.get("visibility_changes") or []
    for action in plan(call, settings):
        record = {key: value for key, value in action.items() if key != "node"}
        kind = action["action"]
        if kind in ("refuse", "error"):
            failures += 1
        elif "skipped" in action:
            pass  # a repository that stays archived: printed, not made
        elif kind == "set_visibility" and f"to_{action['to']}" not in allowed:
            record["skipped"] = f"visibility_changes does not name to_{action['to']}"
        elif do_apply and kind.startswith("set_"):
            backup(record)
            status, answer = apply(call, action)
            record["status"] = status
            if status not in DONE:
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
    backup_file = Path(settings["backup_file"]) if do_apply else None

    def save(record: dict[str, Any]) -> None:
        assert backup_file is not None
        with backup_file.open("a", encoding="utf-8") as out:
            out.write(json.dumps(record) + "\n")

    failures = run(http_call(token), settings, do_apply, lambda r: print(json.dumps(r), flush=True), save)
    if backup_file is not None and backup_file.exists():
        print(json.dumps({"action": "backup", "file": str(backup_file)}), flush=True)
    print(json.dumps({"action": "done", "applied": do_apply, "failures": failures}), flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
