#!/usr/bin/python3 -I
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keep the company's board layout in Vikunja (Project Boards PB-24).

One group project per group, one project board per listed project under it, the
same columns on every board, the group shared with the company team, and one
main board per group: a saved filter over the group's boards, shown as a board.

Reads its settings as JSON on standard input (never on the command line, they
hold a session token) and prints a JSON report. It only ever creates and
updates; it never deletes or archives a project, a column, a task or a filter.
Runs on Python 3.10 or newer with the standard library only.
"""

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

PAGE = 50
MODES = ("watch", "sync")
FRESH_COLUMNS = ["to-do", "doing", "done"]


class Refused(SystemExit):
    """A message for the person running Ansible; exits non-zero."""


def refuse(message: str) -> None:
    raise Refused("board layout: " + message)


class Api:
    """Vikunja's API on the host's loopback address, with one session token."""

    def __init__(self, url: str, token: str) -> None:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            refuse("the Vikunja address must be http(s)://host[:port]/")
        self.base = url.rstrip("/") + "/api/v1"
        self.token = token

    def request(self, method: str, path: str, payload: dict | None = None) -> Any:
        if method not in ("GET", "PUT", "POST"):
            refuse("this program never deletes")
        data = None if payload is None else json.dumps(payload).encode()
        call = urllib.request.Request(self.base + path, data=data, method=method)
        call.add_header("Authorization", "Bearer " + self.token)
        call.add_header("Accept", "application/json")
        call.add_header("Content-Type", "application/json")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(call, timeout=20) as reply:
                raw = reply.read()
        except urllib.error.HTTPError as error:
            refuse(f"Vikunja answered HTTP {error.code} to {method} {path}")
        except urllib.error.URLError as error:
            refuse(f"Vikunja did not answer {method} {path}: {error.reason}")
        return json.loads(raw) if raw else None


def every(api: Any, path: str) -> list:
    """All pages of a list. Vikunja puts every saved filter on each page of the projects: it counts once."""
    found: dict = {}
    joiner = "&" if "?" in path else "?"
    for page in range(1, 2000):
        part = api.request("GET", f"{path}{joiner}page={page}&per_page={PAGE}") or []
        found.update((item["id"], item) for item in part)
        if len(part) < PAGE:
            return list(found.values())
    refuse(f"{path} has too many pages")
    return []


def same(left: str, right: str) -> bool:
    return left.strip().casefold() == right.strip().casefold()


def check(settings: dict) -> None:
    columns = settings.get("columns") or []
    if len(columns) < 2 or len({c.casefold() for c in columns}) != len(columns):
        refuse("columns needs at least two different names")
    if settings.get("done_column") not in columns:
        refuse("done_column must be one of the columns")
    if not settings.get("team"):
        refuse("the company team's name is missing")
    titles: list = []
    for group in settings.get("groups") or []:
        if not group.get("title"):
            refuse("every group needs a title")
        if group.get("mode", "watch") not in MODES:
            refuse(f"group {group['title']}: mode is watch or sync")
        titles.append(group["title"].casefold())
        names = [p.get("title", "").casefold() for p in group.get("projects") or []]
        if "" in names or len(set(names)) != len(names):
            refuse(f"group {group['title']}: every project needs its own title")
    if len(set(titles)) != len(titles):
        refuse("two groups have the same title")


class Layout:
    def __init__(self, api: Any, settings: dict) -> None:
        self.api = api
        self.settings = settings
        self.plan = bool(settings.get("plan"))
        self.changes: list = []
        self.boards: list = []
        self.kept: list = []
        self.me = 0
        self.next_plan_id = -1000000

    def note(self, text: str) -> None:
        self.changes.append(text)

    # -- projects ---------------------------------------------------------
    def project(self, projects: list, title: str, parent: int, description: str) -> dict:
        match = [
            p
            for p in projects
            if int(p.get("id", 0)) > 0
            and same(p.get("title", ""), title)
            and int(p.get("parent_project_id") or 0) == parent
        ]
        live = [p for p in match if not p.get("is_archived")]
        if len(live) > 1:
            refuse(f"more than one board is called {title!r} in the same place; rename one in Vikunja")
        if live:
            # A board somebody else made (a person, an import) is theirs to arrange: this account usually has only
            # the team's write right on it, and Vikunja refuses changes to its view (HTTP 403).
            owner = int((live[0].get("owner") or {}).get("id") or 0)
            return {**live[0], "fresh": False, "mine": owner == self.me}
        if match:
            refuse(f"the board {title!r} is archived; restore or rename it in Vikunja")
        self.note(f"create board {title!r}" + (f" under board {parent}" if parent else ""))
        if self.plan:
            self.next_plan_id -= 1
            return {"id": self.next_plan_id, "title": title, "parent_project_id": parent, "fresh": True, "mine": True}
        body = {"title": title, "description": description, "parent_project_id": parent}
        made = self.api.request("PUT", "/projects", body)
        projects.append(made)
        return {**made, "fresh": True, "mine": True}

    def share(self, project: dict, team: dict) -> None:
        if project["id"] < 0 and self.plan:
            return
        shared = every(self.api, f"/projects/{project['id']}/teams")
        if any(int(t.get("id", 0)) == int(team["id"]) for t in shared):
            return
        self.note(f"share board {project['title']!r} with the team {team['name']!r}")
        if not self.plan:
            # Vikunja 2.x calls the sharing level "permission", older versions "right"; both are sent.
            level = int(self.settings.get("team_right", 1))
            body = {"team_id": team["id"], "permission": level, "right": level}
            self.api.request("PUT", f"/projects/{project['id']}/teams", body)

    # -- columns ----------------------------------------------------------
    def arrange(self, board: dict) -> None:
        """Standard columns on a board this account made; a board somebody else made keeps its own."""
        if board["mine"]:
            self.columns(int(board["id"]), board["title"], board["fresh"])
        elif board["title"] not in self.kept:
            self.kept.append(board["title"])

    def columns(self, project_id: int, title: str, fresh: bool) -> None:  # noqa: PLR0912
        """The board view of a project (or of a saved filter) has the standard columns."""
        wanted = self.settings["columns"]
        if project_id <= -1000000:
            return
        views = self.api.request("GET", f"/projects/{project_id}/views") or []
        boards = [v for v in views if v.get("view_kind") == "kanban"]
        if not boards:
            self.note(f"add a board view to {title!r}")
            if self.plan:
                return
            body = {"title": "Kanban", "view_kind": "kanban", "bucket_configuration_mode": "manual"}
            boards = [self.api.request("PUT", f"/projects/{project_id}/views", body)]
        view = boards[0]
        if view.get("bucket_configuration_mode") != "manual":
            self.note(f"{title!r}: columns are moved by hand (manual mode)")
            if not self.plan:
                view = self.api.request(
                    "POST",
                    f"/projects/{project_id}/views/{view['id']}",
                    {**view, "bucket_configuration_mode": "manual", "bucket_configuration": []},
                )
        path = f"/projects/{project_id}/views/{view['id']}/buckets"
        buckets = self.api.request("GET", path) or []
        names = [b.get("title", "").strip().casefold() for b in buckets]
        if fresh and names == FRESH_COLUMNS:
            # A board Vikunja has just made: turn its three starting columns into ours instead of adding to them.
            for bucket, name in zip(buckets, [wanted[0], wanted[1], self.settings["done_column"]], strict=False):
                if not same(bucket["title"], name):
                    self.note(f"{title!r}: column {bucket['title']!r} becomes {name!r}")
                    if not self.plan:
                        bucket.update(self.api.request("POST", f"{path}/{bucket['id']}", {**bucket, "title": name}))
                    else:
                        bucket["title"] = name
        for position, name in enumerate(wanted):
            if any(same(b.get("title", ""), name) for b in buckets):
                continue
            self.note(f"{title!r}: add column {name!r}")
            if self.plan:
                buckets.append({"id": 0, "title": name})
            else:
                buckets.append(self.api.request("PUT", path, {"title": name, "position": (position + 1) * 65536}))
        if fresh and not self.plan:
            for position, name in enumerate(wanted):
                bucket = next(b for b in buckets if same(b.get("title", ""), name))
                place = (position + 1) * 65536
                if bucket.get("position") != place:
                    bucket.update(self.api.request("POST", f"{path}/{bucket['id']}", {**bucket, "position": place}))
        first = next(b for b in buckets if same(b.get("title", ""), wanted[0]))
        done = next(b for b in buckets if same(b.get("title", ""), self.settings["done_column"]))
        if self.plan:
            return
        if view.get("default_bucket_id") != first["id"] or view.get("done_bucket_id") != done["id"]:
            self.note(
                f"{title!r}: new cards start in {wanted[0]!r}; {self.settings['done_column']!r} marks a card done"
            )
            body = {**view, "default_bucket_id": first["id"], "done_bucket_id": done["id"]}
            self.api.request("POST", f"/projects/{project_id}/views/{view['id']}", body)

    # -- main boards ------------------------------------------------------
    def main_board(self, projects: list, group: dict, group_project: dict, members: list) -> int | None:
        title = group.get("main_board") or f"{group['title']}: Main board"
        mode = group.get("mode", "watch")
        ids = sorted(int(p["id"]) for p in [group_project, *members] if int(p["id"]) > 0)
        query = "project in " + ", ".join(str(i) for i in ids)
        about = (
            f"Main board for {group['title']}: every card of its project boards in one place. "
            f"Kept by Ansible. Mode: {mode}."
        )
        found = [p for p in projects if int(p.get("id", 0)) < 0 and same(p.get("title", ""), title)]
        if len(found) > 1:
            refuse(f"more than one saved filter is called {title!r}; rename one in Vikunja")
        if not found:
            self.note(f"create main board {title!r} ({mode}) over {len(ids)} board(s)")
            if self.plan:
                return None
            body = {
                "title": title,
                "description": about,
                "is_favorite": True,
                "filters": {"filter": query, "filter_include_nulls": False},
            }
            made = self.api.request("PUT", "/filters", body)
            pseudo = -int(made["id"]) - 1
            projects.append({"id": pseudo, "title": title})
            self.columns(pseudo, title, True)
            return pseudo
        pseudo = int(found[0]["id"])
        filter_id = -pseudo - 1
        now = self.api.request("GET", f"/filters/{filter_id}")
        if (now.get("filters") or {}).get("filter") != query or now.get("description") != about:
            self.note(f"update main board {title!r} ({mode}) to cover {len(ids)} board(s)")
            if not self.plan:
                body = {**now, "description": about, "filters": {**(now.get("filters") or {}), "filter": query}}
                self.api.request("POST", f"/filters/{filter_id}", body)
        self.columns(pseudo, title, False)
        return pseudo

    # -- everything -------------------------------------------------------
    def run(self) -> dict:
        self.me = int((self.api.request("GET", "/user") or {}).get("id") or 0)
        if self.me <= 0:
            refuse("Vikunja did not say which account this session belongs to")
        teams = [t for t in every(self.api, "/teams") if t.get("name") == self.settings["team"]]
        if len(teams) != 1:
            refuse(f"the team {self.settings['team']!r} was not found; run the team entry point first")
        projects = every(self.api, "/projects?is_archived=true")
        for group in self.settings.get("groups") or []:
            top = self.project(projects, group["title"], 0, group.get("description", ""))
            self.share(top, teams[0])
            self.arrange(top)
            members = []
            for entry in group.get("projects") or []:
                board = self.project(projects, entry["title"], int(top["id"]), entry.get("description", ""))
                self.arrange(board)
                members.append(board)
            main = self.main_board(projects, group, top, members)
            self.boards.append(
                {
                    "group": group["title"],
                    "id": top["id"] if top["id"] > 0 else None,
                    "mode": group.get("mode", "watch"),
                    "main_board": main,
                    "projects": [{"title": m["title"], "id": m["id"] if m["id"] > 0 else None} for m in members],
                }
            )
        return {
            "changed": bool(self.changes),
            "plan": self.plan,
            "changes": self.changes,
            "boards": self.boards,
            "kept": self.kept,
        }


def main() -> int:
    settings = json.load(sys.stdin)
    check(settings)
    api = Api(settings["url"], settings["token"])
    print(json.dumps(Layout(api, settings).run(), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
