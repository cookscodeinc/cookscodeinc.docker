# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Give every public GitHub repository the same managed branch ruleset. Plan by default; --apply changes.

    github_rules.py SETTINGS.json [--apply]

SETTINGS.json: {"repositories": [...], "exceptions": [...], "ruleset": {...}, "branches": [...], "backup_file": ...},
and optionally "extra_rulesets": [{...}, ...].
With --apply, everything a change replaces (old rulesets, classic protection) is appended to backup_file first.
For each repository that is public and not an exception:
  * create or update the managed ruleset (matched by name) to exactly the settings;
  * any other active branch ruleset that targets the managed branches is never deleted: one that covers only
    those branches is disabled (re-enable it from the GitHub settings page); one that also covers other
    branches (such as cla-signatures) is narrowed by excluding the managed branches, so it keeps protecting
    the rest;
  * remove classic branch protection on the managed branches, which the ruleset replaces;
  * create or update each extra ruleset (matched by name) to exactly its settings. An extra ruleset protects a
    branch the managed ruleset cannot cover, such as cla-signatures, where a check writes directly and a pull
    request cannot be required. An extra ruleset that names a managed branch is an error.
Private repositories are reported and skipped (GitHub's free plan has no rulesets for them; Forgejo enforces).
The GitHub token comes from GH_TOKEN (the owner's `gh auth token`); it is never printed.
"""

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


def normalize(ruleset: dict[str, Any], like: dict[str, Any] | None = None) -> dict[str, Any]:
    """The comparable part of a ruleset. With `like`, rule parameters are reduced to the keys `like` sets,
    because GitHub fills in defaults for parameters that were not sent."""
    keys = {r["type"]: set((r.get("parameters") or {}).keys()) for r in (like or ruleset).get("rules", [])}

    def params(rule: dict[str, Any]) -> dict[str, Any]:
        values = rule.get("parameters") or {}
        return {k: v for k, v in values.items() if like is None or k in keys.get(rule["type"], set())}

    rules = sorted(
        ({"type": r["type"], "parameters": params(r)} for r in ruleset.get("rules", [])),
        key=lambda r: r["type"],
    )
    ref = (ruleset.get("conditions") or {}).get("ref_name") or {}
    bypass = sorted(
        (
            {"actor_id": b.get("actor_id"), "actor_type": b.get("actor_type"), "bypass_mode": b.get("bypass_mode")}
            for b in ruleset.get("bypass_actors") or []
        ),
        key=lambda b: (str(b["actor_type"]), str(b["actor_id"])),
    )
    return {
        "target": ruleset.get("target"),
        "enforcement": ruleset.get("enforcement"),
        "include": sorted(ref.get("include") or []),
        "exclude": sorted(ref.get("exclude") or []),
        "rules": rules,
        "bypass_actors": bypass,
    }


def managed_refs(branches: list[str], default_branch: str) -> set[str]:
    names = {f"refs/heads/{b}" for b in branches}
    if default_branch in branches:
        names.add("~DEFAULT_BRANCH")
    return names


def touches(ruleset: dict[str, Any], branches: list[str], default_branch: str) -> bool:
    """Whether a ruleset's include patterns name one of the managed branches (or the default branch)."""
    ref = (ruleset.get("conditions") or {}).get("ref_name") or {}
    include = set(ref.get("include") or [])
    exclude = set(ref.get("exclude") or [])
    names = managed_refs(branches, default_branch) - exclude
    return bool(names) and ("~ALL" in include or bool(names & include))


def only_managed(ruleset: dict[str, Any], branches: list[str], default_branch: str) -> bool:
    """Whether a ruleset covers nothing but the managed branches (then disabling it loses nothing)."""
    include = set(((ruleset.get("conditions") or {}).get("ref_name") or {}).get("include") or [])
    return include <= managed_refs(branches, default_branch)


def narrowed(ruleset: dict[str, Any], managed: set[str]) -> dict[str, Any]:
    """The complete ruleset with the managed branches taken out of its include list (or, for ~ALL, excluded),
    so it keeps protecting everything else. GitHub rejects a ref that is both included and excluded."""
    ref = (ruleset.get("conditions") or {}).get("ref_name") or {}
    include = list(ref.get("include") or [])
    exclude = list(ref.get("exclude") or [])
    if "~ALL" in include:
        exclude = sorted(set(exclude) | managed)
    else:
        include = [name for name in include if name not in managed]
    return {
        "name": ruleset["name"],
        "target": ruleset.get("target", "branch"),
        "enforcement": ruleset.get("enforcement", "active"),
        "bypass_actors": [
            {k: b[k] for k in ("actor_id", "actor_type", "bypass_mode") if k in b}
            for b in ruleset.get("bypass_actors") or []
        ],
        "conditions": {"ref_name": {"include": include, "exclude": exclude}},
        "rules": [{k: r[k] for k in ("type", "parameters") if r.get(k) is not None} for r in ruleset.get("rules", [])],
    }


def extra_error(wanted: dict[str, Any], extras: dict[str, Any], branches: list[str], default_branch: str) -> str:
    """Why the extra rulesets cannot be used, or nothing: none may be, or name a branch of, the managed ruleset."""
    for name, extra in extras.items():
        if name == wanted["name"] or touches(extra, branches, default_branch):
            return f"extra ruleset {name!r} names a managed branch or the managed ruleset"
    return ""


def extra_actions(extras: dict[str, Any], found: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Create each extra ruleset GitHub lacks; update each that differs from its settings."""
    actions: list[dict[str, Any]] = []
    for name, extra in extras.items():
        if name not in found:
            actions.append({"action": "create_ruleset", "name": name, "ruleset": extra})
        elif normalize(found[name], like=extra) != normalize(extra):
            actions.append({"action": "update_ruleset", "id": found[name]["id"], "name": name, "ruleset": extra,
                            "previous": found[name]})
    return actions


def plan(call: Call, repo: str, settings: dict[str, Any]) -> list[dict[str, Any]]:
    """Actions for one repository; each is {"action": ..., ...} and carries what apply needs."""
    if repo in settings["exceptions"]:
        return [{"action": "skip", "reason": "exception"}]
    status, meta = call("GET", f"/repos/{repo}", None)
    if status != 200:
        return [{"action": "skip", "reason": f"not visible (HTTP {status})"}]
    if meta.get("private"):
        return [{"action": "skip", "reason": "private: no rulesets on the free plan; Forgejo enforces"}]
    wanted = settings["ruleset"]
    branches = settings["branches"]
    extras = {extra["name"]: extra for extra in settings.get("extra_rulesets") or []}
    found: dict[str, dict[str, Any]] = {}
    actions: list[dict[str, Any]] = []
    status, listed = call("GET", f"/repos/{repo}/rulesets?includes_parents=false&per_page=100", None)
    reason = extra_error(wanted, extras, branches, meta["default_branch"])
    if status != 200 or reason:
        return [{"action": "error", "reason": reason or f"cannot list rulesets (HTTP {status})"}]
    managed = None
    for item in listed:
        if item.get("target") != "branch":
            continue
        status, full = call("GET", f"/repos/{repo}/rulesets/{item['id']}", None)
        if status != 200:
            return [{"action": "error", "reason": f"cannot read ruleset {item['id']} (HTTP {status})"}]
        if full["name"] == wanted["name"] and managed is None:
            managed = full
        elif full["name"] in extras and full["name"] not in found:
            found[full["name"]] = full
        elif full.get("enforcement") == "active" and touches(full, branches, meta["default_branch"]):
            if only_managed(full, branches, meta["default_branch"]):
                actions.append({"action": "disable_ruleset", "id": full["id"], "name": full["name"], "previous": full})
            else:
                body = narrowed(full, managed_refs(branches, meta["default_branch"]))
                keeps = body["conditions"]["ref_name"]["include"]
                actions.append(
                    {"action": "narrow_ruleset", "id": full["id"], "name": full["name"], "keeps": keeps,
                     "body": body, "previous": full}
                )
    if managed is None:
        actions.insert(0, {"action": "create_ruleset", "name": wanted["name"]})
    elif normalize(managed, like=wanted) != normalize(wanted):
        update = {"action": "update_ruleset", "id": managed["id"], "name": wanted["name"], "previous": managed}
        actions.insert(0, update)
    actions.extend(extra_actions(extras, found))
    for branch in branches:
        status, info = call("GET", f"/repos/{repo}/branches/{urllib.parse.quote(branch)}", None)
        if status == 200 and info.get("protected"):
            status, old = call("GET", f"/repos/{repo}/branches/{urllib.parse.quote(branch)}/protection", None)
            if status == 200:
                actions.append({"action": "remove_classic_protection", "branch": branch, "previous": old})
    return actions or [{"action": "ok"}]


def apply(call: Call, repo: str, settings: dict[str, Any], action: dict[str, Any]) -> tuple[int, Any]:
    kind = action["action"]
    if kind == "create_ruleset":
        return call("POST", f"/repos/{repo}/rulesets", action.get("ruleset", settings["ruleset"]))
    if kind == "update_ruleset":
        return call("PUT", f"/repos/{repo}/rulesets/{action['id']}", action.get("ruleset", settings["ruleset"]))
    if kind == "disable_ruleset":
        return call("PUT", f"/repos/{repo}/rulesets/{action['id']}", {"enforcement": "disabled"})
    if kind == "narrow_ruleset":
        return call("PUT", f"/repos/{repo}/rulesets/{action['id']}", action["body"])
    if kind == "remove_classic_protection":
        return call("DELETE", f"/repos/{repo}/branches/{urllib.parse.quote(action['branch'])}/protection", None)
    return 0, None


def run(
    call: Call,
    settings: dict[str, Any],
    do_apply: bool,
    emit: Callable[[dict[str, Any]], None],
    backup: Callable[[dict[str, Any]], None] = lambda record: None,
) -> int:
    """Plan every repository; with do_apply, back up what each change replaces, then make the change."""
    failures = 0
    for repo in settings["repositories"]:
        for action in plan(call, repo, settings):
            previous = action.pop("previous", None)
            record = {"repository": repo, **{k: v for k, v in action.items() if k not in ("body", "ruleset")}}
            if action["action"] == "error":
                failures += 1
            elif do_apply and action["action"] not in ("skip", "ok"):
                if previous is not None:
                    backup({**record, "previous": previous})
                status, answer = apply(call, repo, settings, action)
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
