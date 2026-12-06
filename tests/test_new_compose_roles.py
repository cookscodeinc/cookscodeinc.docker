# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Validate the newly completed Compose role configuration contracts."""

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from jinja2 import Environment, StrictUndefined

ROOT = Path(__file__).resolve().parents[1] / "roles"
ROLES = (
    "forgejo",
    "gitlab",
    "guacamole",
    "hapi_fhir",
    "libre_chat",
    "mirth_connect",
    "openhab",
)


def render(role: str, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Render with fixture-only credentials and strict missing-variable checks."""
    defaults = yaml.safe_load((ROOT / role / "defaults/main.yml").read_text())
    for name in defaults:
        if name.endswith("_db_password"):
            defaults[name] = 'fixture-$password-"quoted"'
    if role == "libre_chat":
        defaults.update(
            libre_chat_creds_key="a" * 64,
            libre_chat_creds_iv="b" * 32,
            libre_chat_jwt_secret="c" * 32,
            libre_chat_jwt_refresh_secret="d" * 32,
        )
    defaults.update(overrides or {})
    env = Environment(undefined=StrictUndefined, autoescape=False, trim_blocks=True)
    env.filters["to_json"] = json.dumps
    env.filters["bool"] = bool
    # Resolve legacy fallback defaults used by the Mirth role.
    if role == "mirth_connect":
        for key in (
            "mirth_connect_db_name",
            "mirth_connect_db_user",
            "mirth_connect_mllp_port",
        ):
            value = defaults[key]
            if isinstance(value, str) and "{{" in value:
                defaults[key] = env.from_string(value).render(defaults)
    template = env.from_string((ROOT / role / "templates/compose.yml.j2").read_text())
    data = yaml.safe_load(template.render(defaults))
    assert isinstance(data, dict)
    return data


@pytest.mark.parametrize("role", ROLES)
def test_compose_contract(role: str) -> None:
    """All service references, named volumes and default bindings must resolve."""
    data = render(role)
    assert data["name"] == f"cookscodeinc-{role.replace('_', '-')}"
    services = data["services"]
    assert services
    for service in services.values():
        assert service["image"]
        assert set(service.get("depends_on", [])) <= set(services)
        for port in service.get("ports", []):
            assert port.startswith("127.0.0.1:")
        for volume in service.get("volumes", []):
            source = volume.split(":", 1)[0]
            if not source.startswith("."):
                assert source in data["volumes"]
    for service_name in ("database", "postgres", "mongodb", "guacd"):
        if service_name in services:
            assert "ports" not in services[service_name]


@pytest.mark.parametrize(
    ("role", "app", "db", "password_key"),
    (
        ("hapi_fhir", "app", "database", "SPRING_DATASOURCE_PASSWORD"),
        ("mirth_connect", "app", "database", "DATABASE_PASSWORD"),
        ("guacamole", "guacamole", "postgres", "POSTGRESQL_PASSWORD"),
    ),
)
def test_database_credentials_match(
    role: str, app: str, db: str, password_key: str
) -> None:
    """Preserve special characters and share the same credential across services."""
    services = render(role)["services"]
    password = services[db]["environment"]["POSTGRES_PASSWORD"]
    assert password == 'fixture-$$password-"quoted"'
    assert services[app]["environment"][password_key] == password


def test_openhab_host_mode() -> None:
    """Host mode must not also publish ports."""
    service = render("openhab", {"openhab_host_network": True})["services"]["openhab"]
    assert service["network_mode"] == "host"
    assert "ports" not in service


def test_guacamole_ldap_mode() -> None:
    """Use TLS-enabled LDAP only when explicitly configured."""
    ldap = {
        "hostname": "directory.example.invalid",
        "user_base_dn": "dc=example,dc=invalid",
        "port": 636,
        "encryption_method": "ssl",
    }
    service = render(
        "guacamole", {"guacamole_auth_type": "ldap", "guacamole_ldap": ldap}
    )["services"]["guacamole"]
    assert service["environment"]["LDAP_HOSTNAME"] == ldap["hostname"]
    assert service["environment"]["LDAP_ENCRYPTION_METHOD"] == "ssl"


def test_libre_chat_registration_default() -> None:
    """Do not allow public registration or publish the MongoDB service by default."""
    data = render("libre_chat")["services"]
    assert data["api"]["environment"]["ALLOW_REGISTRATION"] == "false"
    assert "ports" not in data["mongodb"]


def test_mirth_legacy_inventory_fallbacks() -> None:
    """Legacy database and port variables still resolve unless overridden."""
    services = render(
        "mirth_connect",
        {
            "mirth_db_name": "legacy_db",
            "mirth_db_user": "legacy_user",
            "edan_mllp_port": 2580,
        },
    )["services"]
    assert services["database"]["environment"]["POSTGRES_DB"] == "legacy_db"
    assert services["database"]["environment"]["POSTGRES_USER"] == "legacy_user"
    assert "127.0.0.1:2580:2580" in services["app"]["ports"]


def test_forgejo_private_local_only() -> None:
    """Enforce loopback, persistent data and no host runtime access."""
    data = render("forgejo")
    service = data["services"]["web"]
    assert service["image"] == "codeberg.org/forgejo/forgejo:15.0.12-rootless"
    assert service["user"] == "1000:1000"
    assert service["ports"] == ["127.0.0.1:3300:3000", "127.0.0.1:2322:2222"]
    assert service["volumes"] == ["data:/var/lib/gitea"]
    assert service["cap_drop"] == ["ALL"]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert not service.get("privileged", False)
    assert "network_mode" not in service
    env = service["environment"]
    assert env["FORGEJO__service__DISABLE_REGISTRATION"] == "true"
    assert env["FORGEJO__service__REQUIRE_SIGNIN_VIEW"] == "true"
    assert env["FORGEJO__repository__FORCE_PRIVATE"] == "true"
    # Native Actions is the owner-approved local CI (live since 2026-12-05);
    # forgejo_actions_enabled: false still turns it off (tests/test_forgejo_compose.py).
    assert env["FORGEJO__actions__ENABLED"] == "true"
    assert env["FORGEJO__security__INSTALL_LOCK"] == "true"
    assert env["FORGEJO__service__ENABLE_REVERSE_PROXY_AUTHENTICATION"] == "false"
    assert env["FORGEJO__service__ENABLE_REVERSE_PROXY_AUTHENTICATION_API"] == "false"


def test_forgejo_destructive_teardown_denied_by_default() -> None:
    defaults = yaml.safe_load((ROOT / "forgejo/defaults/main.yml").read_text())
    assert defaults["forgejo_teardown_confirm"] is False
    tasks = yaml.safe_load((ROOT / "forgejo/tasks/main.yml").read_text())
    assert (
        "forgejo_state != 'teardown' or forgejo_teardown_confirm | bool"
        in tasks[0]["ansible.builtin.assert"]["that"]
    )
