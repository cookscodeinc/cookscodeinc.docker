# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exercise LongMemory credential binding with synthetic inputs only."""

import base64
import re
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, StrictUndefined

ROLE = Path(__file__).resolve().parents[1] / "roles/docker_mcp_gateway"


@pytest.mark.parametrize("local", [False, True])
def test_effective_memory_key_and_private_relay(local: bool) -> None:
    """Use local binding or the supplied secret, never a missing key."""
    local_key = "a" * 64
    supplied_key = "b" * 64
    env = Environment(undefined=StrictUndefined, trim_blocks=True)
    env.filters.update(
        bool=bool,
        b64decode=lambda value: base64.b64decode(value).decode(),
        regex_findall=lambda value, pattern: re.findall(pattern, value),
    )
    values = {
        "docker_mcp_gateway_longmemory_bind_local_key": local,
        "docker_mcp_gateway_longmemory_api_key": supplied_key,
        "docker_mcp_gateway_local_memory_secret": {
            "content": base64.b64encode(
                f"LONGMEMORY_API_KEY={local_key}".encode()
            ).decode()
        },
        "docker_mcp_gateway_enable_freellmapi_relay": False,
        "docker_mcp_gateway_enable_longmemory_relay": True,
        "docker_mcp_gateway_catalog_secrets": {},
    }
    expression = yaml.safe_load((ROLE / "vars/main.yml").read_text())[
        "docker_mcp_gateway_effective_longmemory_api_key"
    ]
    actual = env.from_string(expression).render(values).strip()
    expected = local_key if local else supplied_key
    assert actual == expected
    values["docker_mcp_gateway_effective_longmemory_api_key"] = actual
    result = env.from_string(
        (ROLE / "templates/server-secrets.env.j2").read_text()
    ).render(values)
    assert result.strip() == f"longmemory-relay.api_key={expected}"


def test_binding_denies_insecure_files_and_suppresses_secret_output() -> None:
    """Ensure the role validates source permissions before reading a key."""
    tasks = yaml.safe_load((ROLE / "tasks/configure/bind_longmemory.yml").read_text())
    names = [task["name"] for task in tasks]
    assert names.index("Require a root-owned protected LongMemory credential") < (
        names.index("Read only the existing LongMemory credential")
    )
    slurp = next(task for task in tasks if "ansible.builtin.slurp" in task)
    assert slurp["no_log"] is True
    assert slurp["become"] is True
    assert tasks[-1]["no_log"] is True
    assertions = tasks[-1]["ansible.builtin.assert"]["that"]
    assert any("length) == 1" in assertion for assertion in assertions)
