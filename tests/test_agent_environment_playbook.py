# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Protect the reusable agent provisioning and security verification contract."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PLAY = yaml.safe_load((ROOT / "playbooks/agent_environment.yml").read_text())[0]


def test_sandbox_precedes_container_deployment() -> None:
    """Host account and inbound SSH boundaries precede the agent service."""
    roles = [
        task["ansible.builtin.include_role"]["name"]
        for task in PLAY["tasks"]
        if "ansible.builtin.include_role" in task
    ]
    assert roles == [
        "cookscodeinc.pkgs.docker_ce",
        "cookscodeinc.pkgs.ssh",
        "cookscodeinc.utils.agent_sandbox",
        "cookscodeinc.docker.desktop_commander",
        "cookscodeinc.docker.freellmapi",
    ]
    assert PLAY["become"] is True
    assert PLAY["any_errors_fatal"] is True
    assert PLAY["hosts"] == "docker_desktop_commander_servers"


def test_runtime_verification_is_not_configuration_only() -> None:
    """Require checks on the actual running agent and its initial process."""
    tasks = PLAY["tasks"]
    runtime = next(
        task for task in tasks if "community.docker.docker_container_exec" in task
    )
    command = runtime["community.docker.docker_container_exec"]
    assert command["user"] == "{{ agent_environment_expected_identity }}"
    assert runtime["changed_when"] is False
    source = command["argv"][2]
    for boundary in (
        "/proc/self/status",
        "/proc/1/status",
        "NoNewPrivs",
        "Seccomp",
        "CapBnd",
        "Groups",
        "/var/run/docker.sock",
        "/dev/kvm",
    ):
        assert boundary in source


def test_gateway_is_opt_in_and_credentials_are_not_logged() -> None:
    """Never deploy the gateway implicitly or write a client secret as root."""
    gateway = next(
        task
        for task in PLAY["tasks"]
        if task.get("ansible.builtin.include_role", {}).get("name")
        == "cookscodeinc.docker.freellmapi"
    )
    assert "agent_environment_manage_gateway | default(false) | bool" in gateway["when"]
    include = next(
        task
        for task in PLAY["tasks"]
        if task.get("ansible.builtin.include_tasks")
        == "tasks/freellmapi_agent_client_key.yml"
    )
    assert "not ansible_check_mode" in include["when"]
    tasks = yaml.safe_load(
        (ROOT / "playbooks/tasks/freellmapi_agent_client_key.yml").read_text()
    )
    key = next(task for task in tasks if "ansible.builtin.copy" in task)
    assert key["no_log"] is True
    assert key["diff"] is False
    assert key["become_user"] == "{{ agent_environment_account }}"
    assert key["ansible.builtin.copy"]["mode"] == "0600"
    assert key["ansible.builtin.copy"]["follow"] is False
    assert key["ansible.builtin.copy"]["unsafe_writes"] is False
    assert "sk-cp-" in tasks[0]["ansible.builtin.assert"]["that"][2]
    assert all(task["no_log"] for task in tasks)


def test_standalone_gateway_key_install_is_narrow_and_opt_in() -> None:
    play = yaml.safe_load(
        (ROOT / "playbooks/freellmapi_agent_client_key.yml").read_text()
    )[0]
    assert play["hosts"] == "docker_desktop_commander_servers"
    assert play["become"] is False
    assert play["gather_facts"] is False
    assert len(play["tasks"]) == 1
    include = play["tasks"][0]
    assert (
        include["ansible.builtin.include_tasks"]
        == "tasks/freellmapi_agent_client_key.yml"
    )
    assert include["when"] == [
        "freellmapi_agent_client_key_approved | default(false) | bool",
        "not ansible_check_mode",
    ]
