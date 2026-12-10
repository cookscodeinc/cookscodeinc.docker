#!/usr/bin/python3
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The company's GitHub Projects and the Vikunja boards (Project Boards PB-20; the mirror PB-10 comes later).

    github_boards.py export SETTINGS.json

SETTINGS.json: {"owner": "cookscodeinc", "projects": [6, 5], "dest": "/var/lib/cookscodeinc/board-inbox"}.
"projects" empty or missing means every open project of the organization.

export reads each project (its title, its Status options, its items) and writes one file per project,
<dest>/<owner>-<number>.json (mode 0640, replaced whole), in a plain shape the agent's board-import reads:

    {"format": "cookscodeinc-github-board/1", "owner": ..., "exported_at": ...,
     "project": {"id", "number", "title", "url", "description", "public", "closed"},
     "columns": [the Status options, in GitHub's order],
     "items": [{"id", "type" (Issue, PullRequest or DraftIssue), "title", "body", "url", "number", "state",
                "repository", "labels", "assignees", "status"}]}

Archived items are left out. It only reads GitHub (GraphQL queries, never a mutation) with the owner's token from
GH_TOKEN (`gh auth token`, which needs the 'project' scope: gh auth refresh -s project), never printed. Exit
status 0 only when every project was read and written. Runs under the owner's /usr/bin/python3 (3.10 or newer).
"""

import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

API = "https://api.github.com/graphql"
FORMAT = "cookscodeinc-github-board/1"
PAGE = 100
Call = Callable[[str, dict[str, Any]], dict[str, Any]]

PROJECTS = """query($login: String!, $after: String) {
  organization(login: $login) {
    projectsV2(first: 50, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes { number title closed }
    }
  }
}"""

PROJECT = """query($login: String!, $number: Int!, $after: String) {
  organization(login: $login) {
    projectV2(number: $number) {
      id number title url shortDescription public closed
      field(name: "Status") { ... on ProjectV2SingleSelectField { options { name } } }
      items(first: PAGE_SIZE, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id isArchived type
          fieldValueByName(name: "Status") { ... on ProjectV2ItemFieldSingleSelectValue { name } }
          content {
            ... on DraftIssue { title body assignees(first: 10) { nodes { login } } }
            ... on Issue {
              title body url number state repository { nameWithOwner }
              labels(first: 20) { nodes { name } } assignees(first: 10) { nodes { login } }
            }
            ... on PullRequest {
              title body url number state repository { nameWithOwner }
              labels(first: 20) { nodes { name } } assignees(first: 10) { nodes { login } }
            }
          }
        }
      }
    }
  }
}""".replace("PAGE_SIZE", str(PAGE))


def http_call(token: str) -> Call:
    def call(query: str, variables: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(
            API,
            method="POST",
            data=json.dumps({"query": query, "variables": variables}).encode(),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"GitHub HTTP {error.code}") from None

    return call


def ask(call: Call, query: str, variables: dict[str, Any]) -> dict[str, Any]:
    """One read-only GraphQL query; GitHub's errors become an exception."""
    if not query.lstrip().startswith("query"):
        raise ValueError("github_boards only reads GitHub")
    answer = call(query, variables)
    if answer.get("errors"):
        raise RuntimeError(
            "GitHub: " + "; ".join(str(e.get("message", e)) for e in answer["errors"])
        )
    return answer.get("data") or {}


def open_projects(call: Call, owner: str) -> list[int]:
    numbers, after = [], None
    while True:
        page = ask(call, PROJECTS, {"login": owner, "after": after})["organization"][
            "projectsV2"
        ]
        numbers += [p["number"] for p in page["nodes"] if not p.get("closed")]
        if not page["pageInfo"]["hasNextPage"]:
            return sorted(numbers, reverse=True)
        after = page["pageInfo"]["endCursor"]


def names(connection: Any, key: str) -> list[str]:
    return [
        str(n[key]) for n in (connection or {}).get("nodes") or [] if n and n.get(key)
    ]


def item_of(node: dict[str, Any]) -> dict[str, Any]:
    content = node.get("content") or {}
    kind = {
        "DRAFT_ISSUE": "DraftIssue",
        "ISSUE": "Issue",
        "PULL_REQUEST": "PullRequest",
    }.get(node.get("type"), "")
    return {
        "id": node["id"],
        "type": kind or str(node.get("type", "")),
        "title": str(content.get("title") or "(no title)"),
        "body": str(content.get("body") or ""),
        "url": str(content.get("url") or ""),
        "number": content.get("number"),
        "state": str(content.get("state") or ""),
        "repository": str((content.get("repository") or {}).get("nameWithOwner") or ""),
        "labels": names(content.get("labels"), "name"),
        "assignees": names(content.get("assignees"), "login"),
        "status": str((node.get("fieldValueByName") or {}).get("name") or ""),
    }


def options(field: Any) -> list[str]:
    return [
        str(o["name"])
        for o in (field or {}).get("options") or []
        if o and o.get("name")
    ]


def read_project(call: Call, owner: str, number: int) -> dict[str, Any]:
    items, after, project = [], None, None
    while True:
        found = ask(call, PROJECT, {"login": owner, "number": number, "after": after})[
            "organization"
        ]["projectV2"]
        if found is None:
            raise RuntimeError(f"{owner} has no project {number}")
        project = project or found
        page = found["items"]
        items += [item_of(n) for n in page["nodes"] if n and not n.get("isArchived")]
        if not page["pageInfo"]["hasNextPage"]:
            break
        after = page["pageInfo"]["endCursor"]
    return {
        "format": FORMAT,
        "owner": owner,
        # time.gmtime: the owner's /usr/bin/python3 can be 3.10, which has no UTC alias in datetime.
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "project": {
            "id": project["id"],
            "number": project["number"],
            "title": project["title"],
            "url": project["url"],
            "description": project.get("shortDescription") or "",
            "public": bool(project.get("public")),
            "closed": bool(project.get("closed")),
        },
        "columns": options(project.get("field")),
        "items": items,
    }


def write(dest: Path, owner: str, export: dict[str, Any]) -> Path:
    """Replace <dest>/<owner>-<number>.json whole, readable by the folder's group (the agent), never others."""
    target = dest / f"{owner}-{export['project']['number']}.json"
    fd, temporary = tempfile.mkstemp(prefix=".export-", dir=dest)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(export, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
        os.chmod(temporary, 0o640)
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return target


def export(call: Call, settings: dict[str, Any]) -> int:
    owner = str(settings["owner"])
    dest = Path(settings["dest"])
    if not dest.is_dir():
        raise ValueError(
            f"No board inbox at {dest} (made by cookscodeinc.ai.vikunja_agent_access)"
        )
    numbers = [int(n) for n in settings.get("projects") or []] or open_projects(
        call, owner
    )
    failed = 0
    for number in numbers:
        try:
            data = read_project(call, owner, number)
            path = write(dest, owner, data)
            print(
                f"#{number} {data['project']['title']}: {len(data['items'])} items, "
                f"{len(data['columns'])} columns -> {path}"
            )
        except (RuntimeError, KeyError, TypeError, OSError) as error:
            failed += 1
            print(f"#{number}: FAILED {error}", file=sys.stderr)
    print(f"{len(numbers) - failed} of {len(numbers)} projects exported")
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "export":
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    token = os.environ.get("GH_TOKEN", "")
    if not token:
        print("github_boards: GH_TOKEN is empty (gh auth token)", file=sys.stderr)
        return 1
    try:
        settings = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
        return export(http_call(token), settings)
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        print(f"github_boards: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
