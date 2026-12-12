#!/usr/bin/python3
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Make the GitHub repositories match the Forgejo repository list. Plan by default; --apply changes.

    github_repos.py SETTINGS.json [--apply]

SETTINGS.json: {"repositories": [...], "only": ["owner/repo", ...], "create_private": true, "public":
["owner/repo", ...]}. "repositories" is
ansible-config's forgejo_repositories as is ({namespace, repository, previous_names, previous_owner}; {"name":
"owner/repo", ...} works too); "only", when given, limits the run to those names (the ones published to GitHub).
For each listed repository:
  * already on GitHub under its listed owner and name: nothing;
  * on GitHub under a previous name (previous_names, same owner): rename it;
  * on GitHub under its previous owner (previous_owner, same name): transfer it to the listed owner;
  * nowhere on GitHub: create it empty, private (create_private) or public; a name in "public" is created
    public;
  * on GitHub, private, and named in "public": make it public (the only visibility change it ever makes);
  * under its listed name and also still under a previous name or owner: stop, change nothing for it.
GitHub keeps a renamed or transferred repository's history, issues, pull requests and stars and redirects the old
name. Never deletes a repository, never makes a repository private, never changes an existing repository's
settings other than making a repository named in "public" public, never pushes.
Repository contents are published separately (github-publish). The GitHub token comes from GH_TOKEN (the owner's
`gh auth token`); it is never printed. Exit status 0 only when every repository was read (and, with --apply,
changed and proved) without error.
"""

import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

API = "https://api.github.com"
Call = Callable[[str, str, dict[str, Any] | None], tuple[int, Any]]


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


def lookup(call: Call, full_name: str) -> dict[str, Any] | None:
    """GitHub's record of `full_name` if it exists under exactly that name (a redirect from an old name to another
    repository does not count), else None. Raises on any other answer."""
    status, data = call("GET", f"/repos/{full_name}", None)
    if status == 404:
        return None
    if status != 200 or not isinstance(data, dict):
        raise RuntimeError(f"GitHub HTTP {status} reading {full_name}")
    actual = str(data.get("full_name", ""))
    return data if actual.lower() == full_name.lower() else None


def where(call: Call, full_name: str) -> str | None:
    """The repository's real full name if `full_name` exists on GitHub under exactly that name, else None."""
    data = lookup(call, full_name)
    return str(data["full_name"]) if data else None


def plan_one(
    call: Call, entry: dict[str, Any], private: bool, public: frozenset[str] | set[str] = frozenset()
) -> dict[str, Any]:
    target = entry["name"]
    owner, name = target.split("/", 1)
    found = lookup(call, target)
    if found:
        olds = [o for o in candidates(entry) if where(call, o)]
        if olds:
            return {"repository": target, "action": "conflict", "also": olds}
        if target in public and found.get("private") is True:
            return {"repository": target, "action": "make-public"}
        return {"repository": target, "action": "none"}
    for old in candidates(entry):
        if where(call, old):
            old_owner, old_name = old.split("/", 1)
            action = "transfer" if old_owner.lower() != owner.lower() else "rename"
            return {"repository": target, "action": action, "from": old}
    return {"repository": target, "action": "create", "private": private and target not in public}


def candidates(entry: dict[str, Any]) -> list[str]:
    owner, name = entry["name"].split("/", 1)
    olds = [f"{owner}/{previous}" for previous in entry.get("previous_names") or []]
    if entry.get("previous_owner"):
        olds.append(f"{entry['previous_owner']}/{name}")
    return olds


def apply_one(call: Call, step: dict[str, Any], login: str) -> None:
    target = step["repository"]
    owner, name = target.split("/", 1)
    if step["action"] == "rename":
        status, _ = call("PATCH", f"/repos/{step['from']}", {"name": name})
        if status != 200:
            raise RuntimeError(f"GitHub HTTP {status} renaming {step['from']}")
    elif step["action"] == "transfer":
        status, _ = call("POST", f"/repos/{step['from']}/transfer", {"new_owner": owner, "new_name": name})
        if status not in (200, 201, 202):
            raise RuntimeError(f"GitHub HTTP {status} transferring {step['from']}")
    elif step["action"] == "create":
        path = "/user/repos" if owner.lower() == login.lower() else f"/orgs/{owner}/repos"
        status, _ = call("POST", path, {"name": name, "private": step["private"], "auto_init": False})
        if status != 201:
            raise RuntimeError(f"GitHub HTTP {status} creating {target}")
    elif step["action"] == "make-public":
        status, _ = call("PATCH", f"/repos/{target}", {"private": False})
        if status != 200:
            raise RuntimeError(f"GitHub HTTP {status} making {target} public")
        found = lookup(call, target)
        if not found or found.get("private") is not False:
            raise RuntimeError(f"{target} is still private after making it public")
        return
    else:
        return
    if not where(call, target):
        raise RuntimeError(f"{target} is not on GitHub after the {step['action']}")


def normalize(entry: dict[str, Any]) -> dict[str, Any]:
    """One list item as {name, previous_names, previous_owner}, from either the Forgejo list's shape or name."""
    name = entry.get("name") or f"{entry['namespace']}/{entry['repository']}"
    return {"name": name, "previous_names": list(entry.get("previous_names") or []),
            "previous_owner": entry.get("previous_owner") or ""}


def run(call: Call, settings: dict[str, Any], apply: bool, out: Any = sys.stdout) -> int:
    private = bool(settings.get("create_private", True))
    public = set(settings.get("public") or [])
    failures = 0
    login = ""
    if apply:
        status, me = call("GET", "/user", None)
        if status != 200 or not isinstance(me, dict) or not me.get("login"):
            print(json.dumps({"error": f"GitHub HTTP {status} reading the signed-in account"}), file=out)
            return 1
        login = str(me["login"])
    only = settings.get("only")
    for entry in map(normalize, settings.get("repositories", [])):
        if only is not None and entry["name"] not in only:
            continue
        try:
            step = plan_one(call, entry, private, public)
            if step["action"] == "conflict":
                failures += 1
            elif apply and step["action"] != "none":
                apply_one(call, step, login)
                step["done"] = True
        except RuntimeError as error:
            step = {"repository": entry.get("name"), "action": "error", "error": str(error)}
            failures += 1
        print(json.dumps(step), file=out)
    return 1 if failures else 0


def main(argv: list[str]) -> int:
    if not argv or argv[0].startswith("-"):
        print(__doc__, file=sys.stderr)
        return 2
    settings = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    token = os.environ.get("GH_TOKEN", "")
    if not token:
        print("GH_TOKEN is not set (run through bin/example-repos, which uses your gh login).", file=sys.stderr)
        return 2
    return run(http_call(token), settings, "--apply" in argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
