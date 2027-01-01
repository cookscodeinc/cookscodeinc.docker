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
        self.alerts: dict[str, dict[str, bool]] = {}
        self.writes: list[tuple[str, str, Any]] = []

    def repository(self, name: str, sponsorships: bool = False, **held: Any) -> "FakeGitHub":
        self.repositories[name] = {
            "node_id": f"node-{name}", "description": None, "homepage": None, "topics": [], "has_issues": True,
            "has_projects": True, "has_wiki": True, "has_discussions": False, "allow_squash_merge": True,
            "allow_merge_commit": True, "allow_rebase_merge": True, "allow_auto_merge": False,
            "delete_branch_on_merge": False, "allow_update_branch": False, "is_template": False,
            "allow_forking": True, "web_commit_signoff_required": False, "visibility": "private",
            "archived": False,
            "squash_merge_commit_title": "COMMIT_OR_PR_TITLE", "squash_merge_commit_message": "COMMIT_MESSAGES",
            "merge_commit_title": "MERGE_MESSAGE", "merge_commit_message": "PR_TITLE",
            "security_and_analysis": {"secret_scanning": {"status": "disabled"},
                                      "secret_scanning_push_protection": {"status": "disabled"}}, **held}
        self.alerts[name] = {"/vulnerability-alerts": False, "/automated-security-fixes": False}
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
                if self.refuse or self.repositories[node.removeprefix("node-")]["archived"]:
                    return 200, {"errors": [{"message": "refused"}]}
                self.sponsorships[node] = body["variables"]["on"]
            return 200, {"data": {"node": {"hasSponsorshipsEnabled": self.sponsorships[node]}}}
        name = "/".join(path.split("/")[2:4])
        if name not in self.repositories:
            return 404, {"message": "Not Found"}
        tail = "/" + path.split("/")[4] if len(path.split("/")) > 4 else ""
        if method == "GET" and tail in self.alerts[name]:
            on = self.alerts[name][tail]
            if on is None:
                return 403, {"message": "refused"}
            return (404, None) if not on else (204, None) if tail == "/vulnerability-alerts" else (200, {"enabled": True})
        if method == "GET":
            return 200, json.loads(json.dumps(self.repositories[name]))
        self.writes.append((method, path, body))
        if self.refuse:
            return self.refuse, {"message": "refused"}
        if self.repositories[name]["archived"] and body != {"archived": False}:
            return 403, {"message": "Repository was archived so is read-only."}
        if tail == "/automated-security-fixes" and not self.alerts[name]["/vulnerability-alerts"]:
            return 422, {"message": "Vulnerability alerts must be enabled to configure automated security fixes."}
        if tail in self.alerts[name]:
            self.alerts[name][tail] = method == "PUT"
            return 204, None
        assert body is not None
        if "security_and_analysis" in body:
            self.repositories[name]["security_and_analysis"].update(body["security_and_analysis"])
        else:
            self.repositories[name].update({"topics": body["names"]} if path.endswith("/topics") else body)
        return 200, dict(self.repositories[name])


def settings(repositories: list[dict[str, Any]], every: dict[str, Any] | None = None,
             visibility_changes: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"every": every or {}, "repositories": repositories, "visibility_changes": list(visibility_changes),
            "backup_file": "unused"}


def lines(github: FakeGitHub, wanted: dict[str, Any], do_apply: bool = False) -> tuple[int, list[dict[str, Any]],
                                                                                        list[dict[str, Any]]]:
    out: list[dict[str, Any]] = []
    saved: list[dict[str, Any]] = []
    return PROGRAM["run"](github, wanted, do_apply, out.append, saved.append), out, saved


def changes(out: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The lines without those for what the settings do not name."""
    return [line for line in out if line["action"] != "unnamed"]


def unnamed(out: list[dict[str, Any]]) -> dict[str, Any]:
    """What the one "unnamed" line of the repository holds (nothing when there is no such line)."""
    found = [line["github"] for line in out if line["action"] == "unnamed"]
    assert len(found) <= 1
    return found[0] if found else {}


def test_the_plan_names_every_difference_and_changes_nothing() -> None:
    github = FakeGitHub().repository(APP, topics=["old"])
    wanted = settings([{"name": APP, "description": "An example application", "topics": ["example", "application"],
                        "has_sponsorships": True}], every={"has_wiki": False, "has_issues": True})
    failures, out, saved = lines(github, wanted)
    assert failures == 0 and github.writes == [] and saved == []
    assert changes(out) == [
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
    assert failures == 0 and [line["status"] for line in changes(out)] == [200, 200, 200]
    assert saved[0]["changes"]["description"] == {"from": "Old words", "to": "New words"}
    assert saved[1]["from"] == ["old"] and saved[2]["from"] is False
    assert github.writes == [
        ("PATCH", "/repos/example-org/example-app",
         {"description": "New words", "homepage": "https://example.org", "delete_branch_on_merge": True}),
        ("PUT", "/repos/example-org/example-app/topics", {"names": ["example"]}),
        ("POST", "/graphql", {"id": f"node-{APP}", "on": True}),
    ]
    assert changes(lines(github, wanted)[1]) == []


def test_a_repository_s_own_entry_wins_over_every_and_the_rest_is_left() -> None:
    github = FakeGitHub().repository(APP).repository(LIBRARY)
    wanted = settings([{"name": APP, "has_wiki": True}, {"name": LIBRARY}], every={"has_wiki": False})
    _failures, out, _saved = lines(github, wanted, do_apply=True)
    assert [(line["action"], line["repository"]) for line in changes(out)] == [("set_details", LIBRARY)]
    assert github.repositories[APP]["has_wiki"] is True and github.repositories[LIBRARY]["has_wiki"] is False
    assert github.repositories[LIBRARY]["has_issues"] is True  # not named, so left as GitHub has it


def test_what_github_has_and_the_settings_do_not_name_is_reported_and_kept() -> None:
    github = FakeGitHub().repository(APP, description="Typed by hand", homepage="https://example.org",
                                     topics=["hand"])
    failures, out, _saved = lines(github, settings([{"name": APP, "has_issues": True, "archived": False}]),
                                  do_apply=True)
    assert failures == 0 and github.writes == []
    assert [line["action"] for line in out] == ["unnamed"] and out[0]["repository"] == APP
    assert list(unnamed(out).items())[:2] == [("description", "Typed by hand"), ("homepage", "https://example.org")]
    assert unnamed(out)["topics"] == ["hand"]
    assert changes(out) == [] and "has_issues" not in unnamed(out) and "archived" not in unnamed(out)


def test_every_setting_github_holds_and_the_settings_do_not_name_is_printed_in_order_and_kept() -> None:
    github = FakeGitHub().repository(
        APP, sponsorships=True, description="Typed by hand", topics=["hand"], has_wiki=False,
        security_and_analysis={"secret_scanning": {"status": "enabled"},
                               "secret_scanning_push_protection": {"status": "disabled"}})
    github.alerts[APP]["/vulnerability-alerts"] = True
    failures, out, saved = lines(github, settings([{"name": APP}]), do_apply=True)
    assert failures == 0 and github.writes == [] and saved == []
    assert [(line["action"], line["repository"]) for line in out] == [("unnamed", APP)]  # one line, not one each
    assert set(out[0]) == {"action", "repository", "github"}
    assert list(out[0]["github"].items()) == [
        ("description", "Typed by hand"),  # the homepage is empty, so it is not printed
        ("has_issues", True), ("has_projects", True), ("has_wiki", False), ("has_discussions", False),
        ("is_template", False), ("allow_forking", True), ("web_commit_signoff_required", False),
        ("allow_squash_merge", True), ("allow_merge_commit", True), ("allow_rebase_merge", True),
        ("allow_auto_merge", False), ("allow_update_branch", False), ("delete_branch_on_merge", False),
        ("squash_merge_commit_title", "COMMIT_OR_PR_TITLE"), ("squash_merge_commit_message", "COMMIT_MESSAGES"),
        ("merge_commit_title", "MERGE_MESSAGE"), ("merge_commit_message", "PR_TITLE"),
        ("topics", ["hand"]), ("visibility", "private"), ("has_sponsorships", True),
        ("vulnerability_alerts", True), ("automated_security_fixes", False),
        ("secret_scanning", True), ("secret_scanning_push_protection", False), ("archived", False),
    ]
    known = list(PROGRAM["KNOWN"])
    assert list(out[0]["github"]) == [key for key in known if key != "homepage"]
    # What was printed can be copied into the settings as it is: nothing differs then, and nothing is unnamed.
    copied = settings([{"name": APP, "homepage": "", **unnamed(out)}])
    assert lines(github, copied, do_apply=True)[1] == [{"action": "ok", "repository": APP}]
    assert github.writes == []


def test_an_unnamed_setting_that_cannot_be_read_is_left_out_without_an_error() -> None:
    github = FakeGitHub().repository(APP, security_and_analysis=None)
    del github.sponsorships[f"node-{APP}"]
    del github.repositories[APP]["allow_update_branch"]
    github.repositories[APP]["merge_commit_title"] = None
    github.alerts[APP] = {"/vulnerability-alerts": None, "/automated-security-fixes": None}
    failures, out, _saved = lines(github, settings([{"name": APP}]), do_apply=True)
    assert failures == 0 and github.writes == [] and {line["action"] for line in out} == {"unnamed"}
    left_out = {"description", "homepage", "topics", "allow_update_branch", "merge_commit_title",
                "has_sponsorships", "vulnerability_alerts", "automated_security_fixes", "secret_scanning",
                "secret_scanning_push_protection"}
    assert set(unnamed(out)) == set(PROGRAM["KNOWN"]) - left_out
    # Named, the same settings are errors, as before.
    named = settings([{"name": APP, "has_sponsorships": True, "vulnerability_alerts": True, "secret_scanning": True}])
    failures, out, _saved = lines(github, named)
    assert failures == 3 and [line["reason"] for line in changes(out)] == [
        "cannot read the sponsorships switch", "cannot read vulnerability_alerts", "cannot read secret_scanning"]


def test_a_named_setting_is_not_printed_as_unnamed_and_apply_changes_only_what_is_named() -> None:
    github = FakeGitHub().repository(APP, description="Typed by hand", topics=["hand"])
    named = {"has_wiki": False, "merge_commit_title": "MERGE_MESSAGE", "visibility": "private",
             "has_sponsorships": False, "vulnerability_alerts": False, "secret_scanning": False, "archived": False}
    before = json.loads(json.dumps(github.repositories[APP]))
    failures, out, _saved = lines(github, settings([{"name": APP, **named}]), do_apply=True)
    assert failures == 0 and not set(named) & set(unnamed(out))
    assert set(unnamed(out)) == set(PROGRAM["KNOWN"]) - set(named) - {"homepage"}
    assert github.writes == [("PATCH", "/repos/example-org/example-app", {"has_wiki": False})]
    assert github.repositories[APP] == {**before, "has_wiki": False}
    assert github.alerts[APP] == {"/vulnerability-alerts": False, "/automated-security-fixes": False}


def test_archiving_is_the_last_change_of_a_repository_and_alone() -> None:
    github = FakeGitHub().repository(APP)
    wanted = settings([{"name": APP, "archived": True, "description": "An example application",
                        "topics": ["example"], "has_sponsorships": True, "vulnerability_alerts": True,
                        "secret_scanning": True, "visibility": "public"}], visibility_changes=("to_public",))
    failures, out, _saved = lines(github, wanted)
    assert failures == 0 and github.writes == [] and github.repositories[APP]["archived"] is False
    assert changes(out)[-1] == {"action": "set_archived", "repository": APP, "from": False, "to": True}
    failures, out, saved = lines(github, wanted, do_apply=True)
    assert failures == 0 and all(line["status"] in (200, 204) for line in changes(out))
    assert [line["action"] for line in changes(out)] == [
        "set_details", "set_topics", "set_sponsorships", "set_alerts", "set_scanning", "set_visibility",
        "set_archived"]
    assert github.writes[-1] == ("PATCH", "/repos/example-org/example-app", {"archived": True})
    assert [write for write in github.writes if "archived" in (write[2] or {})] == [github.writes[-1]]
    assert saved[-1]["action"] == "set_archived" and saved[-1]["from"] is False and len(saved) == 7
    assert github.repositories[APP]["archived"] is True and github.repositories[APP]["visibility"] == "public"
    assert changes(lines(github, wanted, do_apply=True)[1]) == [] and len(github.writes) == 7


def test_un_archiving_is_the_first_change_of_a_repository_and_alone() -> None:
    github = FakeGitHub().repository(APP, archived=True, description="Old words")
    wanted = settings([{"name": APP, "archived": False, "description": "New words", "topics": ["example"],
                        "has_sponsorships": True}])
    failures, out, _saved = lines(github, wanted, do_apply=True)
    assert failures == 0 and [(line["action"], line["status"]) for line in changes(out)] == [
        ("set_archived", 200), ("set_details", 200), ("set_topics", 200), ("set_sponsorships", 200)]
    assert github.writes[0] == ("PATCH", "/repos/example-org/example-app", {"archived": False})
    assert github.writes[1] == ("PATCH", "/repos/example-org/example-app", {"description": "New words"})
    assert github.repositories[APP]["archived"] is False and github.repositories[APP]["description"] == "New words"


@pytest.mark.parametrize("named", [{}, {"archived": True}])
def test_other_changes_of_a_repository_that_stays_archived_are_skipped_and_not_made(named: dict[str, Any]) -> None:
    github = FakeGitHub().repository(APP, archived=True, description="Old words")
    wanted = settings([{"name": APP, **named, "description": "New words", "topics": ["example"],
                        "has_sponsorships": True, "vulnerability_alerts": True, "secret_scanning": True,
                        "visibility": "public"}], visibility_changes=("to_public",))
    failures, out, saved = lines(github, wanted, do_apply=True)
    assert failures == 0 and github.writes == [] and saved == []
    assert [(line["action"], line["skipped"], "status" in line) for line in changes(out)] == [
        (kind, "archived", False) for kind in ("set_details", "set_topics", "set_sponsorships", "set_alerts",
                                               "set_scanning", "set_visibility")]
    assert github.repositories[APP]["description"] == "Old words" and github.repositories[APP]["archived"] is True
    assert ("archived" in unnamed(out)) is (not named)


def test_an_empty_description_clears_the_one_on_github() -> None:
    github = FakeGitHub().repository(APP, description="Old words")
    _failures, out, _saved = lines(github, settings([{"name": APP, "description": ""}]))
    assert out[0]["changes"] == {"description": {"from": "Old words", "to": ""}}


@pytest.mark.parametrize(
    ("entry", "every", "word"),
    [
        ({"name": APP, "default_branch": "main"}, {}, "default_branch is not something this program sets"),
        ({"name": APP}, {"archived": 1}, "every: archived must be true or false"),
        ({"name": APP, "archived": "yes"}, {}, "archived must be true or false"),
        ({"name": APP}, {"deleted": True}, "every: deleted is not something this program sets"),
        ({"name": APP, "private": False}, {}, "private is not something this program sets"),
        ({"name": APP, "visibility": "internal"}, {}, "visibility must be public or private"),
        ({"name": APP, "merge_commit_title": "ANYTHING"}, {}, "must be one of PR_TITLE, MERGE_MESSAGE"),
        ({"name": APP, "secret_scanning": "enabled"}, {}, "secret_scanning must be true or false"),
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


def test_the_general_merge_and_security_settings_are_set_and_a_second_plan_is_clean() -> None:
    github = FakeGitHub().repository(APP)
    wanted = settings([{"name": APP}], every={
        "allow_update_branch": True, "web_commit_signoff_required": True, "squash_merge_commit_title": "PR_TITLE",
        "squash_merge_commit_message": "PR_BODY", "vulnerability_alerts": True, "automated_security_fixes": True,
        "secret_scanning": True, "secret_scanning_push_protection": True})
    failures, out, saved = lines(github, wanted, do_apply=True)
    assert failures == 0 and len(saved) == 5
    assert [(line["action"], line.get("detail"), line["status"]) for line in changes(out)] == [
        ("set_details", None, 200), ("set_alerts", "vulnerability_alerts", 204),
        ("set_alerts", "automated_security_fixes", 204), ("set_scanning", "secret_scanning", 200),
        ("set_scanning", "secret_scanning_push_protection", 200)]
    assert github.writes[1:3] == [("PUT", "/repos/example-org/example-app/vulnerability-alerts", None),
                                  ("PUT", "/repos/example-org/example-app/automated-security-fixes", None)]
    assert github.writes[3] == ("PATCH", "/repos/example-org/example-app",
                                {"security_and_analysis": {"secret_scanning": {"status": "enabled"}}})
    assert changes(lines(github, wanted)[1]) == []
    off = settings([{"name": APP, "vulnerability_alerts": False}])
    assert lines(github, off, do_apply=True)[1][0]["status"] == 204
    assert github.writes[-1] == ("DELETE", "/repos/example-org/example-app/vulnerability-alerts", None)


def test_automated_security_fixes_go_on_after_the_alerts_and_off_before_them() -> None:
    # GitHub refuses a change of the automated security fixes while the vulnerability alerts are off.
    github = FakeGitHub().repository(APP)
    both = ("vulnerability_alerts", "automated_security_fixes")
    on = settings([{"name": APP, "vulnerability_alerts": True, "automated_security_fixes": True}])
    assert [line["detail"] for line in changes(lines(github, on)[1])] == list(both)
    failures, out, _saved = lines(github, on, do_apply=True)
    assert failures == 0 and [(line["detail"], line["status"]) for line in changes(out)] == [
        (detail, 204) for detail in both]
    assert github.writes == [("PUT", "/repos/example-org/example-app/vulnerability-alerts", None),
                             ("PUT", "/repos/example-org/example-app/automated-security-fixes", None)]
    off = settings([{"name": APP, "vulnerability_alerts": False, "automated_security_fixes": False}])
    planned = changes(lines(github, off)[1])
    assert [(line["action"], line["detail"], line["to"]) for line in planned] == [
        ("set_alerts", detail, False) for detail in reversed(both)]
    failures, out, _saved = lines(github, off, do_apply=True)
    assert failures == 0 and [(line["detail"], line["status"]) for line in changes(out)] == [
        (detail, 204) for detail in reversed(both)]
    assert github.writes[2:] == [("DELETE", "/repos/example-org/example-app/automated-security-fixes", None),
                                 ("DELETE", "/repos/example-org/example-app/vulnerability-alerts", None)]
    assert github.alerts[APP] == {"/vulnerability-alerts": False, "/automated-security-fixes": False}
    assert changes(lines(github, off)[1]) == []


def test_a_security_setting_github_does_not_show_is_an_error() -> None:
    github = FakeGitHub().repository(APP, security_and_analysis=None)
    failures, out, _saved = lines(github, settings([{"name": APP, "secret_scanning": True}]), do_apply=True)
    assert failures == 1 and github.writes == []
    assert changes(out) == [{"action": "error", "repository": APP, "reason": "cannot read secret_scanning"}]


@pytest.mark.parametrize(("have", "want", "direction"), [("private", "public", "to_public"),
                                                       ("public", "private", "to_private")])
def test_a_visibility_is_changed_only_in_a_direction_that_is_switched_on(have: str, want: str,
                                                                        direction: str) -> None:
    github = FakeGitHub().repository(APP, visibility=have)
    other = "to_private" if direction == "to_public" else "to_public"
    for allowed in ((), (other,)):
        failures, out, saved = lines(github, settings([{"name": APP, "visibility": want}],
                                                      visibility_changes=allowed), do_apply=True)
        assert failures == 0 and github.writes == [] and saved == []
        assert changes(out) == [{"action": "set_visibility", "repository": APP, "from": have, "to": want,
                        "skipped": f"visibility_changes does not name {direction}"}]
    failures, out, saved = lines(github, settings([{"name": APP, "visibility": want}],
                                                  visibility_changes=(direction,)), do_apply=True)
    assert failures == 0 and out[0]["status"] == 200 and saved[0]["from"] == have
    assert github.writes == [("PATCH", "/repos/example-org/example-app", {"visibility": want})]
    assert github.repositories[APP]["visibility"] == want


def test_a_visibility_is_changed_after_the_other_details() -> None:
    github = FakeGitHub().repository(APP)
    wanted = settings([{"name": APP, "visibility": "public", "description": "An example application"}],
                      visibility_changes=("to_public",))
    _failures, out, _saved = lines(github, wanted, do_apply=True)
    assert [line["action"] for line in changes(out)] == ["set_details", "set_visibility"]


def test_an_unknown_direction_is_refused() -> None:
    _failures, out, _saved = lines(FakeGitHub(), settings([], visibility_changes=("to_internal",)))
    assert out[0]["action"] == "refuse" and "to_internal is not one of" in out[0]["reason"]


def test_a_repository_named_twice_is_refused() -> None:
    _failures, out, _saved = lines(FakeGitHub(), settings([{"name": APP}, {"name": APP}]))
    assert out == [{"action": "refuse", "reason": f"{APP}: named twice"}]


def test_a_repository_that_cannot_be_read_fails_and_the_others_go_on() -> None:
    github = FakeGitHub().repository(APP)
    failures, out, _saved = lines(github, settings([{"name": "example-org/example-missing"}, {"name": APP}]))
    assert failures == 1
    assert out[0]["action"] == "error" and out[0]["repository"] == "example-org/example-missing"
    assert out[1:] and all(line["action"] == "unnamed" and line["repository"] == APP for line in out[1:])


def test_a_refused_change_is_a_failure_with_github_s_words() -> None:
    github = FakeGitHub(refuse=403).repository(APP)
    wanted = settings([{"name": APP, "description": "New words", "has_sponsorships": True}])
    failures, out, _saved = lines(github, wanted, do_apply=True)
    assert failures == 2 and [line["error"] for line in changes(out)] == ["refused", "refused"]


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
                     "forgejo_github_details_mode", "forgejo_github_details_visibility_changes"]
    options = specs["github_details"]["options"]
    readme = (ROLE / "README.md").read_text(encoding="utf-8")
    tasks = (ROLE / "tasks/github_details.yml").read_text(encoding="utf-8")
    for name in names:
        assert name in options and f"`{name}`" in readme and name in tasks, name
    assert defaults["forgejo_github_details_mode"] == "plan"
    assert defaults["forgejo_github_details"] == [] and defaults["forgejo_github_details_every"] == {}
    assert defaults["forgejo_github_details_visibility_changes"] == []
    assert "no_log: true" in tasks
    guide = (ROLE / "docs/github-details.md").read_text(encoding="utf-8")
    for detail in PROGRAM["KNOWN"]:
        assert f"`{detail}`" in guide, detail
    assert "github-details.md" in (ROLE / "docs/architecture.md").read_text(encoding="utf-8")
