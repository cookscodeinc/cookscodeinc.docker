# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline tests for the stale pull requests program (roles/forgejo/files/github_pull_requests.py), against a
made-up GitHub."""

import json
import runpy
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/forgejo"
PROGRAM = runpy.run_path(str(ROLE / "files/github_pull_requests.py"))
ORG = "example-org"
BOT = "dependabot[bot]"
MOMENT = "2030-01-31T00:00:00Z"
BEFORE, AFTER = "2030-01-05T08:00:00Z", "2030-02-01T09:00:00Z"


def settings(**changed: Any) -> dict[str, Any]:
    return {"organization": ORG, "repositories": ["example-app"], "authors": [BOT],
            "branch_prefixes": ["dependabot/"], "opened_before": MOMENT, **changed}


def pull(number: int, author: str = BOT, branch: str = "dependabot/pip/example-1.2.3", opened: str = BEFORE,
         fork: str = "") -> dict[str, Any]:
    return {"number": number, "user": {"login": author}, "created_at": opened,
            "head": {"ref": branch, "sha": f"{number:040d}", "repo": {"full_name": fork or f"{ORG}/example-app"}}}


class FakeGitHub:
    """Made-up repositories: answers the list of open pull requests and records every write."""

    def __init__(self, pulls: dict[str, list[dict[str, Any]]], close: int = 200, delete: int = 204) -> None:
        self.pulls, self.close, self.delete = pulls, close, delete
        self.writes: list[tuple[str, str, Any]] = []

    def __call__(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        if method == "GET":
            name = path.split("/")[3]
            if name not in self.pulls:
                return 404, {"message": "Not Found"}
            page = int(path.rsplit("page=", 1)[1])
            return 200, self.pulls[name][(page - 1) * 100:page * 100]
        self.writes.append((method, path, body))
        return (self.close, {"message": "refused"}) if method == "PATCH" else (self.delete, None)


def lines(github: FakeGitHub, do_apply: bool = False, **changed: Any) -> tuple[int, list[dict[str, Any]]]:
    out: list[dict[str, Any]] = []
    return PROGRAM["run"](github, settings(**changed), do_apply, out.append), out


def test_the_plan_names_each_stale_pull_request_and_changes_nothing() -> None:
    github = FakeGitHub({"example-app": [pull(12), pull(7)]})
    failures, out = lines(github)
    assert failures == 0 and github.writes == []
    assert [(line["action"], line["number"]) for line in out] == [
        ("close_pull_request", 7), ("delete_branch", 7), ("close_pull_request", 12), ("delete_branch", 12)]
    assert out[1] == {"action": "delete_branch", "repository": "example-app", "number": 7,
                      "branch": "dependabot/pip/example-1.2.3", "sha": f"{7:040d}"}


@pytest.mark.parametrize(
    ("kept", "reason"),
    [
        (pull(1, author="example-user"), "another author"),
        (pull(2, fork="example-user/example-app"), "its branch is in another repository"),
        (pull(3, branch="feature/dependabot/x"), "another branch name"),
        (pull(4, opened=AFTER), "opened at or after opened_before"),
        (pull(5, opened=MOMENT), "opened at or after opened_before"),
    ],
)
def test_every_other_pull_request_is_kept_with_its_reason(kept: dict[str, Any], reason: str) -> None:
    github = FakeGitHub({"example-app": [kept]})
    failures, out = lines(github, do_apply=True)
    assert failures == 0 and github.writes == []
    assert out == [{"action": "keep", "repository": "example-app", "number": kept["number"], "reason": reason}]


def test_a_pull_request_whose_fork_is_gone_is_kept() -> None:
    gone = pull(6)
    gone["head"]["repo"] = None
    _failures, out = lines(FakeGitHub({"example-app": [gone]}), do_apply=True)
    assert out[0]["action"] == "keep"


def test_apply_closes_the_pull_request_and_then_removes_its_branch() -> None:
    github = FakeGitHub({"example-app": [pull(12, branch="dependabot/npm_and_yarn/a b")]})
    failures, out = lines(github, do_apply=True)
    assert failures == 0
    assert github.writes == [
        ("PATCH", f"/repos/{ORG}/example-app/pulls/12", {"state": "closed"}),
        ("DELETE", f"/repos/{ORG}/example-app/git/refs/heads/dependabot/npm_and_yarn/a%20b", None)]
    assert [line["status"] for line in out] == [200, 204]


def test_a_branch_stays_when_its_pull_request_could_not_be_closed() -> None:
    github = FakeGitHub({"example-app": [pull(12)]}, close=403)
    failures, out = lines(github, do_apply=True)
    assert failures == 1
    assert [method for method, _path, _body in github.writes] == ["PATCH"]
    assert out[0]["error"] == "refused" and out[1]["skipped"] == "its pull request was not closed"


@pytest.mark.parametrize("status", [404, 422])
def test_a_branch_that_is_already_gone_is_no_failure(status: int) -> None:
    failures, out = lines(FakeGitHub({"example-app": [pull(12)]}, delete=status), do_apply=True)
    assert failures == 0 and out[1]["note"] == "the branch was already gone"


def test_a_branch_that_cannot_be_removed_is_a_failure() -> None:
    failures, _out = lines(FakeGitHub({"example-app": [pull(12)]}, delete=403), do_apply=True)
    assert failures == 1


@pytest.mark.parametrize(
    "changed",
    [{"opened_before": ""}, {"opened_before": "2030-01-31"}, {"opened_before": "yesterday"}, {"authors": []},
     {"branch_prefixes": []}, {"branch_prefixes": [""]}],
)
def test_unusable_settings_are_refused_before_github_is_read(changed: dict[str, Any]) -> None:
    class Unreachable:
        def __call__(self, *_args: Any) -> tuple[int, Any]:
            raise AssertionError("GitHub was read")

    out: list[dict[str, Any]] = []
    failures = PROGRAM["run"](Unreachable(), settings(**changed), True, out.append)
    assert failures >= 1 and {line["action"] for line in out} == {"refuse"}


def test_a_repository_that_cannot_be_read_fails_and_the_others_go_on() -> None:
    github = FakeGitHub({"example-app": [pull(12)]})
    failures, out = lines(github, repositories=["example-missing", "example-app"])
    assert failures == 1
    assert out[0]["action"] == "error" and out[0]["repository"] == "example-missing"
    assert out[1]["action"] == "close_pull_request"


def test_no_repository_means_nothing_is_looked_at() -> None:
    assert lines(FakeGitHub({}), do_apply=True, repositories=[]) == (0, [])


def test_more_than_one_page_is_read() -> None:
    github = FakeGitHub({"example-app": [pull(number) for number in range(1, 151)]})
    _failures, out = lines(github)
    assert len(out) == 300


def test_the_command_line_needs_a_token_and_prints_the_summary(tmp_path: Path, monkeypatch, capsys) -> None:
    file = tmp_path / "settings.json"
    file.write_text(json.dumps(settings(repositories=[])), encoding="utf-8")
    monkeypatch.delenv("GH_TOKEN", raising=False)
    assert PROGRAM["main"]([str(file)]) == 2
    monkeypatch.setenv("GH_TOKEN", "example-token")
    assert PROGRAM["main"]([str(file)]) == 0
    printed = capsys.readouterr()
    assert json.loads(printed.out.splitlines()[-1]) == {"action": "done", "applied": False, "failures": 0}
    assert "example-token" not in printed.out + printed.err
    assert PROGRAM["main"]([]) == 2


def test_the_role_declares_and_documents_the_entry_point() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text(encoding="utf-8"))
    specs = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text(encoding="utf-8"))["argument_specs"]
    names = sorted(name for name in defaults if name.startswith("forgejo_github_pull_requests"))
    assert names == [f"forgejo_github_pull_requests_{part}" for part in
                     ("authors", "branch_prefixes", "mode", "opened_before", "organization", "repositories")]
    assert "github_pull_requests" in specs
    options = specs["github_pull_requests"]["options"]
    readme = (ROLE / "README.md").read_text(encoding="utf-8")
    for name in names:
        assert options[name].get("default") == defaults[name], name
        assert f"`{name}`" in readme, name
    assert defaults["forgejo_github_pull_requests_mode"] == "plan"
    assert defaults["forgejo_github_pull_requests_opened_before"] == ""
    tasks = (ROLE / "tasks/github_pull_requests.yml").read_text(encoding="utf-8")
    for name in names:
        assert name in tasks, name
    assert "no_log: true" in tasks
    assert (ROLE / "docs/github-pull-requests.md").is_file()
    assert "github-pull-requests.md" in (ROLE / "docs/architecture.md").read_text(encoding="utf-8")
