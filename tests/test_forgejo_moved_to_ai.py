# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The AI hooks live in cookscodeinc.ai, with no copy left in this role.

The agent's setup and tools (cookscodeinc.ai.forgejo_agent_access) and the strict merge: coordinator, independent
verifier and automation identity (cookscodeinc.ai.forgejo_strict_merge). This role keeps one Forgejo client
(files/agent_access.py, installed for others with tasks_from: client) and the CLA check.
"""

from pathlib import Path

import yaml

ROLE = Path(__file__).resolve().parents[1] / "roles" / "forgejo"
GONE = (
    "tasks/agent_access.yml",
    "tasks/agent_tools.yml",
    "files/git-remote-forgejo",
    "files/forgejo-pr",
    "tasks/integration_broker.yml",
    "tasks/integration_identity.yml",
    "files/integration_broker.py",
    "files/integration_verifier.py",
    "files/integration_native.py",
    "files/forgejo-merge",
    "files/forgejo-verify",
    "templates/cookscodeinc-forgejo-merge.socket.j2",
    "templates/cookscodeinc-forgejo-verify.socket.j2",
)


def test_ai_hooks_are_not_in_this_role() -> None:
    for gone in GONE:
        assert not (ROLE / gone).exists(), gone
    specs = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text(encoding="utf-8"))["argument_specs"]
    for entry in ("agent_access", "agent_tools", "integration_broker", "integration_identity"):
        assert entry not in specs, entry
    for option in specs["main"]["options"]:
        assert not option.startswith(("forgejo_integration_broker_", "forgejo_identity_")), option
    assert "client" in specs


def test_the_client_keeps_no_identity_code() -> None:
    text = (ROLE / "files/agent_access.py").read_text(encoding="utf-8")
    for name in ("reconcile_identity", "identity_snapshot", "exact_email_search"):
        assert f"def {name}" not in text, name
