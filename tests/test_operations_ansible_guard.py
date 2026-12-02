# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exercise the real local Molecule guard with synthetic inventory only."""

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / "tests/molecule/runtime-guard.yml"
SYNTHETIC = ROOT / "tests/fixtures/operations_policy/synthetic.yml"

TARGET = {
    "ansible_host": "192.0.2.10",
    "ansible_connection": "ssh",
    "molecule_disposable": True,
    "molecule_verify_paths": ["/synthetic-fixture"],
}


def local_environment(tmp_path: Path) -> dict[str, str]:
    config = tmp_path / "ansible.cfg"
    config.write_text(
        "[defaults]\nhost_key_checking = True\nnocows = True\nretry_files_enabled = False\n"
    )
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "ANSIBLE_CONFIG": str(config),
        "ANSIBLE_NOCOWS": "1",
        "ANSIBLE_LOCAL_TEMP": str(tmp_path / "ansible-local"),
    }


def test_guard_remains_local_and_nonmutating() -> None:
    plays = yaml.safe_load(GUARD.read_text())
    assert len(plays) == 1
    play = plays[0]
    assert play["hosts"] == "localhost"
    assert play["connection"] == "local"
    assert play["become"] is False
    assert play["gather_facts"] is False
    assert len(play["tasks"]) == 2
    assert all("ansible.builtin.assert" in task for task in play["tasks"])


@pytest.mark.parametrize(
    ("case", "overrides", "opt_in", "expected"),
    [
        ("marked", {}, True, True),
        ("no_opt_in", {}, False, False),
        ("unmarked", {"molecule_disposable": False}, True, False),
        ("local", {"ansible_connection": "local"}, True, False),
        ("loopback_ipv4", {"ansible_host": "127.0.0.1"}, True, False),
        ("loopback_ipv6", {"ansible_host": "::1"}, True, False),
        ("no_expectations", {"molecule_verify_paths": []}, True, False),
        ("no_inventory_env", {}, True, False),
        ("no_targets", {}, True, False),
    ],
)
def test_actual_local_guard(
    tmp_path: Path, case: str, overrides: dict[str, Any], opt_in: bool, expected: bool
) -> None:
    inventory = tmp_path / "inventory.yml"
    hosts = {} if case == "no_targets" else {"synthetic-fixture": TARGET | overrides}
    inventory.write_text(
        yaml.safe_dump({"all": {"children": {"molecule_targets": {"hosts": hosts}}}})
    )
    env = local_environment(tmp_path)
    env["MOLECULE_ALLOW_RUNTIME"] = "1" if opt_in else "0"
    if case != "no_inventory_env":
        env["MOLECULE_TEST_INVENTORY"] = str(inventory)
    # Execute only the local assertion play, never converge or verify a target.
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ansible.cli.playbook",
            "-i",
            str(inventory),
            str(GUARD),
        ],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert (result.returncode == 0) is expected, result.stdout + result.stderr
    assert "PLAY RECAP" in result.stdout
    assert "UNREACHABLE!" not in result.stdout
    assert "changed=0" in result.stdout
    if not expected:
        assert (
            "Use an explicitly supplied disposable" in result.stdout
            or "Mark disposable SSH targets" in result.stdout
        ), result.stdout


def test_actual_synthetic_ansible_acceptance(tmp_path: Path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ansible.cli.playbook",
            "-i",
            "localhost,",
            "-c",
            "local",
            str(SYNTHETIC),
        ],
        env=local_environment(tmp_path),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "SYNTHETIC_ANSIBLE_ACCEPTED" in result.stdout
    assert "changed=0" in result.stdout
    assert "failed=0" in result.stdout
