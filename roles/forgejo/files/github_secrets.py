# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Set the Actions secrets of GitHub repositories from values kept elsewhere, and their Actions variables. Plan
by default; --apply changes.

    github_secrets.py SETTINGS.json VALUES.json [--apply]

SETTINGS.json: {"repositories": [{"name": "owner/name", "secrets": [{"name": "SECRET_NAME", "value_from":
"source_name"}], "variables": [{"name": "VARIABLE_NAME", "value": "text"}]}], "state_file": ...}. A repository
names `secrets`, `variables` or both. VALUES.json: {"source_name": "the value"}, a private file the caller
writes and removes; this program only reads it. A secret's value is never printed, logged or written anywhere by
this program.

GitHub never shows a stored secret, so whether a value changed cannot be read from GitHub. After each secret it
sets, the program therefore keeps a fingerprint of the value (a salted SHA-256, never the value) in state_file,
a private file of the person who runs it.

One JSON line is printed per secret, with names only:
  "set_secret" with "reason": "missing" (GitHub does not have it), "changed" (the value's fingerprint differs
  from the one kept) or "not recorded" (GitHub has it and no fingerprint is kept);
  "ok" (GitHub has it and the fingerprint is the same);
  "unnamed" (GitHub has a secret the settings do not name; it is never changed or removed).
The plan changes nothing. --apply sets each "set_secret" with `gh secret set NAME --repo owner/name`, giving the
value on standard input, so the encryption is gh's; then it records the fingerprint.

A variable is not secret: GitHub shows its value, so it is compared directly, no fingerprint is kept and its
value is printed. The variables of a repository are read only when its entry names `variables`. One JSON line is
printed per variable, after the repository's secrets:
  "set_variable" with "reason": "missing" (GitHub does not have it; "to" is the value it gets) or "differs"
  ("from" is GitHub's value, "to" the one it gets);
  "ok" (GitHub has it with the same value);
  "unnamed" (GitHub has a variable the settings do not name; it is never changed or removed).
--apply creates each missing variable and updates each differing one.

Nothing is changed at all, and the run fails, when a secret's or a variable's name is not one GitHub accepts, a
repository, secret or variable is named twice, a named value is missing or empty, a variable's value is not
text, or a repository names neither secrets nor variables. A repository that cannot be read is an error; the
others go on. No secret and no variable is ever deleted.
The GitHub token comes from GH_TOKEN (the owner's `gh auth token`); it is never printed.
"""

import hashlib
import json
import os
import re
import secrets as random
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

API = "https://api.github.com"
Call = Callable[[str, str, dict[str, Any] | None], tuple[int, Any]]
Setter = Callable[[str, str, str], tuple[int, str]]
NAME = re.compile(r"(?!GITHUB_)[A-Za-z_][A-Za-z0-9_]*")
DONE = (201, 204)  # a variable was created, a variable was updated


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


def gh_setter(token: str) -> Setter:
    """Sets one secret with gh; the value goes in on standard input and is in no argument."""

    def setter(repository: str, name: str, value: str) -> tuple[int, str]:
        done = subprocess.run(
            ["gh", "secret", "set", name, "--repo", repository, "--app", "actions"],
            input=value, text=True, capture_output=True, check=False,
            env={**os.environ, "GH_TOKEN": token},
        )
        return done.returncode, done.stderr.strip().splitlines()[-1] if done.stderr.strip() else ""

    return setter


def path_of(name: str) -> str:
    owner, _, repository = name.partition("/")
    return f"/repos/{urllib.parse.quote(owner, safe='')}/{urllib.parse.quote(repository, safe='')}"


def names_on_github(call: Call, repository: str) -> list[str]:
    found: list[str] = []
    page = 1
    while True:
        status, answer = call("GET", f"{path_of(repository)}/actions/secrets?per_page=100&page={page}", None)
        if status != 200 or not isinstance(answer, dict) or not isinstance(answer.get("secrets"), list):
            raise UnreadableError(f"cannot read the secrets (HTTP {status})")
        found += [str(item["name"]) for item in answer["secrets"]]
        if len(answer["secrets"]) < 100:
            return sorted(found)
        page += 1


def variables_on_github(call: Call, repository: str) -> dict[str, str]:
    found: dict[str, str] = {}
    page = 1
    while True:
        status, answer = call("GET", f"{path_of(repository)}/actions/variables?per_page=30&page={page}", None)
        if status != 200 or not isinstance(answer, dict) or not isinstance(answer.get("variables"), list):
            raise UnreadableError(f"cannot read the variables (HTTP {status})")
        found.update({str(item["name"]).upper(): str(item["value"]) for item in answer["variables"]})
        if len(answer["variables"]) < 30:
            return dict(sorted(found.items()))
        page += 1


def refusals(settings: dict[str, Any], values: dict[str, Any]) -> list[str]:
    found = []
    repositories = [str(entry.get("name", "")) for entry in settings.get("repositories") or []]
    found += [f"{name or 'a repository'}: the name must be owner/name" for name in repositories
              if name.count("/") != 1 or not all(name.split("/"))]
    found += [f"{name}: named twice" for name in sorted({n for n in repositories if repositories.count(n) > 1})]
    for entry in settings.get("repositories") or []:
        seen: list[str] = []
        for secret in entry.get("secrets") or []:
            name, source = str(secret.get("name", "")), str(secret.get("value_from", ""))
            if not NAME.fullmatch(name.upper()):
                found.append(f"{entry.get('name')}: {name or 'a secret'} is not a name GitHub accepts")
            if name.upper() in seen:
                found.append(f"{entry.get('name')}: {name} is named twice")
            seen.append(name.upper())
            if not source:
                found.append(f"{entry.get('name')}: {name} does not say where its value comes from")
            elif not isinstance(values.get(source), str) or not values[source]:
                found.append(f"{entry.get('name')}: {name} has no value ({source} is missing or empty)")
        if "secrets" not in entry and "variables" not in entry:
            found.append(f"{entry.get('name')}: names neither secrets nor variables")
        seen = []
        for variable in entry.get("variables") or []:
            name = str(variable.get("name", ""))
            if not NAME.fullmatch(name.upper()):
                found.append(f"{entry.get('name')}: {name or 'a variable'} is not a name GitHub accepts")
            if name.upper() in seen:
                found.append(f"{entry.get('name')}: {name} is named twice")
            seen.append(name.upper())
            if not isinstance(variable.get("value"), str):
                found.append(f"{entry.get('name')}: {name} must have a value that is text")
    return found


def fingerprint(salt: str, value: str) -> str:
    return hashlib.sha256((salt + "\0" + value).encode()).hexdigest()


def plan(call: Call, settings: dict[str, Any], values: dict[str, Any], state: dict[str, Any]) -> list[dict[str, Any]]:
    problems = refusals(settings, values)
    if problems:
        return [{"action": "refuse", "reason": reason} for reason in problems]
    actions: list[dict[str, Any]] = []
    kept = state.get("fingerprints") or {}
    for entry in settings.get("repositories") or []:
        repository = str(entry["name"])
        try:
            there = names_on_github(call, repository)
        except UnreadableError as error:
            actions.append({"action": "error", "repository": repository, "reason": str(error)})
            continue
        wanted = []
        for secret in entry.get("secrets") or []:
            name = str(secret["name"]).upper()  # GitHub stores secret names in capitals
            wanted.append(name)
            record = {"repository": repository, "secret": name}
            mark = kept.get(f"{repository}/{name}")
            if name not in there:
                reason = "missing"
            elif mark is None:
                reason = "not recorded"
            elif mark != fingerprint(state["salt"], values[secret["value_from"]]):
                reason = "changed"
            else:
                actions.append({"action": "ok", **record})
                continue
            actions.append({"action": "set_secret", **record, "reason": reason, "value_from": secret["value_from"]})
        actions += [{"action": "unnamed", "repository": repository, "secret": name}
                    for name in there if name not in wanted]
        if "variables" not in entry:
            continue
        try:
            held = variables_on_github(call, repository)
        except UnreadableError as error:
            actions.append({"action": "error", "repository": repository, "reason": str(error)})
            continue
        wanted = []
        for variable in entry["variables"] or []:
            name = str(variable["name"]).upper()  # GitHub stores variable names in capitals
            wanted.append(name)
            record = {"repository": repository, "variable": name}
            if name not in held:
                actions.append({"action": "set_variable", **record, "reason": "missing", "to": variable["value"]})
            elif held[name] != variable["value"]:
                actions.append({"action": "set_variable", **record, "reason": "differs", "from": held[name],
                                "to": variable["value"]})
            else:
                actions.append({"action": "ok", **record})
        actions += [{"action": "unnamed", "repository": repository, "variable": name}
                    for name in held if name not in wanted]
    return actions


def set_variable(call: Call, action: dict[str, Any]) -> tuple[int, Any]:
    """Creates a missing variable, updates a differing one."""
    base = f"{path_of(action['repository'])}/actions/variables"
    body = {"name": action["variable"], "value": action["to"]}
    if action["reason"] == "missing":
        return call("POST", base, body)
    return call("PATCH", f"{base}/{action['variable']}", body)


def run(
    call: Call,
    setter: Setter,
    settings: dict[str, Any],
    values: dict[str, Any],
    state: dict[str, Any],
    do_apply: bool,
    emit: Callable[[dict[str, Any]], None],
    save: Callable[[dict[str, Any]], None] = lambda state: None,
) -> int:
    """Plan; with do_apply, set each secret and record its fingerprint, and set each variable. `state` is changed
    in place."""
    failures = 0
    state.setdefault("salt", random.token_hex(16))
    state.setdefault("fingerprints", {})
    for action in plan(call, settings, values, state):
        record = {key: value for key, value in action.items() if key != "value_from"}
        kind = action["action"]
        if kind in ("refuse", "error"):
            failures += 1
        elif do_apply and kind == "set_secret":
            value = values[action["value_from"]]
            code, said = setter(action["repository"], action["secret"], value)
            record["status"] = "set" if code == 0 else "failed"
            if code == 0:
                state["fingerprints"][f"{action['repository']}/{action['secret']}"] = fingerprint(state["salt"], value)
                save(state)
            else:
                failures += 1
                record["error"] = said.replace(value, "***")
        elif do_apply and kind == "set_variable":
            status, answer = set_variable(call, action)
            record["status"] = "set" if status in DONE else "failed"
            if status not in DONE:
                failures += 1
                record["error"] = answer.get("message", "") if isinstance(answer, dict) else f"HTTP {status}"
        emit(record)
    return failures


def main(argv: list[str]) -> int:
    paths = [arg for arg in argv if not arg.startswith("-")]
    if len(paths) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    settings = json.loads(Path(paths[0]).read_text(encoding="utf-8"))
    values = json.loads(Path(paths[1]).read_text(encoding="utf-8"))
    token = os.environ.get("GH_TOKEN", "").strip()
    if not token:
        print("GH_TOKEN is empty: run `gh auth login`.", file=sys.stderr)
        return 2
    do_apply = "--apply" in argv
    state_file = Path(settings["state_file"])
    state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}

    def save(now: dict[str, Any]) -> None:
        state_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fresh = state_file.with_name(state_file.name + ".new")
        fresh.touch(mode=0o600)
        fresh.write_text(json.dumps(now, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        fresh.replace(state_file)

    failures = run(http_call(token), gh_setter(token), settings, values, state, do_apply,
                   lambda r: print(json.dumps(r), flush=True), save)
    print(json.dumps({"action": "done", "applied": do_apply, "failures": failures}), flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
