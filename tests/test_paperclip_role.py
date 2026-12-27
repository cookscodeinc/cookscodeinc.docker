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
    variables["paperclip_file"] = {
        "secrets": "/opt/paperclip/.env",
        "ingress": "/opt/paperclip/nginx.conf",
    }
    env = Environment(undefined=StrictUndefined, autoescape=False, trim_blocks=True)
    env.filters["to_json"] = json.dumps
    env.filters["bool"] = bool
    template = env.from_string((ROLE / "templates/compose.yml.j2").read_text())
    result = yaml.safe_load(template.render(variables))
    assert isinstance(result, dict)
    return result


def test_private_management_defaults() -> None:
    config = render()
    assert config["networks"] == {
        "paperclip": {"driver": "bridge", "internal": True},
        "ingress": {"driver": "bridge"},
    }
    service = config["services"]["paperclip"]
    assert "ports" not in service
    assert service["networks"] == ["paperclip"]
    ingress = config["services"]["ingress"]
    assert ingress["ports"] == ["127.0.0.1:3100:8080"]
    assert ingress["networks"] == ["paperclip", "ingress"]
    assert ingress["user"] == "101:101"
    assert ingress["read_only"] is True
    assert ingress["cap_drop"] == ["ALL"]
    assert ingress["security_opt"] == ["no-new-privileges:true"]
    assert ingress["volumes"] == ["/opt/paperclip/nginx.conf:/etc/nginx/nginx.conf:ro"]
    assert "env_file" not in ingress
    assert "environment" not in ingress
    assert "privileged" not in ingress
    assert "extra_hosts" not in ingress
    assert ingress["depends_on"] == {"paperclip": {"condition": "service_healthy"}}
    assert "@sha256:" in ingress["image"]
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
    assert "ports" not in service
    assert config["services"]["ingress"]["ports"] == ["[::1]:3100:8080"]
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


def test_fixed_ingress_proxy_contract() -> None:
    env = Environment(undefined=StrictUndefined, autoescape=False)
    config = env.from_string((ROLE / "templates/nginx.conf.j2").read_text()).render()
    assert "listen 8080;" in config
    assert "set $paperclip_upstream http://paperclip:3100;" in config
    assert "proxy_pass $paperclip_upstream;" in config
    assert "resolver 127.0.0.11 valid=10s ipv6=off;" in config
    assert "proxy_set_header Host $http_host;" in config
    assert "proxy_set_header Upgrade $http_upgrade;" in config
    assert 'proxy_set_header Forwarded "";' in config
    assert "proxy_buffering off;" in config
    assert "pid /tmp/nginx.pid;" in config
    assert "error_log stderr warn;" in config
    tasks = yaml.safe_load((ROLE / "tasks/state/install.yml").read_text())
    verify = next(task for task in tasks if "ansible.builtin.uri" in task)
    assert "/api/health" in verify["ansible.builtin.uri"]["url"]
    assert verify["ansible.builtin.uri"]["use_proxy"] is False
    assert verify["ansible.builtin.uri"]["status_code"] == 200
    assert verify["when"] == "not ansible_check_mode"


def test_engine_floor_precedes_configuration_and_publication() -> None:
    tasks = yaml.safe_load((ROLE / "tasks/state/install.yml").read_text())
    read, guard, configure = tasks[:3]
    assert read["ansible.builtin.command"]["argv"][:3] == [
        "docker",
        "version",
        "--format",
    ]
    assert read["changed_when"] is False
    assert read["check_mode"] is False
    assert read["register"] == "paperclip_engine_version"
    assert any(
        "int >= 28" in condition
        for condition in guard["ansible.builtin.assert"]["that"]
    )
    assert "when" not in guard
    assert configure["ansible.builtin.include_tasks"] == "configure/main.yml"


def test_destructive_state_removal_is_rejected_before_lifecycle() -> None:
    tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
    names = [task["name"] for task in tasks]
    guard = names.index("Reject automated removal of Paperclip persistent state")
    assert tasks[guard]["ansible.builtin.assert"]["that"] == [
        "not paperclip_teardown_remove_data | bool"
    ]
    assert "when" not in tasks[guard]
    assert all(
        guard < index
        for index, task in enumerate(tasks)
        if "ansible.builtin.include_tasks" in task
    )
    teardown = yaml.safe_load((ROLE / "tasks/state/teardown.yml").read_text())
    deletions = [
        task
        for task in teardown
        if task.get("ansible.builtin.file", {}).get("state") == "absent"
    ]
    assert len(deletions) == 1
    assert deletions[0]["loop"] == [
        "{{ paperclip_file.compose }}",
        "{{ paperclip_file.ingress }}",
        "{{ paperclip_file.model }}",
    ]
    assert deletions[0]["ansible.builtin.file"]["path"] == "{{ paperclip_config_file }}"


def test_controller_acceptance_is_independent_and_opt_in() -> None:
    play = yaml.safe_load(
        (ROOT / "playbooks/paperclip_controller_acceptance.yml").read_text()
    )[0]
    assert play["hosts"] == "localhost"
    assert play["connection"] == "local"
    assert play["become"] is False
    task = play["tasks"][0]
    assert task["ansible.builtin.include_role"] == {
        "name": "cookscodeinc.docker.paperclip",
        "tasks_from": "controller_acceptance",
    }
    assert task["when"] == [
        "paperclip_controller_acceptance_approved | default(false) | bool",
        "not ansible_check_mode",
    ]
    tasks = yaml.safe_load((ROLE / "tasks/controller_acceptance.yml").read_text())
    assert tasks[1]["ansible.builtin.command"]["argv"] == [
        "{{ ansible_playbook_python }}",
        "-m",
        "paperclip_controller.acceptance",
    ]
    assert tasks[1]["become"] is False
    assert "controller_acceptance" not in (ROLE / "tasks/main.yml").read_text()


def test_a_named_proxy_is_passed_on_as_https() -> None:
    env = Environment(undefined=StrictUndefined, autoescape=False, trim_blocks=True)
    template = env.from_string((ROLE / "templates/nginx.conf.j2").read_text())
    assert (
        "X-Forwarded-Proto $scheme;" in template.render()
        and "$paperclip_proto" not in template.render()
    )
    named = template.render(paperclip_server_names=["paperclip.example.com"])
    assert (
        "paperclip.example.com https;" in named
        and "X-Forwarded-Proto $paperclip_proto;" in named
    )
    labels = render(paperclip_server_names=["paperclip.example.com"])["services"][
        "ingress"
    ]["labels"]
    assert list(labels.values()) == ["paperclip.example.com"]
    assert "labels" not in render()["services"]["ingress"]
