# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline tests for the uniform GitHub branch ruleset program (roles/forgejo/files/github_rules.py)."""

import copy
import re
import runpy
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / "roles/forgejo/files"
RULES = runpy.run_path(str(FILES / "github_rules.py"))
CONFIG = yaml.safe_load((ROOT / "tests/fixtures/github_rules_settings.yml").read_text(encoding="utf-8"))
SETTINGS = {
    "repositories": ["o/r"],
    "exceptions": CONFIG["github_rules_exceptions"],
    "branches": CONFIG["github_rules_branches"],
    "ruleset": CONFIG["github_rules_ruleset"],
}


class FakeGitHub:
    """Answers the GETs plan() makes and records every write."""

    def __init__(self, private: bool = False, rulesets: list[dict[str, Any]] | None = None,
                 classic: tuple[str, ...] = ()) -> None:
        self.private, self.rulesets, self.classic = private, rulesets or [], classic
        self.writes: list[tuple[str, str, Any]] = []

    def __call__(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        if method != "GET":
            self.writes.append((method, path, body))
            return (201 if method == "POST" else 204 if method == "DELETE" else 200), {}
        if path == "/repos/o/r":
            return 200, {"private": self.private, "default_branch": "main"}
        if path.startswith("/repos/o/r/rulesets?"):
            return 200, [{"id": r["id"], "target": "branch"} for r in self.rulesets]
        if path.startswith("/repos/o/r/rulesets/"):
            wanted = int(path.rsplit("/", 1)[1])
            return 200, next(r for r in self.rulesets if r["id"] == wanted)
        branch = path.split("/branches/", 1)[1] if "/branches/" in path else ""
        name = branch.removesuffix("/protection")
        if branch.endswith("/protection"):
            return (200, {}) if name in self.classic else (404, None)
        return 200, {"protected": name in self.classic}


def ruleset(rid: int, name: str, include: list[str], **extra: Any) -> dict[str, Any]:
    return {"id": rid, "name": name, "target": "branch", "enforcement": "active",
            "conditions": {"ref_name": {"include": include, "exclude": []}},
            "rules": [{"type": "deletion"}], **extra}


def actions(fake: FakeGitHub, repo: str = "o/r") -> list[str]:
    return [a["action"] for a in RULES["plan"](fake, repo, SETTINGS)]


def test_settings_match_the_owner_decision() -> None:
    wanted = CONFIG["github_rules_ruleset"]
    assert {r["type"] for r in wanted["rules"]} == {"deletion", "non_fast_forward", "pull_request"}
    assert wanted["conditions"]["ref_name"]["include"] == [f"refs/heads/{b}" for b in CONFIG["github_rules_branches"]]
    assert wanted["bypass_actors"] == [{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}]
    assert "example-owner/example-config" in CONFIG["github_rules_exceptions"]


def test_private_and_exception_repositories_are_left_alone() -> None:
    assert actions(FakeGitHub(private=True)) == ["skip"]
    assert actions(FakeGitHub(), "example-owner/example-config") == ["skip"]


def test_creates_the_ruleset_when_missing() -> None:
    assert actions(FakeGitHub()) == ["create_ruleset"]


def test_identical_ruleset_needs_nothing_even_with_github_defaults() -> None:
    current = copy.deepcopy(SETTINGS["ruleset"]) | {"id": 7}
    for rule in current["rules"]:
        if rule["type"] == "pull_request":
            rule["parameters"]["allowed_merge_methods"] = ["merge", "squash", "rebase"]
    assert actions(FakeGitHub(rulesets=[current])) == ["ok"]


def test_changed_ruleset_is_updated() -> None:
    current = copy.deepcopy(SETTINGS["ruleset"]) | {"id": 7}
    current["rules"] = current["rules"][:2]
    assert actions(FakeGitHub(rulesets=[current])) == ["update_ruleset"]


def test_conflicting_ruleset_on_managed_branches_only_is_disabled_not_deleted() -> None:
    fake = FakeGitHub(rulesets=[ruleset(9, "default-branch-protection", ["~DEFAULT_BRANCH", "refs/heads/master"])])
    planned = RULES["plan"](fake, "o/r", SETTINGS)
    assert [a["action"] for a in planned] == ["create_ruleset", "disable_ruleset"]
    for action in planned:
        RULES["apply"](fake, "o/r", SETTINGS, action)
    assert ("PUT", "/repos/o/r/rulesets/9", {"enforcement": "disabled"}) in fake.writes
    assert not any(method == "DELETE" and "rulesets" in path for method, path, _ in fake.writes)


def test_ruleset_that_also_protects_cla_signatures_is_narrowed() -> None:
    fake = FakeGitHub(rulesets=[ruleset(8, "signatures", ["refs/heads/develop", "refs/heads/cla-signatures"])])
    narrow = [a for a in RULES["plan"](fake, "o/r", SETTINGS) if a["action"] == "narrow_ruleset"]
    assert len(narrow) == 1
    assert narrow[0]["keeps"] == ["refs/heads/cla-signatures"]
    body = narrow[0]["body"]
    # GitHub answers 422 when a ref is both included and excluded: narrow the include list instead.
    assert body["conditions"]["ref_name"] == {"include": ["refs/heads/cla-signatures"], "exclude": []}
    assert body["name"] == "signatures" and body["rules"] == [{"type": "deletion"}]


def test_all_branches_ruleset_is_narrowed_by_exclusion() -> None:
    fake = FakeGitHub(rulesets=[ruleset(8, "everything", ["~ALL"])])
    narrow = next(a for a in RULES["plan"](fake, "o/r", SETTINGS) if a["action"] == "narrow_ruleset")
    ref = narrow["body"]["conditions"]["ref_name"]
    assert ref["include"] == ["~ALL"]
    assert {"refs/heads/develop", "refs/heads/main", "refs/heads/master", "~DEFAULT_BRANCH"} <= set(ref["exclude"])


def test_failures_report_githubs_message() -> None:
    def refusing(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        if method == "POST":
            return 422, {"message": "Validation Failed", "errors": ["bad"]}
        return FakeGitHub()(method, path, body)

    out: list[dict[str, Any]] = []
    assert RULES["run"](refusing, SETTINGS, True, out.append) == 1
    assert out[0]["status"] == 422 and out[0]["error"] == "Validation Failed" and out[0]["errors"] == ["bad"]


def test_unrelated_and_disabled_rulesets_are_untouched() -> None:
    other = ruleset(3, "tags-only", ["refs/heads/cla-signatures"])
    off = ruleset(4, "old", ["refs/heads/develop"], enforcement="disabled")
    assert actions(FakeGitHub(rulesets=[other, off])) == ["create_ruleset"]


def test_classic_protection_is_replaced() -> None:
    assert actions(FakeGitHub(classic=("develop",))) == ["create_ruleset", "remove_classic_protection"]


def test_plan_mode_never_writes() -> None:
    fake = FakeGitHub(rulesets=[ruleset(9, "x", ["refs/heads/main"])], classic=("main",))
    out: list[dict[str, Any]] = []
    assert RULES["run"](fake, SETTINGS, False, out.append) == 0
    assert fake.writes == []
    assert {r["action"] for r in out} == {"create_ruleset", "disable_ruleset", "remove_classic_protection"}


def test_apply_backs_up_everything_it_replaces_before_changing_it() -> None:
    old_classic = {"required_status_checks": {"contexts": ["Code Tests"]}}
    fake = FakeGitHub(rulesets=[ruleset(9, "x", ["refs/heads/main"])], classic=("develop",))
    order: list[str] = []
    saved: list[dict[str, Any]] = []

    def tracking(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        if method != "GET":
            order.append("write")
        if method == "GET" and path.endswith("/develop/protection"):
            return 200, old_classic
        return fake(method, path, body)

    def backup(record: dict[str, Any]) -> None:
        order.append("backup")
        saved.append(record)

    assert RULES["run"](tracking, SETTINGS, True, lambda r: None, backup) == 0
    assert order == ["write", "backup", "write", "backup", "write"]  # create (nothing to save), then save-then-change
    assert {r["action"] for r in saved} == {"disable_ruleset", "remove_classic_protection"}
    assert next(r for r in saved if r["action"] == "remove_classic_protection")["previous"] == old_classic


def test_plan_output_never_carries_backup_payloads() -> None:
    fake = FakeGitHub(rulesets=[ruleset(9, "x", ["refs/heads/main"])])
    out: list[dict[str, Any]] = []
    RULES["run"](fake, SETTINGS, False, out.append)
    assert all("previous" not in record for record in out)


def test_the_entry_point_asks_only_for_settings_the_role_has() -> None:
    """It asked for github_publish_repositories, which nothing sets, and stopped."""
    role = ROOT / "roles/forgejo"
    tasks = (role / "tasks/github_rules.yml").read_text(encoding="utf-8")
    known = set(yaml.safe_load((role / "defaults/main.yml").read_text(encoding="utf-8")))
    asked = set(re.findall(r"\b(?:forgejo_)?github_[a-z_]+\b", tasks))
    registered = set(re.findall(r"register: (\w+)", tasks))
    assert asked - known - registered <= {"github_rules"}
    assert "forgejo_github_rules_repositories" in asked


SIGNATURES = {
    "name": "Signature branch",
    "target": "branch",
    "enforcement": "active",
    "conditions": {"ref_name": {"include": ["refs/heads/cla-signatures"], "exclude": []}},
    "rules": [{"type": "deletion"}, {"type": "non_fast_forward"}],
}
WITH_EXTRA = {**SETTINGS, "extra_rulesets": [SIGNATURES]}


def test_extra_ruleset_is_created_next_to_the_managed_one() -> None:
    fake = FakeGitHub()
    planned = RULES["plan"](fake, "o/r", WITH_EXTRA)
    assert [(a["action"], a["name"]) for a in planned] == [
        ("create_ruleset", SETTINGS["ruleset"]["name"]),
        ("create_ruleset", "Signature branch"),
    ]
    emitted: list[dict[str, Any]] = []
    assert RULES["run"](fake, WITH_EXTRA, True, emitted.append) == 0
    assert [body for method, _, body in fake.writes if method == "POST"] == [SETTINGS["ruleset"], SIGNATURES]
    assert all("ruleset" not in record for record in emitted)


def test_extra_ruleset_that_is_already_right_needs_nothing() -> None:
    fake = FakeGitHub(rulesets=[{"id": 1, **copy.deepcopy(SETTINGS["ruleset"])}, {"id": 2, **copy.deepcopy(SIGNATURES)}])
    assert [a["action"] for a in RULES["plan"](fake, "o/r", WITH_EXTRA)] == ["ok"]


def test_changed_extra_ruleset_is_updated_and_backed_up() -> None:
    old = {"id": 2, **copy.deepcopy(SIGNATURES), "rules": [{"type": "deletion"}]}
    fake = FakeGitHub(rulesets=[{"id": 1, **copy.deepcopy(SETTINGS["ruleset"])}, old])
    saved: list[dict[str, Any]] = []
    assert RULES["run"](fake, WITH_EXTRA, True, lambda record: None, saved.append) == 0
    assert fake.writes == [("PUT", "/repos/o/r/rulesets/2", SIGNATURES)]
    assert [record["previous"] for record in saved] == [old]


def test_extra_ruleset_may_not_name_a_managed_branch() -> None:
    bad = {**SIGNATURES, "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}}}
    fake = FakeGitHub()
    planned = RULES["plan"](fake, "o/r", {**SETTINGS, "extra_rulesets": [bad]})
    assert [a["action"] for a in planned] == ["error"]
    assert RULES["run"](fake, {**SETTINGS, "extra_rulesets": [bad]}, True, lambda record: None) == 1
    assert fake.writes == []


def test_without_extra_rulesets_nothing_changes_for_old_settings() -> None:
    fake = FakeGitHub(rulesets=[{"id": 1, **copy.deepcopy(SETTINGS["ruleset"])}])
    assert [a["action"] for a in RULES["plan"](fake, "o/r", SETTINGS)] == ["ok"]
    assert [a["action"] for a in RULES["plan"](fake, "o/r", {**SETTINGS, "extra_rulesets": []})] == ["ok"]
