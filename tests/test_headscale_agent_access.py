# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Headscale agent_access: one root-only API key for the agents' proxy, never logged, renewed safely."""

from pathlib import Path
from typing import Any

import yaml

ROLE = Path(__file__).resolve().parents[1] / "roles" / "headscale"
TASKS = ("agent_access.yml", "agent_access/new_key.yml")


def tasks_of(name: str) -> list[dict[str, Any]]:
    return yaml.safe_load((ROLE / "tasks" / name).read_text("utf-8"))


def all_tasks() -> list[dict[str, Any]]:
    return [t for name in TASKS for t in tasks_of(name)]


def text(task: dict[str, Any]) -> str:
    return yaml.safe_dump(task)


def test_entry_point_is_documented() -> None:
    specs = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text("utf-8"))
    entry = specs["argument_specs"]["agent_access"]
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text("utf-8"))
    for name, spec in entry["options"].items():
        assert name in defaults, name
        if not str(spec["default"]).startswith("http://127.0.0.1:{{"):
            assert spec["default"] == defaults[name], name
    assert "agent_access" in (ROLE / "README.md").read_text("utf-8")


SECRET_MARKERS = (
    "Bearer",
    "_saved.key",
    "_new.key",
    "__headscale_agent_created",
    "__headscale_agent_record_file",
    "__headscale_agent_new:",
    "__headscale_agent_new |",
    "__headscale_agent_saved:",
    "headscale_agent_api_key:",
)


def test_every_task_touching_the_key_is_not_logged() -> None:
    touched = [t for t in all_tasks() if any(m in text(t) for m in SECRET_MARKERS)]
    assert len(touched) >= 10
    for task in touched:
        assert task.get("no_log") is True, task["name"]


def test_record_and_directory_are_root_only() -> None:
    directory = next(
        t for t in tasks_of("agent_access.yml") if "ansible.builtin.file" in t
    )
    assert directory["ansible.builtin.file"]["mode"] == "0700"
    assert directory["ansible.builtin.file"]["owner"] == "root"
    save = next(
        t for t in tasks_of("agent_access/new_key.yml") if "ansible.builtin.copy" in t
    )
    assert save["ansible.builtin.copy"]["mode"] == "0600"
    assert save["ansible.builtin.copy"]["owner"] == "root"


def test_api_calls_stay_on_this_host() -> None:
    for task in all_tasks():
        uri = task.get("ansible.builtin.uri")
        if uri:
            assert uri["url"].startswith("{{ headscale_agent_local_url }}/"), task[
                "name"
            ]
            assert uri["use_proxy"] is False
            assert uri["follow_redirects"] == "none"
    spec = tasks_of("agent_access.yml")[1]["ansible.builtin.assert"]["that"]
    assert any("127\\\\.0\\\\.0\\\\.1" in rule for rule in spec)


def test_a_working_key_is_kept_and_a_new_one_only_made_when_needed() -> None:
    tasks = tasks_of("agent_access.yml")
    include = next(t for t in tasks if "ansible.builtin.include_tasks" in t)
    assert include["when"] == "not (__headscale_agent_keep | bool)"
    keep = next(
        t
        for t in tasks
        if "__headscale_agent_keep" in t.get("ansible.builtin.set_fact", {})
    )
    rule = keep["ansible.builtin.set_fact"]["__headscale_agent_keep"]
    assert "status == 200" in rule and "headscale_agent_api_key_renew_days" in rule


def test_old_key_is_expired_only_after_the_new_one_is_saved() -> None:
    names = [
        next(iter(k for k in t if k.startswith("ansible.")))
        for t in tasks_of("agent_access/new_key.yml")
    ]
    bodies = [text(t) for t in tasks_of("agent_access/new_key.yml")]
    save = names.index("ansible.builtin.copy")
    expire = next(i for i, b in enumerate(bodies) if "'expire'" in b)
    check = next(i for i, n in enumerate(names) if n == "ansible.builtin.assert")
    assert check < save < expire
    assert (
        "__headscale_agent_saved.prefix != __headscale_agent_new.prefix"
        in bodies[expire]
    )


def test_key_is_proven_before_it_is_handed_over() -> None:
    tasks = tasks_of("agent_access.yml")
    accept = next(
        i for i, t in enumerate(tasks) if t["name"].startswith("Agent key: accept")
    )
    hand = next(
        i
        for i, t in enumerate(tasks)
        if "headscale_agent_api_key" in t.get("ansible.builtin.set_fact", {})
    )
    assert accept < hand
    assert tasks[accept]["ansible.builtin.uri"]["status_code"] == 200


def test_cli_runs_inside_the_headscale_container() -> None:
    role_vars = yaml.safe_load((ROLE / "vars/main.yml").read_text("utf-8"))
    cli = role_vars["__headscale_cli"]
    assert cli[1:] == [
        "exec",
        "{{ headscale_container_name | default('headscale') }}",
        "headscale",
    ]
    assert role_vars["headscale_file"]["agent_api_key"].endswith(
        '/agent-api-key.json") }}'
    ) or ("agent-api-key.json" in role_vars["headscale_file"]["agent_api_key"])
