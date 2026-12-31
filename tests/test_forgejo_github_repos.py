# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""GitHub repositories follow the Forgejo list: plan, rename, transfer, create private, refuse conflicts."""

import io
import json
import runpy
from pathlib import Path
from typing import Any

import yaml

PROGRAM = Path(__file__).resolve().parents[1] / "roles/forgejo/files/github_repos.py"
NS = runpy.run_path(str(PROGRAM), run_name="test_github_repos")


class FakeGitHub:
    """Repositories by full name, with GitHub's redirects for renamed and transferred ones."""

    def __init__(self, repos: list[str], login: str = "owner") -> None:
        self.repos = {r.lower(): r for r in repos}
        self.redirects: dict[str, str] = {}
        self.login = login
        self.writes: list[tuple[str, str, Any]] = []

    def get(self, name: str) -> str | None:
        key = name.lower()
        while key not in self.repos and key in self.redirects:
            key = self.redirects[key]
        return self.repos.get(key)

    def move(self, old: str, new: str) -> None:
        del self.repos[old.lower()]
        self.repos[new.lower()] = new
        self.redirects[old.lower()] = new.lower()

    def __call__(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> tuple[int, Any]:
        if method == "GET" and path == "/user":
            return 200, {"login": self.login}
        if method == "GET" and path.startswith("/repos/"):
            found = self.get(path.removeprefix("/repos/"))
            return (200, {"full_name": found}) if found else (404, None)
        self.writes.append((method, path, body))
        if method == "PATCH" and path.startswith("/repos/"):
            old = path.removeprefix("/repos/")
            self.move(old, f"{old.split('/')[0]}/{body['name']}")
            return 200, {}
        if method == "POST" and path.endswith("/transfer"):
            old = path.removeprefix("/repos/").removesuffix("/transfer")
            self.move(old, f"{body['new_owner']}/{body['new_name']}")
            return 202, {}
        if method == "POST" and (path == "/user/repos" or path.startswith("/orgs/")):
            owner = self.login if path == "/user/repos" else path.split("/")[2]
            name = f"{owner}/{body['name']}"
            self.repos[name.lower()] = name
            return 201, {}
        return 500, None


SETTINGS = {
    "create_private": True,
    "repositories": [
        {"name": "company/same"},
        {"name": "company/product", "previous_names": ["old-product"]},
        {"name": "company/template", "previous_owner": "owner"},
        {"name": "company/new-app"},
    ],
}


def run(
    github: FakeGitHub, apply: bool, settings: dict[str, Any] = SETTINGS
) -> tuple[int, list[dict[str, Any]]]:
    out = io.StringIO()
    status = NS["run"](github, settings, apply, out)
    return status, [json.loads(line) for line in out.getvalue().splitlines()]


def test_plan_changes_nothing_and_names_every_step() -> None:
    github = FakeGitHub(["company/same", "company/old-product", "owner/template"])
    status, steps = run(github, apply=False)
    assert status == 0 and github.writes == []
    assert [(s["repository"], s["action"], s.get("from")) for s in steps] == [
        ("company/same", "none", None),
        ("company/product", "rename", "company/old-product"),
        ("company/template", "transfer", "owner/template"),
        ("company/new-app", "create", None),
    ]
    assert steps[3]["private"] is True


def test_apply_renames_transfers_creates_private_then_repeats_with_no_change() -> None:
    github = FakeGitHub(["company/same", "company/old-product", "owner/template"])
    status, steps = run(github, apply=True)
    assert status == 0 and all(s.get("done") for s in steps if s["action"] != "none")
    assert (
        "POST",
        "/orgs/company/repos",
        {"name": "new-app", "private": True, "auto_init": False},
    ) in github.writes
    assert {
        github.get(n)
        for n in ("company/product", "company/template", "company/new-app")
    } == {"company/product", "company/template", "company/new-app"}
    assert (
        github.get("company/old-product") == "company/product"
    )  # the old name redirects
    github.writes.clear()
    status, steps = run(github, apply=True)
    assert (
        status == 0 and github.writes == [] and {s["action"] for s in steps} == {"none"}
    )


def test_both_names_present_is_refused_and_nothing_changes() -> None:
    github = FakeGitHub(["company/product", "company/old-product"])
    settings = {
        "repositories": [{"name": "company/product", "previous_names": ["old-product"]}]
    }
    status, steps = run(github, apply=True, settings=settings)
    assert status == 1 and github.writes == []
    assert steps == [
        {
            "repository": "company/product",
            "action": "conflict",
            "also": ["company/old-product"],
        }
    ]


def test_create_under_the_signed_in_account_and_public_when_asked() -> None:
    github = FakeGitHub([], login="owner")
    settings = {"create_private": False, "repositories": [{"name": "owner/tool"}]}
    status, _ = run(github, apply=True, settings=settings)
    assert status == 0
    assert github.writes == [
        ("POST", "/user/repos", {"name": "tool", "private": False, "auto_init": False})
    ]


def test_a_read_error_is_reported_and_fails_the_run() -> None:
    def broken(method: str, path: str, body: Any = None) -> tuple[int, Any]:
        return (200, {"login": "owner"}) if path == "/user" else (502, None)

    status, steps = run(broken, apply=False, settings={"repositories": [{"name": "company/x"}]})  # type: ignore[arg-type]
    assert status == 1 and steps[0]["action"] == "error" and "502" in steps[0]["error"]


def test_main_needs_settings_and_a_token(tmp_path: Path, monkeypatch: Any) -> None:
    assert NS["main"]([]) == 2
    settings = tmp_path / "s.json"
    settings.write_text(json.dumps({"repositories": []}))
    monkeypatch.delenv("GH_TOKEN", raising=False)
    assert NS["main"]([str(settings)]) == 2


def test_takes_the_forgejo_list_as_is_and_only_the_published_names() -> None:
    github = FakeGitHub(["company/kept"])
    settings = {
        "only": ["company/kept", "company/renamed"],
        "repositories": [
            {"namespace": "company", "repository": "kept"},
            {"namespace": "company", "repository": "private-only"},
            {
                "namespace": "company",
                "repository": "renamed",
                "previous_names": ["old"],
            },
        ],
    }
    status, steps = run(github, apply=False, settings=settings)
    assert status == 0
    assert [(s["repository"], s["action"]) for s in steps] == [
        ("company/kept", "none"),
        ("company/renamed", "create"),
    ]


class VisibleGitHub(FakeGitHub):
    """FakeGitHub that also keeps each repository's visibility and accepts visibility changes."""

    def __init__(self, repos: dict[str, bool], login: str = "owner") -> None:
        super().__init__(list(repos), login)
        self.private = {name.lower(): flag for name, flag in repos.items()}

    def __call__(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> tuple[int, Any]:
        if method == "GET" and path.startswith("/repos/"):
            found = self.get(path.removeprefix("/repos/"))
            return (
                (200, {"full_name": found, "private": self.private[found.lower()]})
                if found
                else (404, None)
            )
        if (
            method == "PATCH"
            and path.startswith("/repos/")
            and body is not None
            and set(body) == {"private"}
        ):
            self.writes.append((method, path, body))
            self.private[path.removeprefix("/repos/").lower()] = body["private"]
            return 200, {}
        status, data = super().__call__(method, path, body)
        if method == "POST" and status == 201 and body is not None:
            owner = self.login if path == "/user/repos" else path.split("/")[2]
            self.private[f"{owner}/{body['name']}".lower()] = body["private"]
        return status, data


def test_public_names_are_created_public_and_made_public_and_nothing_is_ever_made_private() -> (
    None
):
    github = VisibleGitHub(
        {"company/tap": True, "company/site": False, "company/backup": True}
    )
    settings = {
        "create_private": True,
        "public": ["company/tap", "company/new-tap"],
        "repositories": [
            {"name": n}
            for n in (
                "company/tap",
                "company/site",
                "company/backup",
                "company/new-tap",
            )
        ],
    }
    status, steps = run(github, apply=False, settings=settings)
    assert status == 0 and github.writes == []
    assert [(s["repository"], s["action"]) for s in steps] == [
        ("company/tap", "make-public"),
        ("company/site", "none"),  # public on GitHub but not listed: left as it is
        ("company/backup", "none"),  # private and not listed: stays private
        ("company/new-tap", "create"),
    ]
    assert steps[3]["private"] is False
    status, steps = run(github, apply=True, settings=settings)
    assert status == 0 and all(s.get("done") for s in steps if s["action"] != "none")
    assert ("PATCH", "/repos/company/tap", {"private": False}) in github.writes
    assert github.private == {
        "company/tap": False,
        "company/site": False,
        "company/backup": True,
        "company/new-tap": False,
    }
    github.writes.clear()
    status, steps = run(github, apply=True, settings=settings)
    assert (
        status == 0 and github.writes == [] and {s["action"] for s in steps} == {"none"}
    )


def test_a_visibility_change_github_refuses_is_reported() -> None:
    class Refusing(VisibleGitHub):
        def __call__(
            self, method: str, path: str, body: dict[str, Any] | None = None
        ) -> tuple[int, Any]:
            if method == "PATCH":
                return 422, None
            return super().__call__(method, path, body)

    github = Refusing({"company/tap": True})
    settings = {"public": ["company/tap"], "repositories": [{"name": "company/tap"}]}
    status, steps = run(github, apply=True, settings=settings)
    assert status == 1 and steps[0]["action"] == "error" and "422" in steps[0]["error"]
    assert github.private["company/tap"] is True


def test_entry_point_reads_the_token_without_logging_it_and_applies_only_when_asked() -> (
    None
):
    steps = yaml.safe_load((ENTRY).read_text(encoding="utf-8"))
    token = next(
        t for t in steps if t["name"] == "Read the owner's GitHub token from gh"
    )
    assert token["no_log"] is True
    run = steps[3]["block"][1]
    assert (
        "GH_TOKEN" in run["environment"]
        and "--apply" in run["ansible.builtin.command"]["argv"]
    )
    write = steps[3]["block"][0]["ansible.builtin.copy"]["content"]
    assert (
        '"only": forgejo_github_repos_only' in write
        and '"public": forgejo_github_repos_public' in write
    )


ENTRY = Path(__file__).resolve().parents[1] / "roles/forgejo/tasks/github_repos.yml"
