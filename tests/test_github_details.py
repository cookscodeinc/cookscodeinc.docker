# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline tests for the repository details program (roles/forgejo/files/github_details.py), against a made-up
GitHub."""

import json
import runpy
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/forgejo"
PROGRAM = runpy.run_path(str(ROLE / "files/github_details.py"))
APP, LIBRARY = "example-org/example-app", "example-org/example-library"


class FakeGitHub:
    """Made-up repositories: answers the reads, keeps what the writes change and records every write."""

    def __init__(self, refuse: int = 0) -> None:
        self.refuse = refuse
        self.repositories: dict[str, dict[str, Any]] = {}
        self.sponsorships: dict[str, bool] = {}
        self.writes: list[tuple[str, str, Any]] = []

    def repository(self, name: str, sponsorships: bool = False, **held: Any) -> "FakeGitHub":
        self.repositories[name] = {
            "node_id": f"node-{name}", "description": None, "homepage": None, "topics": [], "has_issues": True,
            "has_projects": True, "has_wiki": True, "has_discussions": False, "allow_squash_merge": True,
            "allow_merge_commit": True, "allow_rebase_merge": True, "allow_auto_merge": False,
            "delete_branch_on_merge": False, "visibility": "public", **held}
        self.sponsorships[f"node-{name}"] = sponsorships
        return self

    def __call__(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        if path == "/graphql":
            assert body is not None
            node = body["variables"]["id"]
            if node not in self.sponsorships:
                return 200, {"errors": [{"message": "no such node"}]}
            if body["query"].startswith("mutation"):
                self.writes.append((method, path, body["variables"]))
                if self.refuse:
                    return 200, {"errors": [{"message": "refused"}]}
                self.sponsorships[node] = body["variables"]["on"]
            return 200, {"data": {"node": {"hasSponsorshipsEnabled": self.sponsorships[node]}}}
        name = "/".join(path.split("/")[2:4])
        if name not in self.repositories:
            return 404, {"message": "Not Found"}
        if method == "GET":
            return 200, dict(self.repositories[name])
        self.writes.append((method, path, body))
        if self.refuse:
            return self.refuse, {"message": "refused"}
        assert body is not None
        self.repositories[name].update({"topics": body["names"]} if path.endswith("/topics") else body)
        return 200, dict(self.repositories[name])


def settings(repositories: list[dict[str, Any]], every: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"every": every or {}, "repositories": repositories, "backup_file": "unused"}


def lines(github: FakeGitHub, wanted: dict[str, Any], do_apply: bool = False) -> tuple[int, list[dict[str, Any]],
                                                                                        list[dict[str, Any]]]:
    out: list[dict[str, Any]] = []
    saved: list[dict[str, Any]] = []
    return PROGRAM["run"](github, wanted, do_apply, out.append, saved.append), out, saved


def test_the_plan_names_every_difference_and_changes_nothing() -> None:
    github = FakeGitHub().repository(APP, topics=["old"])
    wanted = settings([{"name": APP, "description": "An example application", "topics": ["example", "application"],
                        "has_sponsorships": True}], every={"has_wiki": False, "has_issues": True})
    failures, out, saved = lines(github, wanted)
    assert failures == 0 and github.writes == [] and saved == []
    assert out == [
        {"action": "set_details", "repository": APP, "changes": {
            "description": {"from": "", "to": "An example application"}, "has_wiki": {"from": True, "to": False}}},
        {"action": "set_topics", "repository": APP, "from": ["old"], "to": ["application", "example"]},
        {"action": "set_sponsorships", "repository": APP, "from": False, "to": True},
    ]


def test_apply_backs_up_what_it_replaces_and_a_second_plan_is_clean() -> None:
    github = FakeGitHub().repository(APP, description="Old words", topics=["old"])
    wanted = settings([{"name": APP, "description": "New words", "homepage": "https://example.org",
                        "topics": ["example"], "has_sponsorships": True, "delete_branch_on_merge": True}])
    failures, out, saved = lines(github, wanted, do_apply=True)
    assert failures == 0 and [line["status"] for line in out] == [200, 200, 200]
    assert saved[0]["changes"]["description"] == {"from": "Old words", "to": "New words"}
    assert saved[1]["from"] == ["old"] and saved[2]["from"] is False
    assert github.writes == [
        ("PATCH", "/repos/example-org/example-app",
         {"description": "New words", "homepage": "https://example.org", "delete_branch_on_merge": True}),
        ("PUT", "/repos/example-org/example-app/topics", {"names": ["example"]}),
        ("POST", "/graphql", {"id": f"node-{APP}", "on": True}),
    ]
    assert lines(github, wanted)[1] == [{"action": "ok", "repository": APP}]


def test_a_repository_s_own_entry_wins_over_every_and_the_rest_is_left() -> None:
    github = FakeGitHub().repository(APP).repository(LIBRARY)
    wanted = settings([{"name": APP, "has_wiki": True}, {"name": LIBRARY}], every={"has_wiki": False})
    _failures, out, _saved = lines(github, wanted, do_apply=True)
    assert [line["action"] for line in out] == ["ok", "set_details"]
    assert github.repositories[APP]["has_wiki"] is True and github.repositories[LIBRARY]["has_wiki"] is False
    assert github.repositories[LIBRARY]["has_issues"] is True  # not named, so left as GitHub has it


def test_what_github_has_and_the_settings_do_not_name_is_reported_and_kept() -> None:
    github = FakeGitHub().repository(APP, description="Typed by hand", homepage="https://example.org",
                                     topics=["hand"])
    failures, out, _saved = lines(github, settings([{"name": APP}]), do_apply=True)
    assert failures == 0 and github.writes == []
    assert out == [
        {"action": "unnamed", "repository": APP, "detail": "description", "github": "Typed by hand"},
        {"action": "unnamed", "repository": APP, "detail": "homepage", "github": "https://example.org"},
        {"action": "unnamed", "repository": APP, "detail": "topics", "github": ["hand"]},
    ]


def test_an_empty_description_clears_the_one_on_github() -> None:
    github = FakeGitHub().repository(APP, description="Old words")
    _failures, out, _saved = lines(github, settings([{"name": APP, "description": ""}]))
    assert out[0]["changes"] == {"description": {"from": "Old words", "to": ""}}


@pytest.mark.parametrize(
    ("entry", "every", "word"),
    [
        ({"name": APP, "visibility": "public"}, {}, "visibility is not a detail this program sets"),
        ({"name": APP, "default_branch": "main"}, {}, "default_branch is not a detail"),
        ({"name": APP}, {"archived": True}, "every: archived is not a detail"),
        ({"name": APP, "description": 5}, {}, "description must be text"),
        ({"name": APP, "has_wiki": "no"}, {}, "has_wiki must be true or false"),
        ({"name": APP, "topics": "example"}, {}, "topics must be a list"),
        ({"name": APP, "topics": ["Example Topic"]}, {}, "names a topic GitHub refuses"),
        ({"name": APP, "topics": [f"topic-{n}" for n in range(21)]}, {}, "more than 20 topics"),
        ({"name": "example-app"}, {}, "the name must be owner/name"),
    ],
)
def test_unusable_settings_are_refused_before_github_is_read(entry: dict[str, Any], every: dict[str, Any],
                                                            word: str) -> None:
    class Unreachable:
        def __call__(self, *_args: Any) -> tuple[int, Any]:
            raise AssertionError("GitHub was read")

    out: list[dict[str, Any]] = []
    failures = PROGRAM["run"](Unreachable(), settings([entry], every), True, out.append)
    assert failures >= 1 and {line["action"] for line in out} == {"refuse"}
    assert any(word in line["reason"] for line in out), out


def test_a_repository_named_twice_is_refused() -> None:
    _failures, out, _saved = lines(FakeGitHub(), settings([{"name": APP}, {"name": APP}]))
    assert out == [{"action": "refuse", "reason": f"{APP}: named twice"}]


def test_a_repository_that_cannot_be_read_fails_and_the_others_go_on() -> None:
    github = FakeGitHub().repository(APP)
    failures, out, _saved = lines(github, settings([{"name": "example-org/example-missing"}, {"name": APP}]))
    assert failures == 1
    assert out[0]["action"] == "error" and out[1] == {"action": "ok", "repository": APP}


def test_a_refused_change_is_a_failure_with_github_s_words() -> None:
    github = FakeGitHub(refuse=403).repository(APP)
    wanted = settings([{"name": APP, "description": "New words", "has_sponsorships": True}])
    failures, out, _saved = lines(github, wanted, do_apply=True)
    assert failures == 2 and [line["error"] for line in out] == ["refused", "refused"]


def test_the_command_line_needs_a_token_writes_the_backup_and_prints_the_summary(tmp_path: Path, monkeypatch,
                                                                                capsys) -> None:
    file = tmp_path / "settings.json"
    file.write_text(json.dumps({**settings([]), "backup_file": str(tmp_path / "backup.jsonl")}), encoding="utf-8")
    monkeypatch.delenv("GH_TOKEN", raising=False)
    assert PROGRAM["main"]([str(file)]) == 2
    monkeypatch.setenv("GH_TOKEN", "example-token")
    assert PROGRAM["main"]([str(file), "--apply"]) == 0
    printed = capsys.readouterr()
    assert json.loads(printed.out.splitlines()[-1]) == {"action": "done", "applied": True, "failures": 0}
    assert "example-token" not in printed.out + printed.err
    assert PROGRAM["main"]([]) == 2


def test_the_role_declares_and_documents_the_entry_point() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text(encoding="utf-8"))
    specs = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text(encoding="utf-8"))["argument_specs"]
    names = sorted(name for name in defaults if name.startswith("forgejo_github_details"))
    assert names == ["forgejo_github_details", "forgejo_github_details_backup_dir",
                     "forgejo_github_details_backup_file", "forgejo_github_details_every",
                     "forgejo_github_details_mode"]
    options = specs["github_details"]["options"]
    readme = (ROLE / "README.md").read_text(encoding="utf-8")
    tasks = (ROLE / "tasks/github_details.yml").read_text(encoding="utf-8")
    for name in names:
        assert name in options and f"`{name}`" in readme and name in tasks, name
    assert defaults["forgejo_github_details_mode"] == "plan"
    assert defaults["forgejo_github_details"] == [] and defaults["forgejo_github_details_every"] == {}
    assert "no_log: true" in tasks
    guide = (ROLE / "docs/github-details.md").read_text(encoding="utf-8")
    for detail in PROGRAM["KNOWN"]:
        assert f"`{detail}`" in guide, detail
    assert "github-details.md" in (ROLE / "docs/architecture.md").read_text(encoding="utf-8")
