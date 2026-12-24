# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Lifecycle of the forgejo role's ci_read_credentials and admin_session entry points against a fake Forgejo.

tests/lifecycle/fake_forgejo.py models the Forgejo 15 API parts the roles use (basic and token authentication,
token scopes and repository limits, restricted accounts, teams, collaborators, Actions secrets, git ref
advertisement); tests/lifecycle/run_forgejo.sh runs present, a no-change repeat, repair, forced rotation, absent and
teardown, and exits non-zero on the first failed check. Never skips.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_forgejo_roles_lifecycle(tmp_path: Path) -> None:
    path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
    missing = [tool for tool in ("ansible-playbook", "git", "python3") if shutil.which(tool, path=path) is None]
    assert not missing, f"lifecycle tests need {missing} on PATH"
    env = dict(os.environ, TMPDIR=str(tmp_path), PATH=path)
    result = subprocess.run(
        ["bash", str(ROOT / "tests/lifecycle/run_forgejo.sh"), str(ROOT)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=900,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
    assert "CHECKS PASSED" in result.stdout
