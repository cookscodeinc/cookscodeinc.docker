# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline tests for the GitHub teams program (roles/forgejo/files/github_teams.py), against a made-up GitHub."""

import json
import re
import runpy
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/forgejo"
TEAMS = runpy.run_path(str(ROLE / "files/github_teams.py"))
LEVELS = TEAMS["LEVELS"]
ORG = "/orgs/example-org"
TODAY = "2030-06-15"
PERSON = {"name": "Example Person", "email": "person@example.invalid"}


def slug_of(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


class FakeGitHub:
    """A made-up organization: answers the reads, keeps what the writes change and records every write. As GitHub
    is documented to, it counts a child team's members in its parent and shows a parent's repositories on its
    children (inherit=False: it does not)."""

    def __init__(self, base: str = "none", outside: tuple[str, ...] = (), inherit: bool = True,
                 members: tuple[str, ...] = ("example-user", "example-customer")) -> None:
        self.base, self.outside, self.inherit = base, list(outside), inherit
        self.owners, self.members = ["example-owner"], list(members)
        self.repositories = ["example-app", "example-paid", "example-app-old"]
        self.invitations = [{"login": None, **PERSON}]
        self.teams: dict[str, dict[str, Any]] = {}
        self.writes: list[tuple[str, str, Any]] = []

    def team(self, name: str, parent: str | None = None, **held: Any) -> "FakeGitHub":
        self.teams[slug_of(name)] = {
            "id": len(self.teams) + 1, "name": name, "slug": slug_of(name),
            "parent": slug_of(parent) if parent else None, "description": held.get("description", ""),
            "privacy": held.get("privacy", "closed"), "people": dict(held.get("people", {})),
            "repos": dict(held.get("repos", {}))}
        return self

    def family(self, slug: str, up: bool) -> list[str]:
        """The slugs of a team's parents (up) or of the teams below it."""
        if up:
            parent = self.teams[slug]["parent"]
            return [parent, *self.family(parent, True)] if parent else []
        children = [s for s, t in self.teams.items() if t["parent"] == slug]
        return children + [s for child in children for s in self.family(child, False)]

    def listed(self, path: str, query: str) -> list[dict[str, Any]] | None:
        users = {"/members": [*self.owners, *self.members], "/outside_collaborators": self.outside}
        if path in users:
            logins = self.owners if "role=admin" in query else users[path]
            return [{"login": login, **PERSON} for login in logins]
        other = {"/invitations": self.invitations, "/failed_invitations": [], "/teams": [
            {**{k: t[k] for k in ("id", "name", "slug", "description", "privacy")},
             "parent": {"name": self.teams[t["parent"]]["name"]} if t["parent"] else None}
            for t in self.teams.values()]}
        if path in other:
            return other[path]
        match = re.fullmatch(r"/teams/([^/]+)/(members|repos)", path)
        if not match or match[1] not in self.teams:
            return None
        slug, kind = match.groups()
        if kind == "members":
            role = re.search(r"role=(\w+)", query)[1]
            sources = [slug, *(self.family(slug, False) if self.inherit else [])]
            people = {login: r for s in reversed(sources) for login, r in self.teams[s]["people"].items()}
            return [{"login": login, **PERSON} for login, r in people.items() if r == role]
        sources = [slug, *(self.family(slug, True) if self.inherit else [])]
        repos = {name: level for s in reversed(sources) for name, level in self.teams[s]["repos"].items()}
        return [{"name": name, "permissions": {lv: LEVELS.index(lv) <= LEVELS.index(level) for lv in LEVELS}}
                for name, level in repos.items()]

    def read(self, path: str, query: str) -> tuple[int, Any]:
        if path == ORG:
            return 200, {"default_repository_permission": self.base}
        if path.startswith("/repos/example-org/"):
            name = {"example-former": "example-app"}.get(path.rsplit("/", 1)[1], path.rsplit("/", 1)[1])
            return (200, {"name": name}) if name in self.repositories else (404, None)
        items = self.listed(path.removeprefix(ORG), query)
        if items is None:
            return 404, None
        page, size = (int(re.search(rf"\b{key}=(\d+)", query)[1]) for key in ("page", "per_page"))
        return 200, items[(page - 1) * size:page * size]

    def __call__(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        path, _, query = path.partition("?")
        if method == "GET":
            return self.read(path, query)
        self.writes.append((method, path, body))
        if method == "POST" and path == f"{ORG}/teams":
            parent = next((s for s, t in self.teams.items() if t["id"] == body.get("parent_team_id")), None)
            self.team(body["name"], description=body.get("description", ""), privacy=body.get("privacy", "closed"))
            created = self.teams[slug_of(body["name"])]
            created["parent"] = parent
            return 201, {"slug": created["slug"], "id": created["id"]}
        slug, _, rest = path.removeprefix(f"{ORG}/teams/").partition("/")
        team = self.teams[slug]
        if not rest and method == "DELETE":
            del self.teams[slug]
        elif not rest:
            if "parent_team_id" in body:
                team["parent"] = next((s for s, t in self.teams.items() if t["id"] == body["parent_team_id"]), None)
            team.update({k: v for k, v in body.items() if k != "parent_team_id"})
        else:
            held = team["people" if rest.startswith("memberships/") else "repos"]
            key = rest.rsplit("/", 1)[1]
            if method == "DELETE":
                del held[key]
            else:
                held[key] = body.get("role") or body["permission"]
        return (204 if method == "DELETE" else 200), {}


def settings(teams: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    return {"organization": "example-org", "base_permission": "none", "teams": teams, "never": ["*-old"],
            "paid_repositories": [{"name": "example-paid", "teams": ["Customers example-paid"]}],
            "paid_allowed": ["Maintainers"], "outside_collaborators": "report", "prune": False, "today": TODAY, **extra}


WANTED = [
    {"name": "Maintainers", "maintainers": ["example-owner"],
     "repositories": [{"name": "example-app", "permission": "admin"}, {"name": "example-paid", "permission": "admin"}]},
    {"name": "Customers", "privacy": "closed", "maintainers": ["example-owner"]},
    {"name": "Customers example-paid", "description": "Holders of a licence for example-paid", "privacy": "closed",
     "parent": "Customers", "members": ["example-customer"],
     "repositories": [{"name": "example-paid", "permission": "pull"}]},
]


def hand_made() -> FakeGitHub:
    """Two teams made by hand: each has the owner as its maintainer and no repository."""
    fake = FakeGitHub()
    return fake.team("Maintainers", people={"example-owner": "maintainer"}).team(
        "Customers", people={"example-owner": "maintainer"})


def run(fake: FakeGitHub, wanted: dict[str, Any], do_apply: bool = False,
        saved: list[dict[str, Any]] | None = None) -> tuple[int, list[dict[str, Any]]]:
    out: list[dict[str, Any]] = []
    backup = (lambda record: None) if saved is None else saved.append
    return TEAMS["run"](fake, wanted, do_apply, out.append, backup), out


def kinds(out: list[dict[str, Any]]) -> list[str]:
    return [record["action"] for record in out]


def refused(fake: FakeGitHub, wanted: dict[str, Any]) -> str:
    """The reasons of a run that must stop before any change, in apply mode with prune."""
    failures, out = run(fake, wanted | {"prune": True}, do_apply=True)
    assert failures == len(out) > 0 and set(kinds(out)) == {"refuse"} and fake.writes == []
    return " | ".join(record["reason"] for record in out)


@pytest.mark.parametrize("inherit", [True, False])
def test_plan_changes_nothing_apply_makes_exactly_the_plan_and_a_second_apply_changes_nothing(inherit: bool) -> None:
    fake = hand_made()
    fake.inherit = inherit
    failures, planned = run(fake, settings(WANTED))
    assert failures == 0 and fake.writes == []
    differences = [r for r in planned if r["action"] not in TEAMS["REPORTS"]]
    assert [(r["action"], r["team"]) for r in differences] == [
        ("give_repository", "Maintainers"), ("give_repository", "Maintainers"),
        ("create_team", "Customers example-paid"), ("add_member", "Customers example-paid"),
        ("give_repository", "Customers example-paid")]
    failures, applied = run(fake, settings(WANTED), do_apply=True)
    assert failures == 0 and len(fake.writes) == len(differences)
    assert [{k: v for k, v in r.items() if k != "status"} for r in applied] == planned
    child = fake.teams["customers-example-paid"]
    assert child["parent"] == "customers" and child["people"] == {"example-customer": "member"}
    assert child["repos"] == {"example-paid": "pull"} and fake.teams["customers"]["repos"] == {}
    assert ("POST", f"{ORG}/teams", {"name": "Customers example-paid", "privacy": "closed", "parent_team_id": 2,
                                    "description": "Holders of a licence for example-paid"}) in fake.writes
    fake.writes.clear()
    failures, again = run(fake, settings(WANTED), do_apply=True)
    assert failures == 0 and fake.writes == []
    assert set(kinds(again)) <= set(TEAMS["REPORTS"]) and kinds(again)[:3] == ["ok", "ok", "ok"]


def test_a_base_permission_wider_than_none_stops_the_run() -> None:
    assert "base permission is read, wider than none" in refused(FakeGitHub(base="read"), settings(WANTED))


def test_a_repository_of_the_never_list_stops_the_run() -> None:
    old = [{"name": "Contributors", "repositories": [{"name": "example-app-old", "permission": "pull"}]}]
    assert "example-app-old may never be given to a team" in refused(FakeGitHub(), settings(old))


def test_a_paid_repository_goes_only_to_its_own_team_or_an_allowed_one() -> None:
    leak = [{"name": "Contributors", "repositories": [{"name": "example-paid", "permission": "pull"}]}]
    assert "the paid repository example-paid is not for this team" in refused(FakeGitHub(), settings(leak))
    parent = [{"name": "Customers", "repositories": [{"name": "example-paid", "permission": "pull"}]},
              {"name": "Customers example-paid", "parent": "Customers"},
              {"name": "Customers other", "parent": "Customers"}]
    reasons = refused(FakeGitHub(), settings(parent))
    assert "team Customers other: the paid repository example-paid is not for this team (through its parent" in reasons


def test_a_repository_that_does_not_exist_stops_the_run() -> None:
    typo = [{"name": "Contributors", "repositories": [{"name": "example-ap", "permission": "pull"}]}]
    assert "repository example-ap does not exist in example-org (HTTP 404)" in refused(FakeGitHub(), settings(typo))
    typo[0]["repositories"][0]["name"] = "example-former"  # GitHub answers for a former name with the new one
    assert "repository example-former does not exist in example-org" in refused(FakeGitHub(), settings(typo))


def test_outside_collaborators_are_reported_or_forbidden() -> None:
    fake = FakeGitHub(outside=("example-outsider",))
    failures, out = run(fake, settings([]))
    assert failures == 0 and {"action": "outside_collaborator", "login": "example-outsider"} in out
    assert "outside collaborator example-outsider" in refused(fake, settings([], outside_collaborators="forbid"))


def test_settings_that_cannot_be_right_stop_the_run_before_github_is_read() -> None:
    def unreachable(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        raise AssertionError(path)

    for wrong, reason in (
        (settings([], organization=""), "no organization is set"),
        (settings([{"name": "A"}, {"name": "A"}]), "team A is named twice"),
        (settings([{"name": "A", "parent": "B"}]), "its parent B is not a named team"),
        (settings([{"name": "A", "parent": "B"}, {"name": "B", "parent": "A"}]), "its parent B is not a named team"),
        (settings([{"name": "A", "privacy": "secret", "parent": "B"}, {"name": "B"}]), "cannot be secret"),
        (settings([{"name": "A", "repositories": [{"name": "example-app", "permission": "write"}]}]), "permission"),
    ):
        out: list[dict[str, Any]] = []
        assert TEAMS["run"](unreachable, wrong, True, out.append) >= 1
        assert reason in out[0]["reason"]


def test_removals_are_listed_apart_and_made_only_with_prune_after_a_backup() -> None:
    def organization() -> FakeGitHub:
        fake = hand_made()
        fake.teams["maintainers"]["people"]["example-user"] = "member"
        fake.teams["maintainers"]["repos"]["example-app"] = "push"
        return fake.team("Left over", people={"example-user": "member"}, repos={"example-app": "pull"})

    wanted = settings([{"name": "Maintainers", "maintainers": ["example-owner"], "description": "New words"},
                       {"name": "Customers", "maintainers": ["example-owner"]}])
    fake = organization()
    _, planned = run(fake, wanted)
    removals = [r for r in planned if r.get("removal")]
    assert [(r["action"], r["team"]) for r in removals] == [
        ("remove_member", "Maintainers"), ("remove_repository", "Maintainers"), ("delete_team", "Left over")]
    failures, out = run(fake, wanted, do_apply=True)
    assert failures == 0 and fake.writes == [("PATCH", f"{ORG}/teams/maintainers", {"description": "New words"})]
    assert all(r["skipped"] == "prune is off" and "status" not in r for r in out if r.get("removal"))
    assert "left-over" in fake.teams

    fake, order, saved = organization(), [], []

    def tracking(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        if method != "GET":
            order.append("write")
        return fake(method, path, body)

    def backup(record: dict[str, Any]) -> None:
        order.append("backup")
        saved.append(record)

    assert TEAMS["run"](tracking, wanted | {"prune": True}, True, lambda r: None, backup) == 0
    assert order == ["backup", "write"] * 4
    assert [r["action"] for r in saved] == ["update_team", "remove_member", "remove_repository", "delete_team"]
    assert saved[0]["previous"] == {"description": ""} and saved[2]["previous"] == {"permission": "push"}
    assert saved[3]["previous"]["people"] == {"example-user": "member"}
    assert "left-over" not in fake.teams and fake.teams["maintainers"]["repos"] == {}
    assert fake.teams["maintainers"]["people"] == {"example-owner": "maintainer"}


def test_an_entry_past_its_until_date_counts_as_absent() -> None:
    def wanted(until: str) -> dict[str, Any]:
        return settings([
            {"name": "Auditors", "members": [{"login": "example-user", "until": until}],
             "repositories": [{"name": "example-app", "permission": "pull", "until": until}]},
            {"name": "Contractors", "until": until}])

    def organization() -> FakeGitHub:
        return FakeGitHub().team("Auditors", people={"example-user": "member"}, repos={"example-app": "pull"}).team(
            "Contractors")

    assert kinds(run(organization(), wanted(TODAY))[1])[:2] == ["ok", "ok"]
    _, out = run(organization(), wanted("2030-06-14"))
    assert [(r["action"], r["team"]) for r in out if r.get("removal")] == [
        ("remove_member", "Auditors"), ("remove_repository", "Auditors"), ("delete_team", "Contractors")]


def test_a_login_outside_the_organization_is_reported_and_nobody_is_invited() -> None:
    fake = FakeGitHub().team("Contributors")
    wanted = settings([{"name": "Contributors", "members": ["example-stranger", "Example-User"]}])
    failures, out = run(fake, wanted, do_apply=True)
    assert failures == 0 and {"action": "unknown_login", "team": "Contributors", "login": "example-stranger"} in out
    assert fake.writes == [("PUT", f"{ORG}/teams/contributors/memberships/example-user", {"role": "member"})]


def test_an_owner_is_never_added_removed_or_given_another_role() -> None:
    fake = FakeGitHub().team("Maintainers", people={"example-owner": "maintainer"}).team("Bots")
    wanted = settings([{"name": "Maintainers"}, {"name": "Bots", "members": ["example-owner"]}], prune=True)
    failures, out = run(fake, wanted, do_apply=True)
    assert failures == 0 and fake.writes == []
    assert kinds(out)[:2] == ["unnamed_owner", "owner_not_in_team"]
    fake.teams["bots"]["people"]["example-owner"] = "maintainer"
    assert kinds(run(fake, wanted, do_apply=True)[1])[1] == "ok" and fake.writes == []


def test_what_the_values_do_not_name_is_printed_and_a_child_teams_members_are_not_its_parents() -> None:
    fake = hand_made().team("Customers example-paid", parent="Customers", people={"example-customer": "member"},
                            repos={"example-paid": "pull"}, description=WANTED[2]["description"])
    failures, out = run(fake, settings(WANTED[1:]), do_apply=True)
    assert failures == 0 and fake.writes == []
    assert kinds(out) == ["ok", "ok", "delete_team", "unnamed_member", "invitation"]
    assert out[3] == {"action": "unnamed_member", "login": "example-user"}
    assert out[4] == {"action": "invitation", "state": "pending", "login": ""}


def test_an_update_of_a_child_team_names_the_parent_it_has_and_a_team_without_one_gets_it() -> None:
    fake = hand_made().team("Customers example-paid", parent="Customers").team("Customers other")
    wanted = settings([*WANTED[:2], {**WANTED[2], "members": [], "repositories": []},
                       {"name": "Customers other", "parent": "Customers"}])
    failures, out = run(fake, wanted, do_apply=True)
    assert failures == 0 and [r["changes"] for r in out if r["action"] == "update_team"] == [["description"], ["parent"]]
    assert fake.writes[-2:] == [
        ("PATCH", f"{ORG}/teams/customers-example-paid",
         {"description": "Holders of a licence for example-paid", "parent_team_id": 2}),
        ("PATCH", f"{ORG}/teams/customers-other", {"parent_team_id": 2})]
    assert fake.teams["customers-other"]["parent"] == "customers"


def test_a_team_that_is_the_parent_of_a_named_team_is_never_deleted() -> None:
    fake = FakeGitHub().team("Old parent").team("Contributors", parent="Old parent")
    assert "deleting it would delete both" in refused(fake, settings([{"name": "Contributors"}]))


def test_moving_a_team_away_from_its_parent_is_a_removal() -> None:
    fake = FakeGitHub().team("Customers").team("Clients").team("Client example", parent="Customers")
    wanted = settings([{"name": "Customers"}, {"name": "Clients"}, {"name": "Client example", "parent": "Clients"}])
    wanted["teams"][2]["description"] = "Words"  # an update on the way must not move the team either
    out = run(fake, wanted, do_apply=True)[1]
    assert [r.get("skipped") for r in out[2:4]] == [None, "prune is off"]
    assert fake.writes == [("PATCH", f"{ORG}/teams/client-example", {"description": "Words"})]
    fake.writes.clear()
    assert run(fake, wanted | {"prune": True}, do_apply=True)[0] == 0
    assert fake.writes == [("PATCH", f"{ORG}/teams/client-example", {"parent_team_id": 2})]


def test_levels_and_roles_are_changed_and_what_they_replace_is_backed_up() -> None:
    fake = FakeGitHub().team("Contributors", people={"example-user": "member"}, repos={"example-app": "pull"})
    wanted = settings([{"name": "Contributors", "maintainers": ["example-user"],
                        "repositories": [{"name": "example-app", "permission": "triage"}]}])
    saved: list[dict[str, Any]] = []
    failures, out = run(fake, wanted, do_apply=True, saved=saved)
    assert failures == 0 and kinds(out)[:2] == ["change_role", "change_permission"]
    assert [r["previous"] for r in saved] == [{"role": "member"}, {"permission": "pull"}]
    assert fake.teams["contributors"]["people"] == {"example-user": "maintainer"}
    assert fake.teams["contributors"]["repos"] == {"example-app": "triage"}


def test_long_lists_are_read_page_by_page() -> None:
    fake = FakeGitHub(members=tuple(f"example-user-{n}" for n in range(250)))
    out = run(fake, settings([]))[1]
    assert kinds(out).count("unnamed_member") == 250


def test_what_github_refuses_or_does_not_answer_fails_the_run() -> None:
    def refusing(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        if method == "POST":
            return 422, {"message": "Validation Failed", "errors": ["bad"]}
        return hand_made()(method, path, body)

    out: list[dict[str, Any]] = []
    assert TEAMS["run"](refusing, settings(WANTED), True, out.append) == 3
    failed = [r for r in out if r.get("status") not in (None, 200)]
    assert failed[0]["status"] == 422 and failed[0]["error"] == "Validation Failed" and failed[0]["errors"] == ["bad"]
    assert [r["status"] for r in failed[1:]] == [0, 0]  # nothing is done for a team that was not created

    def hidden(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        return (200, {"login": "example-org"}) if path == ORG else (403, None)

    out.clear()
    assert TEAMS["run"](hidden, settings(WANTED), True, out.append) == 1
    assert out[0]["action"] == "error" and "base permission" in out[0]["reason"]


def test_no_line_carries_a_token_a_name_an_address_or_a_backup_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GH_TOKEN", "made-up-token-value")
    fake = hand_made().team("Left over", people={"example-user": "member"})
    fake.outside = ["example-outsider"]
    lines = json.dumps(run(fake, settings(WANTED, prune=True), do_apply=True)[1])
    for secret in ("made-up-token-value", PERSON["name"], PERSON["email"], "previous", "body"):
        assert secret not in lines
    assert "example-customer" in lines  # of a person only the login


def test_the_entry_point_asks_only_for_settings_the_role_has_and_never_logs_the_token() -> None:
    tasks = (ROLE / "tasks/github_teams.yml").read_text(encoding="utf-8")
    known = set(yaml.safe_load((ROLE / "defaults/main.yml").read_text(encoding="utf-8")))
    asked = set(re.findall(r"\bforgejo_github_[a-z_]+\b", tasks))
    registered = set(re.findall(r"register: (\w+)", tasks))
    assert asked - known - registered == set()
    assert {name for name in known if name.startswith("forgejo_github_teams")} <= asked
    steps = yaml.safe_load(tasks)
    token = next(step for step in steps if step["name"] == "Read the owner's GitHub token from gh")
    assert token["no_log"] is True and token["ansible.builtin.command"]["argv"] == ["gh", "auth", "token"]
    program = (ROLE / "files/github_teams.py").read_text(encoding="utf-8")
    keys = set(re.findall(r'settings\["([a-z_]+)"\]', program))
    assert keys and all(f'"{key}":' in tasks for key in keys)


def test_every_setting_is_documented_with_a_neutral_default() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text(encoding="utf-8"))
    names = sorted(name for name in defaults if name.startswith("forgejo_github_teams"))
    specs = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text(encoding="utf-8"))["argument_specs"]
    readme = (ROLE / "README.md").read_text(encoding="utf-8")
    guide = (ROLE / "docs/github-teams.md").read_text(encoding="utf-8")
    assert "github_teams" in specs
    for name in names:
        assert specs["github_teams"]["options"][name]["description"], name
        assert f"| `{name}` |" in readme and f"`{name}`" in guide, name
    assert defaults["forgejo_github_teams_mode"] == "plan" and defaults["forgejo_github_teams_prune"] is False
    assert defaults["forgejo_github_teams_organization"] == ""
    assert defaults["forgejo_github_teams_base_permission"] == "none"
    assert defaults["forgejo_github_teams_outside_collaborators"] == "report"
    for name in ("", "_never", "_paid_repositories", "_paid_allowed"):
        assert defaults[f"forgejo_github_teams{name}"] == []
