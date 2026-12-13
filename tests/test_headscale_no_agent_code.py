# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Headscale role is a plain app: all AI management lives in cookscodeinc.ai (decided).

The agents' API key was made here by an entry point agent_access until 2026-12-12. It is made by
cookscodeinc.ai.headscale_agent_access now, and this role holds no agent entry point, setting or file. The one
agent word left is Headplane's own optional agent (headscale_headplane_agent_enabled), a Headplane feature.
"""

import re
from pathlib import Path

import yaml

ROLE = Path(__file__).resolve().parents[1] / "roles" / "headscale"
ALLOWED = re.compile(
    r"headscale_headplane_agent_enabled|Headplane agent|^\s*agent:\s*$|The agent, Kubernetes", re.MULTILINE
)


def test_no_agent_entry_point_or_file() -> None:
    for gone in ("tasks/agent_access.yml", "tasks/agent_access"):
        assert not (ROLE / gone).exists(), gone
    specs = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text(encoding="utf-8"))["argument_specs"]
    assert "agent_access" not in specs
    for path in ROLE.rglob("*"):
        if "molecule" not in path.parts:
            assert "agent" not in path.name.lower(), path


def test_no_agent_setting_or_wording() -> None:
    for path in sorted(ROLE.rglob("*")):
        if not path.is_file() or "molecule" in path.parts:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "agent" in line.lower() and not ALLOWED.search(line):
                raise AssertionError(f"{path.relative_to(ROLE)}:{number}: {line.strip()}")
    for name in ("defaults/main.yml", "vars/main.yml"):
        text = (ROLE / name).read_text(encoding="utf-8")
        assert "headscale_agent_" not in text, name
        assert "cookscodeinc.ai" not in text, name
