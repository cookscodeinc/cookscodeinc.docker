# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Validate the Paperclip management-only deployment candidate."""

import json
from pathlib import Path
from typing import Any

import yaml
from jinja2 import Environment, StrictUndefined

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/paperclip"


def render(**overrides: Any) -> dict[str, Any]:
    variables = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
    variables.update(overrides)
    variables["paperclip_directory"] = {"data": "/opt/paperclip/data"}
    variables["paperclip_file"] = {"secrets": "/opt/paperclip/.env"}
    env = Environment(undefined=StrictUndefined, autoescape=False, trim_blocks=True)
    env.filters["to_json"] = json.dumps
    env.filters["bool"] = bool
    template = env.from_string((ROLE / "templates/compose.yml.j2").read_text())
    result = yaml.safe_load(template.render(variables))
    assert isinstance(result, dict)
    return result


def test_private_management_defaults() -> None:
    config = render()
    assert config["networks"] == {"paperclip": {"driver": "bridge", "internal": True}}
    service = config["services"]["paperclip"]
    assert service["ports"] == ["127.0.0.1:3100:3100"]
    assert service["user"] == "1000:1000"
    assert service["cap_drop"] == ["ALL"]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert service["volumes"] == ["/opt/paperclip/data:/paperclip"]
    assert service["env_file"] == ["/opt/paperclip/.env"]
    assert "privileged" not in service
    assert "extra_hosts" not in service
    assert service["environment"]["PAPERCLIP_DEPLOYMENT_MODE"] == "authenticated"
    assert service["environment"]["PAPERCLIP_DEPLOYMENT_EXPOSURE"] == "private"
    assert "@sha256:" in service["image"]
    assert not any(key.endswith("API_KEY") for key in service["environment"])


def test_explicit_existing_proxy_network() -> None:
    config = render(
        paperclip_shared_network="trusted-proxy",
        paperclip_public_url="https://paperclip.example.invalid",
        paperclip_allowed_hostnames=["paperclip.example.invalid"],
        paperclip_bind_ip="::1",
    )
    service = config["services"]["paperclip"]
    assert service["ports"] == ["[::1]:3100:3100"]
    assert service["networks"] == ["paperclip", "shared"]
    assert config["networks"]["shared"] == {"external": True, "name": "trusted-proxy"}
    assert (
        service["environment"]["PAPERCLIP_PUBLIC_URL"]
        == "https://paperclip.example.invalid"
    )


def test_secret_initialization_and_lifecycle_preserve_state() -> None:
    tasks = yaml.safe_load((ROLE / "tasks/configure/01_seed.yml").read_text())
    init = next(
        task
        for task in tasks
        if task["name"] == "Initialize independent stable Paperclip secrets"
    )
    assert init["no_log"] is True
    assert init["ansible.builtin.copy"]["force"] is False
    assert init["ansible.builtin.copy"]["mode"] == "0600"
    assert "BETTER_AUTH_SECRET" in init["ansible.builtin.copy"]["content"]
    assert (
        "PAPERCLIP_TOOL_ACTION_SIGNING_SECRET"
        in init["ansible.builtin.copy"]["content"]
    )
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
    assert defaults["paperclip_teardown_remove_data"] is False
    assert defaults["paperclip_teardown_remove_images"] is False


def test_architecture_asset_mirror() -> None:
    assert (ROLE / "docs/architecture.svg").read_bytes() == (
        ROOT / "docs/jekyll/assets/images/paperclip-architecture.svg"
    ).read_bytes()
