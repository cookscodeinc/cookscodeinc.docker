# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Verify reusable native catalog rendering without changing the running gateway."""

import json
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from jinja2 import Environment, StrictUndefined

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/docker_mcp_gateway"
BASE = "/opt/docker-mcp-gateway"


def context(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Provide fixture-only settings and the normal role path contract."""
    values = cast(
        dict[str, Any], yaml.safe_load((ROLE / "defaults/main.yml").read_text())
    )
    values.update(
        inventory_hostname="fixture",
        docker_mcp_gateway_directory={
            "base": BASE,
            "catalog_assets": BASE + "/catalog-assets",
        },
        docker_mcp_gateway_file={
            "secrets": BASE + "/.env",
            "relay_script": BASE + "/freellmapi_relay.py",
            "relay_catalog": BASE + "/freellmapi-relay.yaml",
            "longmemory_relay_catalog": BASE + "/longmemory-relay.yaml",
            "relay_secrets": BASE + "/relay.env",
        },
    )
    values.update(overrides or {})
    return values


def render(source: str, values: dict[str, Any]) -> str:
    """Render using strict Jinja with the existing JSON and bool filters."""
    env = Environment(undefined=StrictUndefined, trim_blocks=True)
    env.filters.update(to_json=json.dumps, bool=bool)
    return env.from_string(source).render(values)


@pytest.mark.parametrize("relay", [False, True])
def test_existing_gateway_compose_unchanged(relay: bool) -> None:
    """Existing deployment and relay behavior remains unchanged."""
    values = context(
        {
            "docker_mcp_gateway_enable_freellmapi_relay": relay,
            "docker_mcp_gateway_enable_longmemory_relay": relay,
            "docker_mcp_gateway_shared_network": "ai-stack" if relay else "",
        }
    )
    candidate = (ROLE / "templates/compose.yml.j2").read_text()
    service = yaml.safe_load(render(candidate, values))["services"][
        "docker-mcp-gateway"
    ]
    assert service["ports"] == ["127.0.0.1:8811:8811"]
    assert service["command"][0] == (
        "--servers=duckduckgo,freellmapi-relay,longmemory-relay"
        if relay
        else "--servers=duckduckgo"
    )
    assert not any("managed-" in value for value in service["volumes"])
    if relay:
        assert (
            service["environment"]["MCP_GATEWAY_DOCKER_BIND_ALLOWED_PATHS"]
            == BASE + "/freellmapi_relay.py"
        )
        assert "--additional-catalog=freellmapi-relay.yaml" in service["command"]
        assert "--additional-catalog=longmemory-relay.yaml" in service["command"]
    else:
        assert "MCP_GATEWAY_DOCKER_BIND_ALLOWED_PATHS" not in service["environment"]
        assert not any(
            value.startswith("--additional-catalog=") for value in service["command"]
        )
        assert not any(value.startswith("--secrets=") for value in service["command"])


def test_multiple_native_catalogs_use_existing_gateway_and_exact_asset_mounts() -> None:
    """Two unrelated MCP providers use the same existing native catalog mechanism."""
    values = context(
        {
            "docker_mcp_gateway_servers": ["duckduckgo", "provider-a", "provider-b"],
            "docker_mcp_gateway_enable_freellmapi_relay": True,
            "docker_mcp_gateway_enable_longmemory_relay": True,
            "docker_mcp_gateway_shared_network": "ai-stack",
            "docker_mcp_gateway_freellmapi_api_key": "freellmapi-" + "1" * 48,
            "docker_mcp_gateway_longmemory_api_key": "2" * 64,
            "docker_mcp_gateway_additional_catalogs": {
                "first": {
                    "name": "first",
                    "registry": {"provider-a": {"type": "server"}},
                },
                "second": {
                    "name": "second",
                    "registry": {"provider-b": {"type": "server"}},
                },
            },
            "docker_mcp_gateway_catalog_assets": {
                "api-a.json": "{}",
                "api-b.json": "{}",
            },
            "docker_mcp_gateway_catalog_secrets": {
                "provider-a.token": "fixture-a",
                "provider-b.token": "fixture-b",
            },
        }
    )
    compose = render((ROLE / "templates/compose.yml.j2").read_text(), values)
    service = yaml.safe_load(compose)["services"]["docker-mcp-gateway"]
    assert service["command"][0] == (
        "--servers=duckduckgo,provider-a,provider-b,freellmapi-relay,longmemory-relay"
    )
    for name in ("first", "second"):
        assert f"--additional-catalog=managed-{name}.yaml" in service["command"]
        assert (
            f"{BASE}/managed-{name}.yaml:/root/.docker/mcp/catalogs/managed-{name}.yaml:ro"
            in service["volumes"]
        )
    assert service["command"].count("--secrets=/run/secrets/freellmapi-relay.env") == 1
    expected = [BASE + "/freellmapi_relay.py"]
    for name in ("api-a.json", "api-b.json"):
        path = f"{BASE}/catalog-assets/{name}"
        expected.append(path)
        assert f"{path}:{path}:ro" in service["volumes"]
    assert service["environment"]["MCP_GATEWAY_DOCKER_BIND_ALLOWED_PATHS"] == ":".join(
        expected
    )
    assert not any(
        "fixture-a" in entry or "fixture-b" in entry for entry in service["volumes"]
    )
    assert "fixture-a" not in compose and "fixture-b" not in compose
    assert service["ports"] == ["127.0.0.1:8811:8811"]
    assert service["networks"] == ["shared"]
    secrets = render((ROLE / "templates/server-secrets.env.j2").read_text(), values)
    assert set(secrets.strip().splitlines()) == {
        "freellmapi-relay.api_key=freellmapi-" + "1" * 48,
        "longmemory-relay.api_key=" + "2" * 64,
        "provider-a.token=fixture-a",
        "provider-b.token=fixture-b",
    }


@pytest.mark.parametrize("managed_only", [False, True])
def test_managed_only_local_base_catalog_is_opt_in(managed_only: bool) -> None:
    """Keep existing catalog behavior unless managed-only mode is enabled."""
    values = context(
        {
            "docker_mcp_gateway_managed_catalogs_only": managed_only,
            "docker_mcp_gateway_servers": ["provider-a"],
            "docker_mcp_gateway_additional_catalogs": {
                "first": {
                    "name": "first",
                    "registry": {"provider-a": {"type": "server"}},
                }
            },
        }
    )
    service = yaml.safe_load(
        render((ROLE / "templates/compose.yml.j2").read_text(), values)
    )["services"]["docker-mcp-gateway"]
    assert ("--catalog=managed-base.yaml" in service["command"]) is managed_only
    assert (
        f"{BASE}/managed-base.yaml:/root/.docker/mcp/catalogs/managed-base.yaml:ro"
        in service["volumes"]
    ) is managed_only
    assert "--additional-catalog=managed-first.yaml" in service["command"]
    assert not any("verify-signatures" in entry for entry in service["command"])
