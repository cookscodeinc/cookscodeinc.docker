# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Vikunja role: local-only boards, a secret kept out of the Compose file, safe teardown."""

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from jinja2 import Environment, StrictUndefined

ROLE = Path(__file__).resolve().parents[1] / "roles" / "vikunja"


def ansible_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on", "y"}


def context(**overrides: Any) -> dict[str, Any]:
    env = Environment(undefined=StrictUndefined)
    values: dict[str, Any] = yaml.safe_load(
        (ROLE / "defaults/main.yml").read_text("utf-8")
    )
    values.update(overrides)
    for _ in range(3):  # resolve the derived path defaults
        values = {
            k: (
                env.from_string(v).render(values)
                if isinstance(v, str) and "{{" in v
                else v
            )
            for k, v in values.items()
        }
    role_vars = yaml.safe_load((ROLE / "vars/main.yml").read_text("utf-8"))
    rendered = env.from_string(json.dumps(role_vars)).render(values)
    values.update(json.loads(rendered))
    values["inventory_hostname"] = "second-chance.example.invalid"
    return values


def render(**overrides: Any) -> dict[str, Any]:
    env = Environment(undefined=StrictUndefined, autoescape=False)
    env.filters["to_json"] = json.dumps
    env.filters["bool"] = ansible_bool
    text = env.from_string(
        (ROLE / "templates/compose.yml.j2").read_text("utf-8")
    ).render(context(**overrides))
    data = yaml.safe_load(text)
    assert isinstance(data, dict)
    return data


def service(**overrides: Any) -> dict[str, Any]:
    return render(**overrides)["services"]["vikunja"]


def test_default_is_local_only_like_forgejo() -> None:
    data = render()
    assert data["name"] == "cookscodeinc-vikunja"
    svc = data["services"]["vikunja"]
    assert svc["ports"] == ["127.0.0.1:3456:3456"]
    assert "network_mode" not in svc
    assert svc["environment"]["VIKUNJA_SERVICE_PUBLICURL"] == "http://127.0.0.1:3456/"


def test_image_is_pinned_to_a_release() -> None:
    image = service()["image"]
    assert image.startswith("vikunja/vikunja:")
    assert not image.endswith((":latest", ":unstable"))


def test_container_is_unprivileged() -> None:
    svc = service()
    assert svc["user"] == "1000:1000"
    assert svc["cap_drop"] == ["ALL"]
    assert svc["security_opt"] == ["no-new-privileges:true"]
    assert not svc.get("privileged", False)


def test_data_lives_in_the_deployment_directory() -> None:
    svc = service()
    assert svc["volumes"] == [
        "/opt/vikunja/files:/app/vikunja/files",
        "/opt/vikunja/db:/db",
    ]
    env = svc["environment"]
    assert env["VIKUNJA_DATABASE_TYPE"] == "sqlite"
    assert env["VIKUNJA_DATABASE_PATH"] == "/db/vikunja.db"


def test_secret_comes_from_the_host_file_never_the_compose_file() -> None:
    svc = service()
    assert svc["env_file"] == ["/opt/vikunja/secret.env"]
    assert "VIKUNJA_SERVICE_SECRET" not in svc["environment"]
    assert "SECRET" not in (ROLE / "templates/compose.yml.j2").read_text(
        "utf-8"
    ).replace("secret_env", "")


def test_secret_is_made_once_and_never_logged() -> None:
    tasks = yaml.safe_load((ROLE / "tasks/configure/01_seed.yml").read_text("utf-8"))
    task = next(
        t for t in tasks if t["name"] == "Create the Vikunja service secret once"
    )
    copy = task["ansible.builtin.copy"]
    assert copy["force"] is False
    assert copy["mode"] == "0600"
    assert task["no_log"] is True


@pytest.mark.parametrize(
    ("value", "expected"), [(False, "false"), ("yes", "true"), (True, "true")]
)
def test_registration_is_off_unless_asked(value: Any, expected: str) -> None:
    assert service()["environment"]["VIKUNJA_SERVICE_ENABLEREGISTRATION"] == "false"
    env = service(vikunja_enable_registration=value)["environment"]
    assert env["VIKUNJA_SERVICE_ENABLEREGISTRATION"] == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://second-chance:3456", "http://second-chance:3456/"),
        ("https://tasks.example.invalid/", "https://tasks.example.invalid/"),
    ],
)
def test_public_url_always_ends_with_a_slash(url: str, expected: str) -> None:
    assert (
        service(vikunja_public_url=url)["environment"]["VIKUNJA_SERVICE_PUBLICURL"]
        == expected
    )


def test_ipv6_bind_address_is_bracketed() -> None:
    assert service(vikunja_bind_ip="::1")["ports"] == ["[::1]:3456:3456"]


def test_data_removal_requires_a_dedicated_directory() -> None:
    tasks = yaml.safe_load((ROLE / "tasks/state/teardown.yml").read_text("utf-8"))
    check = tasks[0]
    assert check["when"] == "vikunja_teardown_remove_data | bool"
    assert (
        'vikunja_directory.base.split("/") | last == "vikunja"'
        in check["ansible.builtin.assert"]["that"]
    )
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text("utf-8"))
    assert defaults["vikunja_teardown_remove_data"] is False
    assert defaults["vikunja_state"] == "present"
