# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exercise approved acceptance without Docker or infrastructure changes."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "approved,check", [(False, False), (True, True), (True, False)]
)
def test_standalone_acceptance(tmp_path: Path, approved: bool, check: bool) -> None:
    executable = shutil.which("ansible-playbook")
    if executable is None:
        pytest.skip("Ansible CLI not installed")
    play = tmp_path / "playbooks"
    play.mkdir()
    role = tmp_path / "roles/ollama"
    (role / "tasks").mkdir(parents=True)
    (role / "files").mkdir()
    shutil.copy(ROOT / "playbooks/ollama_worker_acceptance.yml", play)
    shutil.copy(ROOT / "roles/ollama/tasks/worker_acceptance.yml", role / "tasks")
    marker = tmp_path / "called"
    (role / "files/worker_acceptance.py").write_text(
        "import pathlib, sys, json\n"
        f"pathlib.Path({str(marker)!r}).write_text(json.dumps(sys.argv[1:]))\n"
        "print(json.dumps({'verified_fixture': True}))\n"
    )
    playbook = yaml.safe_load((play / "ollama_worker_acceptance.yml").read_text())[0]
    assert playbook["gather_facts"] is False
    assert playbook["become"] is False
    assert "ansible.builtin.include_role" not in playbook["tasks"][0]
    variables = {
        "ollama_worker_acceptance_approved": approved,
        "ollama_worker_acceptance_model": "fixture:local",
        "ollama_worker_acceptance_digest": "a" * 64,
    }
    args = [
        executable,
        "-i",
        "localhost,",
        str(play / "ollama_worker_acceptance.yml"),
        "-e",
        json.dumps(variables),
    ]
    if check:
        args.append("--check")
    result = subprocess.run(
        args,
        cwd=tmp_path,
        env={**os.environ, "ANSIBLE_NOCOWS": "1"},
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert marker.exists() == (approved and not check)
    if marker.exists():
        assert json.loads(marker.read_text()) == [
            "--container",
            "ollama",
            "--model",
            "fixture:local",
            "--digest",
            "a" * 64,
            "--count",
            "1",
            "--approve-local-inference",
        ]
