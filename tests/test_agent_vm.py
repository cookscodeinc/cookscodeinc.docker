# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Protect the fixture-only VM provisioning sequence."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PLAY = yaml.safe_load((ROOT / "playbooks/agent_vm.yml").read_text())[0]


def test_fixture_creation_requires_explicit_approval() -> None:
    assert PLAY["hosts"] == "agent_vm_hypervisors"
    assert (
        PLAY["vars"]["agent_vm_effective_create_approved"]
        == "{{ agent_vm_create_approved | default(false) }}"
    )
    assert PLAY["any_errors_fatal"] is True
    assert PLAY["pre_tasks"][-1]["ansible.builtin.meta"] == "end_play"
    assert PLAY["pre_tasks"][-1]["when"] == (
        "not (agent_vm_effective_create_approved | bool) or ansible_check_mode"
    )


def test_installation_and_verified_image_precede_network_and_guest() -> None:
    roles = [task for task in PLAY["tasks"] if "ansible.builtin.include_role" in task]
    assert [task["ansible.builtin.include_role"]["name"] for task in roles] == [
        "cookscodeinc.pkgs.libvirt",
        "cookscodeinc.utils.cloud_image",
        "cookscodeinc.utils.libvirt_guest",
        "cookscodeinc.utils.libvirt_network",
        "cookscodeinc.utils.libvirt_guest",
    ]
    assert roles[2]["vars"]["libvirt_guest_create_approved"] is False
    assert roles[2]["vars"]["libvirt_guest_network"] == ""
    assert roles[4]["vars"]["libvirt_guest_create_approved"] is True
    assert (
        roles[4]["vars"]["libvirt_guest_image_path"]
        == "{{ cloud_image_verified_path }}"
    )
    assert (
        roles[4]["vars"]["libvirt_guest_image_sha256"]
        == "{{ cloud_image_verified_sha256 }}"
    )


def test_no_agent_workloads_or_gateway_roles() -> None:
    for task in PLAY["tasks"]:
        role = task.get("ansible.builtin.include_role", {}).get("name", "")
        assert not role.startswith("cookscodeinc.docker.")


def test_release_and_nested_cpu_policy_propagate_consistently() -> None:
    assert PLAY["vars"]["agent_vm_effective_ubuntu_version"] == (
        "{{ agent_vm_ubuntu_version | default('24.04') }}"
    )
    assert PLAY["vars"]["agent_vm_effective_nested_virtualization"] == (
        "{{ agent_vm_nested_virtualization | default(false) }}"
    )
    roles = [task for task in PLAY["tasks"] if "ansible.builtin.include_role" in task]
    assert roles[1]["vars"]["cloud_image_ubuntu_version"] == (
        "{{ agent_vm_effective_ubuntu_version }}"
    )
    for index in (2, 4):
        assert roles[index]["vars"]["libvirt_guest_ubuntu_version"] == (
            "{{ agent_vm_effective_ubuntu_version }}"
        )
        assert roles[index]["vars"]["libvirt_guest_nested_virtualization"] == (
            "{{ agent_vm_effective_nested_virtualization }}"
        )
