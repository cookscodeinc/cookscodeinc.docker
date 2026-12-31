# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Cloud models are switched off by a setting of the role, off by default."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_role_option_is_opt_in() -> None:
    defaults = (ROOT / "roles/ollama/defaults/main.yml").read_text()
    template = (ROOT / "roles/ollama/templates/compose.yml.j2").read_text()
    spec = (ROOT / "roles/ollama/meta/argument_specs.yml").read_text()
    assert "ollama_backend_disable_cloud: false" in defaults
    assert (
        '{% if ollama_backend_disable_cloud | bool %}\n      OLLAMA_NO_CLOUD: "1"\n{% endif %}'
        in template
    )
    assert (
        'ollama_backend_disable_cloud:\n        type: "bool"\n        default: false'
        in spec
    )
