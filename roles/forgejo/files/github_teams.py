# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Make the teams of one GitHub organization match the settings. Plan by default; --apply changes.

    github_teams.py SETTINGS.json [--apply]

SETTINGS.json: {"organization": ..., "base_permission": ..., "teams": [...], "never": [...],
"paid_repositories": [...], "paid_allowed": [...], "outside_collaborators": "report" | "forbid", "prune": false,
"backup_file": ...} and optionally "today" (YYYY-MM-DD; the day of the run when left out). A team: name, optional
description, privacy (closed | secret), parent (the name of another team), members and maintainers (logins, or
{"login": ..., "until": ...}), repositories ({"name": ..., "permission": pull | triage | push | maintain | admin}),
until. An entry past its `until` date counts as absent.

One JSON line is printed per difference. The plan changes nothing. --apply makes the additions (create a team,
change its description or privacy, give it a parent, add a member, change a role, give a repository, change a
level). The removals (remove a member, take a repository away, delete a team, move a team away from its parent)
are printed with "removal": true and are made only when "prune" is true; what a change replaces is appended to
backup_file first. Nothing is changed at all, and the run fails, when:
  * the organization's base permission is wider than base_permission;
  * a repository that matches a `never` pattern is given to a team;
  * a paid repository reaches a team (also through a parent) that is neither named for it nor in paid_allowed;
  * a named repository does not exist in the organization;
  * outside_collaborators is "forbid" and the organization has one.
Also printed, and never changed: outside collaborators, invitations, members no team names, and logins that are
not members of the organization (nobody is invited). An owner of the organization is never added to a team,
removed from one or given another role. No repository is deleted and no visibility is changed.
The GitHub token comes from GH_TOKEN (the owner's `gh auth token`); it is never printed. Of a person only the
login is printed.
"""

import datetime
import fnmatch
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
BASE = ["none", "read", "write", "admin"]
LEVELS = ["pull", "triage", "push", "maintain", "admin"]
REMOVALS = ("remove_member", "remove_repository", "delete_team", "change_parent")
REPORTS = ("ok", "owner_not_in_team", "unknown_login", "unnamed_owner", "unnamed_member", "outside_collaborator",
           "invitation")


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


def live(entry: Any, today: str) -> bool:
    """Whether an entry still counts: it has no `until` date, or that date has not passed."""
    return not (isinstance(entry, dict) and entry.get("until")) or str(entry["until"]) >= today


def wanted_teams(settings: dict[str, Any], today: str) -> dict[str, dict[str, Any]]:
    """The teams the settings name today, by name. People are {login in lower case: role}."""
    teams: dict[str, dict[str, Any]] = {}
    for entry in settings["teams"]:
        if not live(entry, today):
            continue
        people: dict[str, str] = {}
        for role, key in (("member", "members"), ("maintainer", "maintainers")):
            for person in entry.get(key) or []:
                if live(person, today):
                    people[(person["login"] if isinstance(person, dict) else person).lower()] = role
        teams[entry["name"]] = {
            "description": entry.get("description"),
            "privacy": entry.get("privacy"),
            "parent": entry.get("parent") or None,
            "people": people,
            "repositories": {
                r["name"]: r.get("permission", "pull") for r in entry.get("repositories") or [] if live(r, today)
            },
        }
    return teams


def ancestors(teams: dict[str, dict[str, Any]], name: str) -> list[str]:
    """The parents of a team, nearest first; stops at a team that is not known or was seen before."""
    found: list[str] = []
    parent = teams[name]["parent"]
    while parent in teams and parent not in found and parent != name:
        found.append(parent)
        parent = teams[parent]["parent"]
    return found


def refusals(settings: dict[str, Any], teams: dict[str, dict[str, Any]]) -> list[str]:
    """What is wrong in the settings themselves; nothing is read from GitHub for this."""
    reasons: list[str] = []
    if not settings["organization"]:
        reasons.append("no organization is set")
    if settings["base_permission"] not in BASE:
        reasons.append(f"base_permission must be one of {BASE}")
    if settings["outside_collaborators"] not in ("report", "forbid"):
        reasons.append("outside_collaborators must be report or forbid")
    names = [entry["name"] for entry in settings["teams"]]
    reasons += [f"team {name} is named twice" for name in sorted({n for n in names if names.count(n) > 1})]
    for name in teams:
        reasons += [f"team {name}: {reason}" for reason in team_refusals(settings, teams, name)]
    return reasons


def team_refusals(settings: dict[str, Any], teams: dict[str, dict[str, Any]], name: str) -> list[str]:
    """What is wrong in one team of the settings: its parent, its privacy, the repositories it is given."""
    reasons: list[str] = []
    team = teams[name]
    parent = team["parent"]
    if parent and (parent not in teams or name in [parent, *ancestors(teams, parent)]):
        reasons.append(f"its parent {parent} is not a named team above it")
    if team["privacy"] not in (None, "closed", "secret"):
        reasons.append("privacy must be closed or secret")
    if team["privacy"] == "secret" and (parent or any(other["parent"] == name for other in teams.values())):
        reasons.append("a team with a parent or a child cannot be secret")
    for repository, permission in team["repositories"].items():
        if permission not in LEVELS:
            reasons.append(f"{repository} has no permission of {LEVELS}")
        if any(fnmatch.fnmatchcase(repository, pattern) for pattern in settings["never"]):
            reasons.append(f"{repository} may never be given to a team")
    paid = {entry["name"]: entry.get("teams") or [] for entry in settings["paid_repositories"]}
    for source in [name, *ancestors(teams, name)]:
        for repository in teams[source]["repositories"]:
            if repository in paid and name not in [*paid[repository], *settings["paid_allowed"]]:
                via = "" if source == name else f" (through its parent {source})"
                reasons.append(f"the paid repository {repository} is not for this team{via}")
    return reasons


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


def level(repository: dict[str, Any]) -> str:
    """The highest permission GitHub shows for a team on a repository."""
    held = repository.get("permissions") or {}
    return next((name for name in reversed(LEVELS) if held.get(name)), "pull")


def read_organization(call: Call, org: str) -> dict[str, Any]:
    """What GitHub has: the base permission, the teams with people and repositories, and the people."""
    base = f"/orgs/{quote(org)}"
    status, meta = call("GET", base, None)
    if status != 200 or meta.get("default_repository_permission") not in BASE:
        raise UnreadableError(f"cannot read the organization's base permission (HTTP {status}); only an owner sees it")
    teams: dict[str, dict[str, Any]] = {}
    for item in pages(call, f"{base}/teams"):
        team = f"{base}/teams/{quote(item['slug'])}"
        people = {p["login"].lower(): "member" for p in pages(call, f"{team}/members?role=member")}
        people |= {p["login"].lower(): "maintainer" for p in pages(call, f"{team}/members?role=maintainer")}
        teams[item["name"]] = {
            "slug": item["slug"],
            "id": item["id"],
            "description": item.get("description") or "",
            "privacy": item.get("privacy"),
            "parent": (item.get("parent") or {}).get("name"),
            "people": people,
            "repositories": {r["name"]: level(r) for r in pages(call, f"{team}/repos")},
        }

    def logins(path: str) -> list[str]:
        return sorted((p.get("login") or "").lower() for p in pages(call, base + path))

    return {
        "base_permission": meta["default_repository_permission"],
        "teams": teams,
        "members": logins("/members"),
        "owners": logins("/members?role=admin"),
        "outside": logins("/outside_collaborators"),
        "invitations": {"pending": logins("/invitations"), "failed": logins("/failed_invitations")},
    }


def github_refusals(call: Call, settings: dict[str, Any], teams: dict[str, dict[str, Any]],
                    now: dict[str, Any]) -> list[str]:
    """What on GitHub forbids any change: a wide base permission, a missing repository, a parent in the way."""
    org = settings["organization"]
    reasons: list[str] = []
    if BASE.index(now["base_permission"]) > BASE.index(settings["base_permission"]):
        reasons.append(f"the organization's base permission is {now['base_permission']}, wider than "
                       f"{settings['base_permission']}: every member would see private repositories")
    for repository in sorted({r for team in teams.values() for r in team["repositories"]}):
        status, found = call("GET", f"/repos/{quote(org)}/{quote(repository)}", None)
        if status != 200 or found.get("name") != repository:  # GitHub also answers for a former name
            reasons.append(f"repository {repository} does not exist in {org} (HTTP {status})")
    if settings["outside_collaborators"] == "forbid":
        reasons += [f"outside collaborator {login}: outside collaborators are forbidden" for login in now["outside"]]
    for name, team in now["teams"].items():
        if team["parent"] in now["teams"] and team["parent"] not in teams and name in teams:
            reasons.append(f"team {team['parent']} is not named but is the parent of the named team {name} on "
                           "GitHub: deleting it would delete both")
    return reasons


def team_actions(name: str, want: dict[str, Any], now: dict[str, Any]) -> list[dict[str, Any]]:
    """The differences of one named team: the team itself, then its people, then its repositories."""
    have = now["teams"].get(name)
    fields = {key: want[key] for key in ("description", "privacy") if want[key] is not None}
    if have is None:
        body = {"name": name, **fields}
        actions = [{"action": "create_team", "team": name, "parent": want["parent"], "body": body}]
        return actions + people_actions(name, want, {}, now) + repository_actions(name, want, {}, now)
    actions = []
    changed = {key: value for key, value in fields.items() if value != have[key]}
    # The parent the team has (or gets, when it has none) goes along with every update; another parent never does.
    parent = want["parent"] if have["parent"] in (None, want["parent"]) else None
    names = sorted([*changed, *(["parent"] if want["parent"] and have["parent"] is None else [])])
    if names:
        previous = {key: have[key] for key in names}
        actions.append({"action": "update_team", "team": name, "changes": names, "parent": parent, "body": changed,
                        "previous": previous})
    if have["parent"] is not None and want["parent"] != have["parent"]:
        actions.append({"action": "change_parent", "team": name, "removal": True, "parent": want["parent"],
                        "previous": {"parent": have["parent"]}})
    actions += people_actions(name, want, have["people"], now)
    actions += repository_actions(name, want, have["repositories"], now)
    return actions or [{"action": "ok", "team": name}]


def people_actions(name: str, want: dict[str, Any], have: dict[str, str], now: dict[str, Any]) -> list[dict[str, Any]]:
    """Who is to be added to a team, given another role or removed. An owner of the organization is only reported."""
    actions: list[dict[str, Any]] = []
    for login, role in want["people"].items():
        person = {"team": name, "login": login}
        if login in now["owners"]:
            if login not in have:
                actions.append({"action": "owner_not_in_team", **person})
        elif login not in now["members"]:
            actions.append({"action": "unknown_login", **person})
        elif login not in have:
            actions.append({"action": "add_member", **person, "role": role})
        elif have[login] != role:
            actions.append({"action": "change_role", **person, "role": role, "previous": {"role": have[login]}})
    # GitHub counts the members of a child team as members of its parent: they are not this team's to remove.
    below = [team["people"] for other, team in now["teams"].items() if name in ancestors(now["teams"], other)]
    for login, role in have.items():
        if login in want["people"] or any(login in people for people in below):
            continue
        if login in now["owners"]:
            actions.append({"action": "unnamed_owner", "team": name, "login": login})
        else:
            actions.append({"action": "remove_member", "team": name, "removal": True, "login": login,
                            "previous": {"role": role}})
    return actions


def repository_actions(name: str, want: dict[str, Any], have: dict[str, str],
                       now: dict[str, Any]) -> list[dict[str, Any]]:
    """Which repositories are to be given to a team, set to another level or taken away."""
    actions: list[dict[str, Any]] = []
    for repository, permission in want["repositories"].items():
        access = {"team": name, "repository": repository, "permission": permission}
        if repository not in have:
            actions.append({"action": "give_repository", **access})
        elif have[repository] != permission:
            actions.append({"action": "change_permission", **access, "previous": {"permission": have[repository]}})
    # GitHub shows a parent's repositories on its children: they are not this team's to take away.
    above = [now["teams"][parent]["repositories"] for parent in (ancestors(now["teams"], name) if have else [])]
    for repository, permission in have.items():
        if repository not in want["repositories"] and not any(repository in held for held in above):
            actions.append({"action": "remove_repository", "team": name, "removal": True, "repository": repository,
                            "previous": {"permission": permission}})
    return actions


def plan(call: Call, settings: dict[str, Any], today: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Every difference between the settings and GitHub, and the teams GitHub has (for apply)."""
    teams = wanted_teams(settings, today)
    reasons = refusals(settings, teams)
    if reasons:
        return [{"action": "refuse", "reason": reason} for reason in reasons], {}
    try:
        now = read_organization(call, settings["organization"])
    except UnreadableError as error:
        return [{"action": "error", "reason": str(error)}], {}
    reasons = github_refusals(call, settings, teams, now)
    if reasons:
        return [{"action": "refuse", "reason": reason} for reason in reasons], {}
    actions: list[dict[str, Any]] = []
    for name in sorted(teams, key=lambda n: len(ancestors(teams, n))):
        actions += team_actions(name, teams[name], now)
    unnamed = [name for name in now["teams"] if name not in teams]
    for name in sorted(unnamed, key=lambda n: -len(ancestors(now["teams"], n))):
        kept = {key: now["teams"][name][key] for key in ("description", "privacy", "parent", "people", "repositories")}
        actions.append({"action": "delete_team", "team": name, "removal": True, "previous": kept})
    named = {login for team in teams.values() for login in team["people"]}
    actions += [{"action": "unnamed_member", "login": login} for login in now["members"]
                if login not in named and login not in now["owners"]]
    actions += [{"action": "outside_collaborator", "login": login} for login in now["outside"]]
    actions += [{"action": "invitation", "state": state, "login": login}
                for state, found in now["invitations"].items() for login in found]
    return actions, now["teams"]


def apply(call: Call, org: str, action: dict[str, Any], known: dict[str, Any]) -> tuple[int, Any]:
    """Make one change. `known` holds slug and id of every team GitHub has, and learns the created ones."""
    kind, name = action["action"], action["team"]
    teams = f"/orgs/{quote(org)}/teams"
    parent = action.get("parent")
    if (kind != "create_team" and name not in known) or (parent and parent not in known):
        return 0, {"message": "its team or its parent was not created"}
    team = f"{teams}/{quote(known[name]['slug'])}" if name in known else ""
    if kind in ("create_team", "update_team", "change_parent"):
        body = dict(action.get("body") or {})
        if parent or kind == "change_parent":
            body["parent_team_id"] = known[parent]["id"] if parent else None
        if kind != "create_team":
            return call("PATCH", team, body)
        status, answer = call("POST", teams, body)
        if status == 201:
            known[name] = {"slug": answer["slug"], "id": answer["id"]}
        return status, answer
    if kind == "delete_team":
        return call("DELETE", team, None)
    if "login" in action:
        membership = f"{team}/memberships/{quote(action['login'])}"
        return call("DELETE", membership, None) if kind == "remove_member" else call(
            "PUT", membership, {"role": action["role"]})
    access = f"{team}/repos/{quote(org)}/{quote(action['repository'])}"
    return call("DELETE", access, None) if kind == "remove_repository" else call(
        "PUT", access, {"permission": action["permission"]})


def run(
    call: Call,
    settings: dict[str, Any],
    do_apply: bool,
    emit: Callable[[dict[str, Any]], None],
    backup: Callable[[dict[str, Any]], None] = lambda record: None,
) -> int:
    """Plan; with do_apply, back up what each change replaces, then make it. Removals only with prune."""
    failures = 0
    actions, known = plan(call, settings, settings.get("today") or datetime.date.today().isoformat())
    for action in actions:
        previous = action.pop("previous", None)
        record = {k: v for k, v in action.items() if k != "body"}
        kind = action["action"]
        if kind in ("refuse", "error"):
            failures += 1
        elif do_apply and kind in REMOVALS and not settings["prune"]:
            record["skipped"] = "prune is off"
        elif do_apply and kind not in REPORTS:
            if previous is not None:
                backup({**record, "previous": previous})
            status, answer = apply(call, settings["organization"], action, known)
            record["status"] = status
            if status not in (200, 201, 204):
                failures += 1
                if isinstance(answer, dict):
                    record["error"] = answer.get("message", "")
                    record["errors"] = answer.get("errors", [])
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
