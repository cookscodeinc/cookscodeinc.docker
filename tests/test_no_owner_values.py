# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The collection names no one's own site: it is for anyone to reuse (decided).

Host names, domains, user names, home network addresses and personal project names belong in the site's own
configuration repository (for the reference site, jcook3701/ansible-config), never here: not in a role, play,
test, doc, diagram or changelog fragment. Examples use neutral placeholders such as ``host.example.invalid``,
``192.0.2.0/24``, ``example-app`` and ``owner``.
"""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
OWNER_VALUES = re.compile(
    r"server1|server2|example\.com|\bjcook\b|192.0.2.25\b|cook-?family-?comedy|exampleapp"
    r"|jcook3701_proxy",
    re.IGNORECASE,
)
# Generated history, and this guard's own list.
NEVER_SCANNED = {"changelogs/changelog.yaml", "tests/test_no_owner_values.py", "tests/test_ci_roles.py"}
# Still carrying an owner value in working code; each needs its site value in ansible-config first (next stage).
PENDING = {
    ".forgejo/workflows/cla.yml",  # Forgejo user to GitHub account map, shared by every repository's CLA check
    "playbooks/app_preview.yml",  # the controller host check
    "roles/application_preview/files/app_preview/launch.py",  # the controller host check
}


def tracked() -> list[str]:
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [name for name in out.splitlines() if name not in NEVER_SCANNED]


def text(name: str) -> str:
    try:
        return (ROOT / name).read_text(encoding="utf-8")
    except (UnicodeDecodeError, FileNotFoundError, IsADirectoryError):
        return ""


def test_no_owner_values_outside_the_pending_list() -> None:
    found = {
        name: sorted({m.group(0) for m in OWNER_VALUES.finditer(text(name))})
        for name in tracked()
        if name not in PENDING and OWNER_VALUES.search(text(name))
    }
    assert not found, f"owner-specific values belong in the site's configuration, not here: {found}"


@pytest.mark.parametrize("name", sorted(PENDING))
def test_the_pending_list_only_holds_files_that_still_need_it(name: str) -> None:
    assert OWNER_VALUES.search(text(name)), f"{name} is clean now: take it off PENDING"
