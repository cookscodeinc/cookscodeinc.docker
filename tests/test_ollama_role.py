"""Regression checks for the Ollama role's MCP Gateway integration."""

import json
from pathlib import Path
from typing import Any, cast

import yaml
from jinja2 import Environment, StrictUndefined

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
OLLAMA_ROLE = REPOSITORY_ROOT / "roles" / "ollama"
PINNED_GATEWAY_IMAGE = (
    "docker/mcp-gateway@"
    "sha256:f5a679a05fc39022a046167bef92aeeb01bcd59485ad27843ae5227db7950688"
)


def test_mcp_gateway_image_is_immutable_and_consistent() -> None:
    """Keep the role default and public argument specification synchronized."""
    defaults = (OLLAMA_ROLE / "defaults" / "main.yml").read_text(encoding="utf-8")
    argument_specs = (OLLAMA_ROLE / "meta" / "argument_specs.yml").read_text(
        encoding="utf-8"
    )
    gateway_spec = argument_specs.split("ollama_mcp_gateway_image:", maxsplit=1)[1]
    gateway_spec = gateway_spec.split("\n\n", maxsplit=1)[0]

    assert f'ollama_mcp_gateway_image: "{PINNED_GATEWAY_IMAGE}"' in defaults
    assert f'default: "{PINNED_GATEWAY_IMAGE}"' in gateway_spec


def test_mcp_gateway_compose_waits_for_readiness() -> None:
    """Require an application health probe before MCP Inspector starts."""
    template = (OLLAMA_ROLE / "templates" / "compose.yml.j2").read_text(
        encoding="utf-8"
    )

    expected_health_url = (
        "http://127.0.0.1:{{ ollama_mcp_gateway_internal_port }}/health"
    )
    assert expected_health_url in template
    assert "condition: service_healthy" in template


def render_backend(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Render the backend service using only fixture inventory."""
    defaults = yaml.safe_load((OLLAMA_ROLE / "defaults/main.yml").read_text())
    defaults.update(overrides or {})
    env = Environment(undefined=StrictUndefined, trim_blocks=True)
    env.filters["to_json"] = json.dumps
    env.filters["bool"] = bool
    defaults["ansible_fqdn"] = "fixture.example.invalid"
    defaults["ollama_directory"] = {"ollama": "/opt/ollama/ollama"}
    defaults["ollama_backend_bind_ip"] = defaults["ollama_host_bind_ip"]
    template = env.from_string((OLLAMA_ROLE / "templates/compose.yml.j2").read_text())
    return cast(
        dict[str, Any], yaml.safe_load(template.render(defaults))["services"]["ollama"]
    )


def test_default_inference_controls_preserve_image_behavior() -> None:
    """Do not override existing image defaults on an unchanged inventory."""
    environment = render_backend()["environment"]
    assert (
        not {
            "OLLAMA_CONTEXT_LENGTH",
            "OLLAMA_NUM_PARALLEL",
            "OLLAMA_MAX_LOADED_MODELS",
            "OLLAMA_FLASH_ATTENTION",
            "OLLAMA_KV_CACHE_TYPE",
        }
        & environment.keys()
    )


def test_inference_controls_render_as_environment_strings() -> None:
    """Use explicit values, including a disabled Flash Attention setting."""
    environment = render_backend(
        {
            "ollama_backend_context_length": 8192,
            "ollama_backend_num_parallel": 1,
            "ollama_backend_max_loaded_models": 1,
            "ollama_backend_flash_attention": "0",
            "ollama_backend_kv_cache_type": "f16",
        }
    )["environment"]
    assert environment["OLLAMA_CONTEXT_LENGTH"] == "8192"
    assert environment["OLLAMA_NUM_PARALLEL"] == "1"
    assert environment["OLLAMA_MAX_LOADED_MODELS"] == "1"
    assert environment["OLLAMA_FLASH_ATTENTION"] == "0"
    assert environment["OLLAMA_KV_CACHE_TYPE"] == "f16"
