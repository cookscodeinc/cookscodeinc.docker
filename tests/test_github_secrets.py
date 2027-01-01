# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline tests for the Actions secrets program (roles/forgejo/files/github_secrets.py), against a made-up GitHub
and a made-up `gh`."""

import json
import runpy
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/forgejo"
PROGRAM = runpy.run_path(str(ROLE / "files/github_secrets.py"))
APP = "example-org/example-app"
VALUES = {"vault_example_api_key": "made-up-value-one", "vault_example_deploy_token": "made-up-value-two"}
WANTED = [{"name": APP, "secrets": [{"name": "EXAMPLE_API_KEY", "value_from": "vault_example_api_key"},
                                    {"name": "example_deploy_token", "value_from": "vault_example_deploy_token"}]}]


class FakeGitHub:
    """Made-up repositories with the names of their secrets and with their variables; `set` is the made-up gh."""

    def __init__(self, held: list[str], variables: dict[str, str] | None = None) -> None:
        self.secrets = {APP: list(held)}
        self.variables = {APP: dict(variables or {})}
        self.sets: list[tuple[str, str, str]] = []
        self.writes: list[tuple[str, str, Any]] = []
        self.refuse = ""

    def __call__(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        name = "/".join(path.split("/")[2:4])
        if name not in self.secrets:
            return 404, {"message": "Not Found"}
        if "/actions/variables" in path:
            return self.variable(method, path, name, body)
        assert method == "GET", "the program writes secrets through gh only"
        page = int(path.rsplit("page=", 1)[1])
        held = sorted(self.secrets[name])[(page - 1) * 100:page * 100]
        return 200, {"total_count": len(self.secrets[name]), "secrets": [{"name": item} for item in held]}

    def variable(self, method: str, path: str, name: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        held = self.variables[name]
        if method == "GET":
            page = int(path.rsplit("page=", 1)[1])
            shown = sorted(held)[(page - 1) * 30:page * 30]
            return 200, {"total_count": len(held), "variables": [{"name": item, "value": held[item]}
                                                                 for item in shown]}
        self.writes.append((method, path, body))
        assert body is not None
        if self.refuse:
            return 403, {"message": self.refuse}
        if method == "POST":
            assert path.endswith("/actions/variables")
            if body["name"] in held:
                return 409, {"message": "Already exists"}
            held[body["name"]] = body["value"]
            return 201, None
        assert method == "PATCH" and path.rsplit("/", 1)[1] in held
        held[path.rsplit("/", 1)[1]] = body["value"]
        return 204, None

    def set(self, repository: str, name: str, value: str) -> tuple[int, str]:
        self.sets.append((repository, name, value))
        if self.refuse:
            return 1, f"{self.refuse} {value}"
        if name not in self.secrets[repository]:
            self.secrets[repository].append(name)
        return 0, ""


def run(github: FakeGitHub, state: dict[str, Any], do_apply: bool = False, wanted: list[dict[str, Any]] | None = None,
        values: dict[str, Any] | None = None) -> tuple[int, list[dict[str, Any]], list[dict[str, Any]]]:
    out: list[dict[str, Any]] = []
    saved: list[dict[str, Any]] = []
    settings = {"repositories": WANTED if wanted is None else wanted, "state_file": "unused"}
    failures = PROGRAM["run"](github, github.set, settings, VALUES if values is None else values, state, do_apply,
                              out.append, lambda now: saved.append(json.loads(json.dumps(now))))
    return failures, out, saved


def no_value_in(*things: Any) -> bool:
    text = json.dumps(things)
    return not any(value in text for value in VALUES.values())


def test_the_plan_prints_names_only_and_changes_nothing() -> None:
    github = FakeGitHub(["EXAMPLE_API_KEY", "OLD_TOKEN"])
    state: dict[str, Any] = {}
    failures, out, saved = run(github, state)
    assert failures == 0 and github.sets == [] and saved == []
    assert out == [
        {"action": "set_secret", "repository": APP, "secret": "EXAMPLE_API_KEY", "reason": "not recorded"},
        {"action": "set_secret", "repository": APP, "secret": "EXAMPLE_DEPLOY_TOKEN", "reason": "missing"},
        {"action": "unnamed", "repository": APP, "secret": "OLD_TOKEN"},
    ]
    assert no_value_in(out, state)


def test_apply_sets_each_secret_through_gh_and_a_second_plan_is_clean() -> None:
    github = FakeGitHub([])
    state: dict[str, Any] = {}
    failures, out, saved = run(github, state, do_apply=True)
    assert failures == 0 and [line["status"] for line in out] == ["set", "set"]
    assert github.sets == [(APP, "EXAMPLE_API_KEY", "made-up-value-one"),
                           (APP, "EXAMPLE_DEPLOY_TOKEN", "made-up-value-two")]
    assert len(saved) == 2 and sorted(saved[-1]["fingerprints"]) == [f"{APP}/EXAMPLE_API_KEY",
                                                                     f"{APP}/EXAMPLE_DEPLOY_TOKEN"]
    assert no_value_in(out, saved, state)
    again = run(github, state, do_apply=True)
    assert again[1] == [{"action": "ok", "repository": APP, "secret": "EXAMPLE_API_KEY"},
                        {"action": "ok", "repository": APP, "secret": "EXAMPLE_DEPLOY_TOKEN"}]
    assert len(github.sets) == 2 and again[2] == []


def test_a_changed_value_is_seen_by_its_fingerprint() -> None:
    github = FakeGitHub([])
    state: dict[str, Any] = {}
    run(github, state, do_apply=True)
    changed = {**VALUES, "vault_example_api_key": "made-up-value-three"}
    _failures, out, _saved = run(github, state, values=changed)
    assert out[0] == {"action": "set_secret", "repository": APP, "secret": "EXAMPLE_API_KEY", "reason": "changed"}
    assert out[1]["action"] == "ok"
    assert "made-up-value-three" not in json.dumps([out, state])


def test_the_same_value_has_another_fingerprint_with_another_salt() -> None:
    assert PROGRAM["fingerprint"]("salt-a", "value") != PROGRAM["fingerprint"]("salt-b", "value")
    first, second = {}, {}
    run(FakeGitHub([]), first, do_apply=True)
    run(FakeGitHub([]), second, do_apply=True)
    assert first["salt"] != second["salt"] and first["fingerprints"] != second["fingerprints"]


def test_a_secret_gh_refuses_is_a_failure_and_is_not_recorded() -> None:
    github = FakeGitHub([])
    github.refuse = "HTTP 403: refused for"
    state: dict[str, Any] = {}
    failures, out, saved = run(github, state, do_apply=True)
    assert failures == 2 and saved == [] and state["fingerprints"] == {}
    assert [line["status"] for line in out] == ["failed", "failed"]
    assert out[0]["error"] == "HTTP 403: refused for ***"
    assert no_value_in(out, state)


def test_a_secret_github_has_and_the_settings_do_not_name_is_never_touched() -> None:
    github = FakeGitHub(["OLD_TOKEN"])
    _failures, out, _saved = run(github, {}, do_apply=True, wanted=[{"name": APP, "secrets": []}])
    assert out == [{"action": "unnamed", "repository": APP, "secret": "OLD_TOKEN"}] and github.sets == []


@pytest.mark.parametrize(
    ("wanted", "values", "word"),
    [
        ([{"name": APP, "secrets": [{"name": "1BAD", "value_from": "vault_example_api_key"}]}], VALUES,
         "is not a name GitHub accepts"),
        ([{"name": APP, "secrets": [{"name": "github_token", "value_from": "vault_example_api_key"}]}], VALUES,
         "is not a name GitHub accepts"),
        ([{"name": APP, "secrets": [{"name": "BAD NAME", "value_from": "vault_example_api_key"}]}], VALUES,
         "is not a name GitHub accepts"),
        ([{"name": APP, "secrets": [{"name": "A", "value_from": "vault_example_api_key"},
                                    {"name": "a", "value_from": "vault_example_api_key"}]}], VALUES, "named twice"),
        ([{"name": APP, "secrets": [{"name": "A"}]}], VALUES, "does not say where its value comes from"),
        ([{"name": APP, "secrets": [{"name": "A", "value_from": "vault_missing"}]}], VALUES, "has no value"),
        ([{"name": APP, "secrets": [{"name": "A", "value_from": "vault_example_api_key"}]}],
         {"vault_example_api_key": ""}, "has no value"),
        ([{"name": "example-app", "secrets": []}], VALUES, "the name must be owner/name"),
        ([{"name": APP, "secrets": []}, {"name": APP, "secrets": []}], VALUES, "named twice"),
    ],
)
def test_unusable_settings_are_refused_before_github_is_read(wanted: list[dict[str, Any]], values: dict[str, Any],
                                                            word: str) -> None:
    class Unreachable:
        def __call__(self, *_args: Any) -> tuple[int, Any]:
            raise AssertionError("GitHub was read")

        def set(self, *_args: Any) -> tuple[int, str]:
            raise AssertionError("gh was called")

    out: list[dict[str, Any]] = []
    unreachable = Unreachable()
    failures = PROGRAM["run"](unreachable, unreachable.set, {"repositories": wanted, "state_file": "unused"},
                              values, {}, True, out.append)
    assert failures >= 1 and {line["action"] for line in out} == {"refuse"}
    assert any(word in line["reason"] for line in out), out
    assert no_value_in(out)


def test_a_repository_that_cannot_be_read_fails_and_the_others_go_on() -> None:
    github = FakeGitHub([])
    wanted = [{"name": "example-org/example-missing", "secrets": []}, *WANTED]
    failures, out, _saved = run(github, {}, wanted=wanted)
    assert failures == 1 and out[0]["action"] == "error" and out[1]["action"] == "set_secret"


def test_more_than_one_page_of_secrets_is_read() -> None:
    github = FakeGitHub([f"SECRET_{n:03d}" for n in range(150)])
    _failures, out, _saved = run(github, {}, wanted=[{"name": APP, "secrets": []}])
    assert len(out) == 150


FLAGS = [{"name": APP, "secrets": [], "variables": [{"name": "EXAMPLE_FLAG", "value": "true"},
                                                    {"name": "example_channel", "value": "stable"}]}]
VARIABLES = "/repos/example-org/example-app/actions/variables"


def test_the_plan_prints_each_variable_with_its_value_and_changes_nothing() -> None:
    github = FakeGitHub([], {"EXAMPLE_FLAG": "false", "OLD_FLAG": "1"})
    failures, out, saved = run(github, {}, wanted=FLAGS)
    assert failures == 0 and github.writes == [] and github.sets == [] and saved == []
    assert out == [
        {"action": "set_variable", "repository": APP, "variable": "EXAMPLE_FLAG", "reason": "differs",
         "from": "false", "to": "true"},
        {"action": "set_variable", "repository": APP, "variable": "EXAMPLE_CHANNEL", "reason": "missing",
         "to": "stable"},
        {"action": "unnamed", "repository": APP, "variable": "OLD_FLAG"},
    ]


def test_apply_creates_a_missing_variable_updates_a_differing_one_and_a_second_plan_is_clean() -> None:
    github = FakeGitHub([], {"EXAMPLE_FLAG": "false", "OLD_FLAG": "1"})
    state: dict[str, Any] = {}
    failures, out, saved = run(github, state, do_apply=True, wanted=FLAGS)
    assert failures == 0 and [line.get("status") for line in out] == ["set", "set", None]
    assert github.writes == [("PATCH", f"{VARIABLES}/EXAMPLE_FLAG", {"name": "EXAMPLE_FLAG", "value": "true"}),
                             ("POST", VARIABLES, {"name": "EXAMPLE_CHANNEL", "value": "stable"})]
    assert github.variables[APP] == {"EXAMPLE_FLAG": "true", "EXAMPLE_CHANNEL": "stable", "OLD_FLAG": "1"}
    assert saved == [] and state["fingerprints"] == {}  # a variable can be read, so no fingerprint is kept
    again = run(github, state, do_apply=True, wanted=FLAGS)
    assert again[1] == [{"action": "ok", "repository": APP, "variable": "EXAMPLE_FLAG"},
                        {"action": "ok", "repository": APP, "variable": "EXAMPLE_CHANNEL"},
                        {"action": "unnamed", "repository": APP, "variable": "OLD_FLAG"}]
    assert len(github.writes) == 2


def test_a_variable_github_refuses_is_a_failure_with_github_s_words() -> None:
    github = FakeGitHub([], {"EXAMPLE_FLAG": "false"})
    github.refuse = "Resource not accessible"
    failures, out, _saved = run(github, {}, do_apply=True, wanted=FLAGS)
    assert failures == 2 and [(line["status"], line["error"]) for line in out] == [
        ("failed", "Resource not accessible"), ("failed", "Resource not accessible")]
    assert github.variables[APP] == {"EXAMPLE_FLAG": "false"}


def test_an_entry_may_name_variables_only_or_secrets_and_variables() -> None:
    only = [{"name": APP, "variables": [{"name": "EXAMPLE_FLAG", "value": "true"}]}]
    github = FakeGitHub(["OLD_TOKEN"])
    failures, out, _saved = run(github, {}, do_apply=True, wanted=only)
    assert failures == 0 and github.sets == [] and out == [
        {"action": "unnamed", "repository": APP, "secret": "OLD_TOKEN"},
        {"action": "set_variable", "repository": APP, "variable": "EXAMPLE_FLAG", "reason": "missing", "to": "true",
         "status": "set"}]
    both = [{**WANTED[0], "variables": only[0]["variables"]}]
    github = FakeGitHub([])
    state: dict[str, Any] = {}
    failures, out, _saved = run(github, state, do_apply=True, wanted=both)
    assert failures == 0 and [(line["action"], line["status"]) for line in out] == [
        ("set_secret", "set"), ("set_secret", "set"), ("set_variable", "set")]
    assert len(github.sets) == 2 and github.variables[APP] == {"EXAMPLE_FLAG": "true"}
    assert no_value_in(out, state)  # a variable's value is printed, a secret's never


def test_an_entry_without_variables_reads_and_prints_no_variable() -> None:
    github = FakeGitHub([], {"OLD_FLAG": "1"})
    paths: list[str] = []

    def call(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        paths.append(path)
        return github(method, path, body)

    out: list[dict[str, Any]] = []
    PROGRAM["run"](call, github.set, {"repositories": WANTED, "state_file": "unused"}, VALUES, {}, True, out.append)
    assert not any("variables" in path for path in paths) and all("secret" in line for line in out)


def test_more_than_one_page_of_variables_is_read() -> None:
    github = FakeGitHub([], {f"FLAG_{n:03d}": "1" for n in range(70)})
    _failures, out, _saved = run(github, {}, wanted=[{"name": APP, "variables": []}])
    assert len(out) == 70 and {line["action"] for line in out} == {"unnamed"}


def test_variables_that_cannot_be_read_are_an_error() -> None:
    github = FakeGitHub([])
    github.variable = lambda *_args: (403, {"message": "refused"})  # type: ignore[method-assign]
    failures, out, _saved = run(github, {}, wanted=FLAGS)
    assert failures == 1 and out == [{"action": "error", "repository": APP,
                                      "reason": "cannot read the variables (HTTP 403)"}]


@pytest.mark.parametrize(
    ("entry", "word"),
    [
        ({"name": APP}, "names neither secrets nor variables"),
        ({"name": APP, "variables": [{"name": "1BAD", "value": "true"}]}, "is not a name GitHub accepts"),
        ({"name": APP, "variables": [{"name": "github_flag", "value": "true"}]}, "is not a name GitHub accepts"),
        ({"name": APP, "variables": [{"value": "true"}]}, "a variable is not a name GitHub accepts"),
        ({"name": APP, "variables": [{"name": "A", "value": "1"}, {"name": "a", "value": "2"}]}, "named twice"),
        ({"name": APP, "variables": [{"name": "A", "value": True}]}, "A must have a value that is text"),
        ({"name": APP, "variables": [{"name": "A"}]}, "A must have a value that is text"),
    ],
)
def test_unusable_variables_are_refused_before_github_is_read(entry: dict[str, Any], word: str) -> None:
    def unreachable(*_args: Any) -> tuple[int, Any]:
        raise AssertionError("GitHub was read")

    out: list[dict[str, Any]] = []
    failures = PROGRAM["run"](unreachable, unreachable, {"repositories": [entry], "state_file": "unused"}, VALUES,
                              {}, True, out.append)
    assert failures >= 1 and {line["action"] for line in out} == {"refuse"}
    assert any(word in line["reason"] for line in out), out


def test_the_command_line_keeps_the_fingerprints_in_a_private_file(tmp_path: Path, monkeypatch, capsys) -> None:
    settings, values, state = tmp_path / "settings.json", tmp_path / "values.json", tmp_path / "state/state.json"
    settings.write_text(json.dumps({"repositories": [], "state_file": str(state)}), encoding="utf-8")
    values.write_text(json.dumps(VALUES), encoding="utf-8")
    monkeypatch.delenv("GH_TOKEN", raising=False)
    assert PROGRAM["main"]([str(settings), str(values)]) == 2
    monkeypatch.setenv("GH_TOKEN", "example-token")
    assert PROGRAM["main"]([str(settings), str(values), "--apply"]) == 0
    printed = capsys.readouterr()
    assert json.loads(printed.out.splitlines()[-1]) == {"action": "done", "applied": True, "failures": 0}
    assert "example-token" not in printed.out + printed.err and no_value_in(printed.out, printed.err)
    assert PROGRAM["main"]([str(settings)]) == 2


def test_the_value_reaches_gh_on_standard_input_only(monkeypatch) -> None:
    seen: dict[str, Any] = {}

    class Done:
        returncode, stderr = 0, ""

    def fake_run(argv: list[str], **options: Any) -> Done:
        seen.update(argv=argv, options=options)
        return Done()

    setter = PROGRAM["gh_setter"]
    monkeypatch.setattr(setter.__globals__["subprocess"], "run", fake_run)
    assert setter("example-token")(APP, "EXAMPLE_API_KEY", "made-up-value-one") == (0, "")
    assert seen["argv"] == ["gh", "secret", "set", "EXAMPLE_API_KEY", "--repo", APP, "--app", "actions"]
    assert seen["options"]["input"] == "made-up-value-one" and "made-up-value-one" not in " ".join(seen["argv"])
    assert seen["options"]["env"]["GH_TOKEN"] == "example-token"


def test_the_role_declares_and_documents_the_entry_point() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text(encoding="utf-8"))
    specs = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text(encoding="utf-8"))["argument_specs"]
    names = sorted(name for name in defaults if name.startswith("forgejo_github_secrets"))
    assert names == ["forgejo_github_secrets", "forgejo_github_secrets_mode", "forgejo_github_secrets_state_file"]
    options = specs["github_secrets"]["options"]
    readme = (ROLE / "README.md").read_text(encoding="utf-8")
    tasks = (ROLE / "tasks/github_secrets.yml").read_text(encoding="utf-8")
    for name in names:
        assert name in options and f"`{name}`" in readme and name in tasks, name
    assert defaults["forgejo_github_secrets_mode"] == "plan" and defaults["forgejo_github_secrets"] == []
    values_task = tasks.split("Write the values where only this run can read them", 1)[1].split("- name:", 1)[0]
    assert "no_log: true" in values_task and 'mode: "0600"' in values_task
    assert tasks.index("always:") < tasks.index("Remove the working directory and the values in it")
    assert (ROLE / "docs/github-secrets.md").is_file()
    assert "github-secrets.md" in (ROLE / "docs/architecture.md").read_text(encoding="utf-8")
