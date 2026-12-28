# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Nothing reaches GitHub unless the configured check says so."""

import subprocess
import sys
from pathlib import Path

import pytest

from test_forgejo_github_sync import (
    DEFAULT_SPEC,
    MOD,
    commit,
    fixture_world,  # noqa: F401 (the "world" fixture)
    git,
    head,
    run,
)

FROM_REF = Path(__file__).resolve().parents[1] / "roles/forgejo/files/check_from_ref.py"
# Refuses a commit that holds a file called "bad".
CHECK = [
    sys.executable,
    "-c",
    "import subprocess, sys; a = sys.argv; "
    "names = subprocess.check_output(['git', '--git-dir', a[a.index('--git-dir') + 1], 'ls-tree', '--name-only', "
    "a[a.index('--commit') + 1]], text=True).split(); sys.exit('bad' in names)",
]
BOTH = DEFAULT_SPEC | {"publish": ["develop", "main"]}


def test_a_commit_the_check_passes_is_pushed(world) -> None:
    sha = commit(world, "forgejo", "main", "good")
    run(world, spec=DEFAULT_SPEC | {"check_command": CHECK})
    assert head(world["github"], "main") == sha


def test_one_refused_branch_stops_every_branch(world) -> None:
    before = head(world["github"], "develop")
    commit(world, "forgejo", "develop", "good")
    commit(world, "forgejo", "main", "bad")
    with pytest.raises(MOD["SyncError"], match="nothing is pushed"):
        run(world, spec=BOTH | {"check_command": CHECK})
    assert head(world["github"], "develop") == before
    assert head(world["github"], "main") == before


@pytest.mark.parametrize(
    "command", [None, ["/nonexistent/check"], [sys.executable, "-c", "exit(3)"]]
)
def test_a_missing_or_failing_check_publishes_nothing(world, command) -> None:
    before = head(world["github"], "main")
    commit(world, "forgejo", "main", "good")
    spec = {k: v for k, v in DEFAULT_SPEC.items() if k != "check_command"}
    if command is not None:
        spec["check_command"] = command
    with pytest.raises(MOD["SyncError"]):
        run(world, spec=spec)
    assert head(world["github"], "main") == before


def test_the_check_is_the_remotes_branch_not_the_checkouts(world) -> None:
    checkout = world["tmp"] / "checkout"
    git(world["tmp"], "clone", "-q", str(world["forgejo"]), str(checkout))
    commit(world, "forgejo", "develop", "verdict")
    (checkout / "verdict").write_text("of the checkout", encoding="utf-8")
    command = [sys.executable, str(FROM_REF), "--checkout", str(checkout)]
    program = ["--", sys.executable, "-c", "print(open('verdict').read())"]
    ran = subprocess.run(
        [*command, "--ref", "origin/develop", *program],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (ran.returncode, ran.stdout.strip()) == (0, "verdict")
    missing = subprocess.run(
        [*command, "--ref", "origin/absent", *program], capture_output=True, check=False
    )
    assert missing.returncode == 3
