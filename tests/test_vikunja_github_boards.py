# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""vikunja: github_boards.py export, the company's GitHub Projects for the board import (PB-20)."""

import ast
import json
import runpy
import stat
from pathlib import Path
from typing import Any

import pytest
import yaml

PROGRAM = Path(__file__).resolve().parents[1] / "roles/vikunja/files/github_boards.py"
NS = runpy.run_path(str(PROGRAM), run_name="test_github_boards")


def item(number: int, status: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": f"PVTI_{number}",
        "isArchived": False,
        "type": "ISSUE",
        "fieldValueByName": {"name": status} if status else None,
        "content": {
            "title": f"Issue {number}",
            "body": "Steps:\n- one",
            "url": f"https://github.com/cookscodeinc/ansible/issues/{number}",
            "number": number,
            "state": "OPEN",
            "repository": {"nameWithOwner": "cookscodeinc/ansible"},
            "labels": {"nodes": [{"name": "bug"}]},
            "assignees": {"nodes": [{"login": "jcook3701"}]},
        },
        **extra,
    }


class FakeGitHub:
    """GitHub's GraphQL answers for two open projects and one closed; project 5 has two pages of items."""

    def __init__(self) -> None:
        self.queries: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        self.queries.append((query, variables))
        if "projectsV2(" in query:
            return {
                "data": {
                    "organization": {
                        "projectsV2": {
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                            "nodes": [
                                {"number": 5, "title": "Ansible", "closed": False},
                                {"number": 6, "title": "Cookiecutter", "closed": False},
                                {"number": 1, "title": "Old", "closed": True},
                            ],
                        }
                    }
                }
            }
        number = variables["number"]
        if number == 9:
            return {"data": {"organization": {"projectV2": None}}}
        if number == 8:
            return {
                "errors": [
                    {"message": "Your token has not been granted the required scopes"}
                ]
            }
        first_page = variables["after"] is None
        nodes = (
            [
                item(1, "Todo"),
                item(2, "Done", isArchived=True),
                {
                    "id": "PVTI_draft",
                    "isArchived": False,
                    "type": "DRAFT_ISSUE",
                    "fieldValueByName": None,
                    "content": {
                        "title": "Idea",
                        "body": "",
                        "assignees": {"nodes": []},
                    },
                },
            ]
            if first_page
            else [item(3, "In Progress")]
        )
        return {
            "data": {
                "organization": {
                    "projectV2": {
                        "id": f"PVT_{number}",
                        "number": number,
                        "title": {5: "Ansible", 6: "Cookiecutter"}[number],
                        "url": f"https://github.com/orgs/cookscodeinc/projects/{number}",
                        "shortDescription": None,
                        "public": False,
                        "closed": False,
                        "field": {
                            "options": [
                                {"name": "Todo"},
                                {"name": "In Progress"},
                                {"name": "Done"},
                            ]
                        },
                        "items": {
                            "pageInfo": {
                                "hasNextPage": number == 5 and first_page,
                                "endCursor": "c1",
                            },
                            "nodes": nodes,
                        },
                    }
                }
            }
        }


def test_export_writes_every_open_project_in_the_plain_shape(
    tmp_path: Path, capsys: Any
) -> None:
    fake = FakeGitHub()
    code = NS["export"](fake, {"owner": "cookscodeinc", "dest": str(tmp_path)})
    out = capsys.readouterr().out
    assert code == 0 and "2 of 2 projects exported" in out
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "cookscodeinc-5.json",
        "cookscodeinc-6.json",
    ]
    data = json.loads((tmp_path / "cookscodeinc-5.json").read_text())
    assert data["format"] == "cookscodeinc-github-board/1"
    assert data["project"]["title"] == "Ansible" and data["project"]["public"] is False
    assert data["columns"] == ["Todo", "In Progress", "Done"]
    # the archived item is left out; the second page is read
    assert [i["id"] for i in data["items"]] == ["PVTI_1", "PVTI_draft", "PVTI_3"]
    first = data["items"][0]
    assert first == {
        "id": "PVTI_1",
        "type": "Issue",
        "title": "Issue 1",
        "body": "Steps:\n- one",
        "url": "https://github.com/cookscodeinc/ansible/issues/1",
        "number": 1,
        "state": "OPEN",
        "repository": "cookscodeinc/ansible",
        "labels": ["bug"],
        "assignees": ["jcook3701"],
        "status": "Todo",
    }
    draft = data["items"][1]
    assert draft["type"] == "DraftIssue" and draft["status"] == ""
    assert draft["url"] == ""
    mode = stat.S_IMODE((tmp_path / "cookscodeinc-5.json").stat().st_mode)
    assert mode == 0o640
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".export-")]


def test_export_only_reads_github(tmp_path: Path) -> None:
    fake = FakeGitHub()
    NS["export"](
        fake, {"owner": "cookscodeinc", "projects": [6], "dest": str(tmp_path)}
    )
    assert fake.queries
    assert all(q.lstrip().startswith("query") for q, _ in fake.queries)
    assert not any("mutation" in q for q, _ in fake.queries)
    with pytest.raises(ValueError, match="only reads"):
        NS["ask"](fake, "mutation { deleteProjectV2 }", {})


def test_a_listed_project_that_fails_is_reported_and_the_rest_are_written(
    tmp_path: Path, capsys: Any
) -> None:
    settings = {"owner": "cookscodeinc", "projects": [9, 8, 6], "dest": str(tmp_path)}
    code = NS["export"](FakeGitHub(), settings)
    out, err = capsys.readouterr()
    assert code == 1 and "1 of 3 projects exported" in out
    assert "#9: FAILED cookscodeinc has no project 9" in err
    assert "#8: FAILED GitHub: Your token has not been granted" in err
    assert [p.name for p in tmp_path.iterdir()] == ["cookscodeinc-6.json"]


def test_export_needs_the_folder_and_a_token(
    tmp_path: Path, capsys: Any, monkeypatch: Any
) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps({"owner": "cookscodeinc", "dest": str(tmp_path / "x")})
    )
    monkeypatch.delenv("GH_TOKEN", raising=False)
    assert NS["main"](["export", str(settings)]) == 1
    assert "GH_TOKEN is empty" in capsys.readouterr().err
    monkeypatch.setenv("GH_TOKEN", "gho_" + "x" * 20)
    assert NS["main"](["export", str(settings)]) == 1
    err = capsys.readouterr().err
    assert "No folder at" in err and "gho_" not in err
    assert NS["main"](["plan"]) == 2


def test_the_program_runs_on_the_owners_python_3_10() -> None:
    # The owner's /usr/bin/python3 on the Forgejo host is 3.10 (first export, 2026-12-10): no datetime.UTC.
    text = PROGRAM.read_text(encoding="utf-8")
    assert "import UTC" not in text and "datetime.UTC" not in text
    ast.parse(text, feature_version=(3, 10))


def test_entry_point_runs_as_the_writer_makes_the_folder_and_never_logs_the_token() -> (
    None
):
    steps = yaml.safe_load(
        (
            Path(__file__).resolve().parents[1]
            / "roles/vikunja/tasks/github_boards.yml"
        ).read_text(encoding="utf-8")
    )
    check = steps[0]["ansible.builtin.assert"]["that"]
    assert 'ansible_facts["user_id"] == vikunja_github_boards_writer' in check
    assert 'vikunja_github_boards_dest is match("^/[^/]")' in check
    folder = next(t for t in steps if "ansible.builtin.file" in t)
    assert folder["when"] == "vikunja_github_boards_dest is not directory"
    assert folder["ansible.builtin.file"]["state"] == "directory"
    token = next(
        t for t in steps if t["name"] == "Read the account's GitHub token from gh"
    )
    assert token["no_log"] is True
    write = steps[4]["block"][0]["ansible.builtin.copy"]["content"]
    assert (
        '"dest": vikunja_github_boards_dest' in write
        and '"owner": vikunja_github_boards_owner' in write
    )
