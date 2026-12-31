# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Steps that plays used to hold: each role does them itself, in the same order and with the same conditions."""

from pathlib import Path

import pytest
import yaml

ROLES = Path(__file__).resolve().parents[1] / "roles"


def load(relative: str) -> list:
    return yaml.safe_load((ROLES / relative).read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ["codex", "claude"])
def test_sign_in_checks_consent_host_and_container_before_it_starts(name: str) -> None:
    steps = load(f"desktop_commander/tasks/{name}_enroll.yml")
    assert [step["name"] for step in steps[:4]] == [
        "Require explicit owner consent and the existing local deployment",
        "Verify local host identity",
        "Verify the owner can access the existing local container",
        "Require the running container without changing host privileges",
    ]
    first = steps[0]["ansible.builtin.assert"]["that"]
    assert (
        'desktop_commander_enroll_host == "" or ansible_play_hosts_all == [desktop_commander_enroll_host]'
        in first
    )
    assert steps[2]["no_log"] is True and steps[2]["become"] is False
    assert steps[-1]["become"] is False and "enrollment" in str(steps[-1])


def test_nginx_leaves_stopped_routes_out_before_its_preflight() -> None:
    main = load("nginx/tasks/main.yml")
    assert main[0]["ansible.builtin.include_tasks"] == "backends.yml"
    assert main[1]["ansible.builtin.include_tasks"] == "preflight/main.yml"
    (block,) = load("nginx/tasks/backends.yml")
    assert block["become"] is True
    join = block["block"][-1]["community.docker.docker_network"]
    assert join == {
        "name": "{{ nginx_proxy_network_name }}",
        "driver": "bridge",
        "connected": "{{ _nginx_backends }}",
        "appends": True,
    }


@pytest.mark.parametrize(
    "role",
    [
        "open_webui",
        "searxng",
        "mcp_inspector",
        "docker_mcp_gateway",
        "longmemory",
        "freellmapi",
    ],
)
def test_the_role_makes_its_shared_network_before_its_stack(role: str) -> None:
    first = load(f"{role}/tasks/state/install.yml")[0]
    assert first["community.docker.docker_network"] == {
        "name": f"{{{{ {role}_shared_network }}}}",
        "driver": "bridge",
        "appends": True,
    }
    assert first["when"] == f"{role}_shared_network | default('') | length > 0"


@pytest.mark.parametrize(
    "role,setting",
    [
        ("open_webui", "open_webui_ollama_container"),
        ("ollama", "ollama_open_webui_network"),
    ],
)
def test_the_two_apps_join_each_other_only_when_set(role: str, setting: str) -> None:
    last = load(f"{role}/tasks/state/install.yml")[-1]
    assert (
        f"{setting} | length > 0" in last["when"]
        and "not ansible_check_mode" in last["when"]
    )
    assert last["community.docker.docker_network"]["appends"] is True
    assert (
        yaml.safe_load(
            (ROLES / role / "defaults/main.yml").read_text(encoding="utf-8")
        )[setting]
        == ""
    )


def test_ci_guests_are_checked_before_anybody_signs_in() -> None:
    steps = load("forgejo/tasks/ci_runner/guest_checks.yml")
    assert [step["name"] for step in steps] == [
        "Remove only the registrations of a guest whose host key is not pinned: nobody can sign in to it",
        "Pass over a guest whose VM is not created yet",
        "Require runner names that no other CI guest lists",
    ]
