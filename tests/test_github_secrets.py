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
    """Made-up repositories with the names of their secrets; `set` is the made-up gh."""

    def __init__(self, held: list[str]) -> None:
        self.secrets = {APP: list(held)}
        self.sets: list[tuple[str, str, str]] = []
        self.refuse = ""

    def __call__(self, method: str, path: str, _body: dict[str, Any] | None = None) -> tuple[int, Any]:
        assert method == "GET", "the program writes through gh only"
        name = "/".join(path.split("/")[2:4])
        if name not in self.secrets:
            return 404, {"message": "Not Found"}
        page = int(path.rsplit("page=", 1)[1])
        held = sorted(self.secrets[name])[(page - 1) * 100:page * 100]
        return 200, {"total_count": len(self.secrets[name]), "secrets": [{"name": item} for item in held]}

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
