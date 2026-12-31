# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Removal and credential-lifecycle tests: both roles end to end against fake guests.

tests/lifecycle/bin holds a fake ssh (public-key auth enforced against the fake guest's authorized_keys),
ssh-keyscan, sudo and docker; tests/lifecycle/machines.sh runs the play for several fake guests at once, because
nearly all the time of these tests is Ansible running modules. The scripts exit non-zero on the first failed check.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NEEDS = ("ssh-keygen", "ansible-playbook", "ansible")


def tool_path() -> str:
    """PATH with the running interpreter's bin directory (the project venv) first."""
    return os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])


def test_lifecycle_tools_are_available() -> None:
    """Never skip: a CI image without ssh-keygen or a venv without Ansible is a failure."""
    missing = [tool for tool in NEEDS if shutil.which(tool, path=tool_path()) is None]
    assert not missing, f"lifecycle tests need {missing} on PATH (openssh-client, the project venv)"


@pytest.mark.parametrize("script", ["run_identity.sh", "run_image.sh"])
def test_lifecycle(script: str, tmp_path: Path) -> None:
    env = dict(os.environ, TMPDIR=str(tmp_path), PATH=tool_path())
    result = subprocess.run(
        ["bash", str(ROOT / "tests/lifecycle" / script), str(ROOT)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=900,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
    assert "CHECKS PASSED" in result.stdout
