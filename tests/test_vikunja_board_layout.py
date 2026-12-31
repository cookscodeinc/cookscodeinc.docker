# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""vikunja: board_layout.py keeps groups, project boards and main boards; the role runs it without leaking the token."""

import re
import runpy
from pathlib import Path
from typing import Any

import pytest
import yaml

ROLE = Path(__file__).resolve().parents[1] / "roles/vikunja"
NS = runpy.run_path(str(ROLE / "files/board_layout.py"), run_name="test_board_layout")
COLUMNS = ["Not started", "In progress", "Waiting on owner", "Done", "Later"]


def settings(**extra: Any) -> dict[str, Any]:
    base = {
        "url": "http://127.0.0.1:3456/",
        "token": "session",
        "team": "Cook's Code, Inc.",
        "columns": COLUMNS,
        "done_column": "Done",
        "groups": [
            {
                "title": "Ansible",
                "mode": "watch",
                "projects": [{"title": "cookscodeinc.docker"}, {"title": "cookscodeinc.pkgs"}],
            }
        ],
    }
    return {**base, **extra}


class FakeVikunja:
    """Enough of Vikunja's API: projects, sharing, views, buckets, saved filters; lists come in pages of 50."""

    def __init__(self) -> None:
        self.projects: dict[int, dict[str, Any]] = {}
        self.views: dict[int, list[dict[str, Any]]] = {}
        self.buckets: dict[int, list[dict[str, Any]]] = {}
        self.shares: dict[int, list[dict[str, Any]]] = {}
        self.filters: dict[int, dict[str, Any]] = {}
        self.teams = [{"id": 3, "name": "Cook's Code, Inc."}]
        self.me = 7  # the account the layout signs in as
        self.writes: list[tuple[str, str]] = []
        self.next = 100

    def new_id(self) -> int:
        self.next += 1
        return self.next

    def add_views(self, project: int) -> None:
        view = {"id": self.new_id(), "view_kind": "kanban", "bucket_configuration_mode": "manual", "title": "Kanban"}
        self.views[project] = [{"id": self.new_id(), "view_kind": "list", "title": "List"}, view]
        self.buckets[view["id"]] = [
            {"id": self.new_id(), "title": title, "position": index}
            for index, title in enumerate(["To-Do", "Doing", "Done"])
        ]

    def add_project(self, title: str, parent: int = 0, archived: bool = False, owner: int = 7) -> dict[str, Any]:
        project = {
            "id": self.new_id(),
            "title": title,
            "parent_project_id": parent,
            "is_archived": archived,
            "owner": {"id": owner},
        }
        self.projects[project["id"]] = project
        self.shares[project["id"]] = []
        self.add_views(project["id"])
        return project

    def saved_filters(self) -> list[dict[str, Any]]:
        return [{"id": -fid - 1, "title": f["title"], "parent_project_id": 0} for fid, f in self.filters.items()]

    def request(self, method: str, path: str, payload: Any = None) -> Any:  # noqa: PLR0911, PLR0912
        assert method in {"GET", "PUT", "POST"}
        route, _, query = path.partition("?")
        if method != "GET":
            self.writes.append((method, route))
        if route == "/user":
            return {"id": self.me}
        # Like Vikunja: only a board's admin may change its view; the team's write right is not enough.
        match = re.fullmatch(r"/projects/(\d+)/views/\d+", route)
        if match and method == "POST" and self.projects[int(match.group(1))]["owner"]["id"] != self.me:
            raise AssertionError(f"HTTP 403 to POST {route}")
        if (method == "GET" and route in {"/teams", "/projects"}) or re.fullmatch(r"/projects/-?\d+/teams", route):
            if route == "/teams":
                rows = self.teams
            elif route == "/projects":
                rows = list(self.projects.values())
            else:
                project = int(route.split("/")[2])
                if method == "PUT":
                    # Vikunja 2.x reads "permission"; a share sent with only "right" would be read-only (0).
                    self.shares[project].append({"id": payload["team_id"], "right": payload.get("permission", 0)})
                    return payload
                rows = self.shares[project]
            page = int(re.search(r"page=(\d+)", query).group(1))
            part = rows[(page - 1) * 50 : page * 50]
            # As Vikunja 2.8.0 does: every page of the projects ends with all saved filters.
            return part + (self.saved_filters() if route == "/projects" else [])
        if route == "/projects" and method == "PUT":
            return self.add_project(payload["title"], payload["parent_project_id"])
        if route == "/filters" and method == "PUT":
            made = {**payload, "id": self.new_id()}
            self.filters[made["id"]] = made
            self.add_views(-made["id"] - 1)
            return made
        match = re.fullmatch(r"/filters/(\d+)", route)
        if match:
            if method == "POST":
                self.filters[int(match.group(1))] = payload
            return self.filters[int(match.group(1))]
        match = re.fullmatch(r"/projects/(-?\d+)/views", route)
        if match:
            return [dict(view) for view in self.views[int(match.group(1))]]
        match = re.fullmatch(r"/projects/(-?\d+)/views/(\d+)", route)
        if match:
            view = next(v for v in self.views[int(match.group(1))] if v["id"] == int(match.group(2)))
            view.update(payload)
            return dict(view)
        match = re.fullmatch(r"/projects/(-?\d+)/views/(\d+)/buckets", route)
        if match:
            buckets = self.buckets[int(match.group(2))]
            if method == "PUT":
                buckets.append({**payload, "id": self.new_id()})
                return dict(buckets[-1])
            return [dict(bucket) for bucket in buckets]
        match = re.fullmatch(r"/projects/(-?\d+)/views/(\d+)/buckets/(\d+)", route)
        if match:
            bucket = next(b for b in self.buckets[int(match.group(2))] if b["id"] == int(match.group(3)))
            bucket.update(payload)
            return dict(bucket)
        raise AssertionError(f"unexpected {method} {path}")

    def columns(self, project: int) -> list[str]:
        view = next(v for v in self.views[project] if v["view_kind"] == "kanban")
        return [b["title"] for b in sorted(self.buckets[view["id"]], key=lambda b: b["position"])]


def run(fake: FakeVikunja, **extra: Any) -> dict[str, Any]:
    return NS["Layout"](fake, settings(**extra)).run()


def test_makes_the_group_its_project_boards_and_the_main_board() -> None:
    fake = FakeVikunja()
    report = run(fake)
    assert report["changed"] is True
    by_title = {p["title"]: p for p in fake.projects.values()}
    group = by_title["Ansible"]
    assert by_title["cookscodeinc.docker"]["parent_project_id"] == group["id"]
    assert by_title["cookscodeinc.pkgs"]["parent_project_id"] == group["id"]
    assert fake.shares[group["id"]] == [{"id": 3, "right": 1}]
    for project in fake.projects:
        assert fake.columns(project) == COLUMNS
    (saved,) = fake.filters.values()
    assert saved["title"] == "Ansible: Main board"
    assert saved["filters"]["filter"] == "project in " + ", ".join(str(i) for i in sorted(fake.projects))
    assert "Mode: watch." in saved["description"]
    assert fake.columns(-saved["id"] - 1) == COLUMNS
    assert report["boards"][0]["main_board"] == -saved["id"] - 1


def test_new_cards_start_in_the_first_column_and_done_marks_done() -> None:
    fake = FakeVikunja()
    run(fake)
    for project in fake.projects:
        view = next(v for v in fake.views[project] if v["view_kind"] == "kanban")
        names = {b["id"]: b["title"] for b in fake.buckets[view["id"]]}
        assert names[view["default_bucket_id"]] == "Not started"
        assert names[view["done_bucket_id"]] == "Done"


def test_a_second_run_changes_nothing() -> None:
    fake = FakeVikunja()
    run(fake)
    fake.writes.clear()
    report = run(fake)
    assert report["changed"] is False
    assert report["changes"] == []
    assert fake.writes == []


def test_an_existing_board_of_this_account_is_kept_and_only_gets_missing_columns() -> None:
    fake = FakeVikunja()
    old = fake.add_project("Ansible")
    view = next(v for v in fake.views[old["id"]] if v["view_kind"] == "kanban")
    fake.buckets[view["id"]] = [
        {"id": 900, "title": "In progress", "position": 5},
        {"id": 901, "title": "Backlog", "position": 6},
    ]
    report = run(fake)
    assert [p["title"] for p in fake.projects.values()].count("Ansible") == 1
    titles = [b["title"] for b in fake.buckets[view["id"]]]
    assert "Backlog" in titles
    assert set(COLUMNS) <= set(titles)
    assert titles.count("In progress") == 1
    assert report["kept"] == []


def test_a_group_board_somebody_else_made_keeps_its_own_columns_and_view() -> None:
    """Vikunja answered HTTP 403 to POST /projects/10/views/40 on a board another account had made."""
    fake = FakeVikunja()
    theirs = fake.add_project("Ansible", owner=2)
    view = next(v for v in fake.views[theirs["id"]] if v["view_kind"] == "kanban")
    before = [dict(b) for b in fake.buckets[view["id"]]]
    report = run(fake)
    assert fake.buckets[view["id"]] == before
    assert "default_bucket_id" not in view
    assert not [w for w in fake.writes if w[1].startswith(f"/projects/{theirs['id']}/views")]
    assert report["kept"] == ["Ansible"]
    # The project boards under it are this account's own and get the standard columns.
    children = [p for p in fake.projects.values() if p["parent_project_id"] == theirs["id"]]
    assert sorted(p["title"] for p in children) == ["cookscodeinc.docker", "cookscodeinc.pkgs"]
    for child in children:
        assert fake.columns(child["id"]) == COLUMNS
    assert fake.shares[theirs["id"]] == [{"id": 3, "right": 1}]
    fake.writes.clear()
    assert run(fake)["changed"] is False and fake.writes == []


def test_a_new_project_joins_the_main_board_and_the_mode_can_change() -> None:
    fake = FakeVikunja()
    run(fake)
    groups = [
        {
            "title": "Ansible",
            "mode": "sync",
            "projects": [
                {"title": "cookscodeinc.docker"},
                {"title": "cookscodeinc.pkgs"},
                {"title": "cookscodeinc.source"},
            ],
        }
    ]
    report = run(fake, groups=groups)
    (saved,) = fake.filters.values()
    assert str(max(fake.projects)) in saved["filters"]["filter"]
    assert "Mode: sync." in saved["description"]
    assert report["boards"][0]["mode"] == "sync"


def test_plan_changes_nothing_and_says_what_it_would_do() -> None:
    fake = FakeVikunja()
    report = run(fake, plan=True)
    assert fake.writes == []
    assert fake.projects == {}
    assert report["plan"] is True
    assert "create board 'Ansible'" in report["changes"]
    assert any(change.startswith("create main board") for change in report["changes"])


def test_lists_are_read_page_by_page() -> None:
    fake = FakeVikunja()
    for number in range(60):
        fake.add_project(f"Other {number}")
    fake.add_project("Ansible")
    run(fake)
    assert [p["title"] for p in fake.projects.values()].count("Ansible") == 1
    fake.writes.clear()
    run(fake)  # the main board is on both pages now
    assert fake.writes == []


def test_refuses_an_archived_board_a_missing_team_and_bad_settings() -> None:
    fake = FakeVikunja()
    fake.add_project("Ansible", archived=True)
    with pytest.raises(SystemExit, match="archived"):
        run(fake)
    fake = FakeVikunja()
    fake.teams = []
    with pytest.raises(SystemExit, match="team"):
        run(fake)
    for bad in (
        {"columns": ["Only"]},
        {"done_column": "Finished"},
        {"groups": [{"title": "A", "mode": "magic"}]},
        {"groups": [{"title": "A"}, {"title": "a"}]},
    ):
        with pytest.raises(SystemExit):
            NS["check"](settings(**bad))


def test_the_program_never_deletes() -> None:
    source = (ROLE / "files/board_layout.py").read_text("utf-8")
    assert '"DELETE"' not in source
    with pytest.raises(SystemExit, match="never deletes"):
        NS["Api"]("http://127.0.0.1:3456/", "t").request("DELETE", "/projects/1")


def test_the_role_passes_the_session_on_stdin_and_always_ends_it() -> None:
    tasks = yaml.safe_load((ROLE / "tasks/boards.yml").read_text("utf-8"))
    block = next(t for t in tasks if "block" in t)
    run_task = next(t for t in block["block"] if t["name"] == "Boards: keep the layout")
    command = run_task["ansible.builtin.command"]
    assert "token" in command["stdin"]
    assert "token" not in " ".join(command["argv"])
    assert run_task["no_log"] is True
    assert [t["name"] for t in block["always"]] == [
        "Boards: replace the service account's run password with an unknown one"
    ]
    assert block["always"][0]["no_log"] is True
