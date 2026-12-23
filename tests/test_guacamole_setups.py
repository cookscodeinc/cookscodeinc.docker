# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every setup of cookscodeinc.docker.guacamole is an option: database or LDAP logins, Duo, a bundled nginx with a
self-signed or purchased certificate, file transfer, recordings and log rotation."""

from pathlib import Path
from typing import Any

import yaml

from test_new_compose_roles import render

ROLE = Path(__file__).resolve().parents[1] / "roles/guacamole"
LDAP = {
    "hostname": "ldap.example.invalid",
    "user_base_dn": "ou=people,dc=example,dc=invalid",
    "port": 389,
    "encryption_method": "none",
    "config_base_dn": "ou=computers,dc=example,dc=invalid",
    "group_base_dn": "ou=groups,dc=example,dc=invalid",
    "username_attribute": "uid",
    "group_name_attribute": "cn",
    "search_bind_dn": "cn=reader,dc=example,dc=invalid",
}
DUO = {
    "api_hostname": "api-example.duosecurity.com",
    "client_id": "DIEXAMPLE",
    "redirect_uri": "https://guacamole.example.invalid/",
    "auth_timeout": 7,
    "bypass_hosts": ["198.51.100.0/24", "192.0.2.5"],
    "enforce_hosts": [],
}


def services(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    return render("guacamole", overrides)["services"]


def load(relative: str) -> Any:
    return yaml.safe_load((ROLE / relative).read_text(encoding="utf-8"))


def test_default_stack_is_unchanged() -> None:
    """Nothing optional is added unless asked for: three services, no extra mounts or variables."""
    stack = services()
    assert set(stack) == {"guacd", "postgres", "guacamole"}
    assert "volumes" not in stack["guacd"] and "volumes" not in stack["guacamole"]
    env = stack["guacamole"]["environment"]
    assert not any(name.startswith(("LDAP_", "DUO_", "RECORDING_", "REMOTE_IP")) for name in env)


def test_log_rotation_on_every_service() -> None:
    for service in services({"guacamole_log_max_size": "20m", "guacamole_log_max_file": 3}).values():
        assert service["logging"] == {"driver": "json-file", "options": {"max-size": "20m", "max-file": "3"}}


def test_ldap_sets_every_given_key_and_leaves_out_empty_ones() -> None:
    env = services(
        {"guacamole_auth_type": "ldap", "guacamole_ldap": LDAP, "guacamole_ldap_search_bind_password": "pa$s"}
    )["guacamole"]["environment"]
    assert env["LDAP_HOSTNAME"] == LDAP["hostname"]
    assert env["LDAP_PORT"] == "389"
    assert env["LDAP_ENCRYPTION_METHOD"] == "none"
    assert env["LDAP_USER_BASE_DN"] == LDAP["user_base_dn"]
    assert env["LDAP_CONFIG_BASE_DN"] == LDAP["config_base_dn"]
    assert env["LDAP_GROUP_BASE_DN"] == LDAP["group_base_dn"]
    assert env["LDAP_USERNAME_ATTRIBUTE"] == "uid"
    assert env["LDAP_GROUP_NAME_ATTRIBUTE"] == "cn"
    assert env["LDAP_SEARCH_BIND_DN"] == LDAP["search_bind_dn"]
    assert env["LDAP_SEARCH_BIND_PASSWORD"] == "pa$$s"
    old_style = {"hostname": "ldap.example.invalid", "user_base_dn": "dc=example,dc=invalid"}
    env = services({"guacamole_auth_type": "ldap", "guacamole_ldap": old_style})["guacamole"]["environment"]
    assert env["LDAP_PORT"] == "636" and env["LDAP_ENCRYPTION_METHOD"] == "ssl"
    assert not {"LDAP_CONFIG_BASE_DN", "LDAP_SEARCH_BIND_DN", "LDAP_SEARCH_BIND_PASSWORD"} & set(env)


def test_duo_uses_the_universal_prompt_settings() -> None:
    env = services(
        {"guacamole_duo_enabled": True, "guacamole_duo": DUO, "guacamole_duo_client_secret": "s" * 40}
    )["guacamole"]["environment"]
    assert env["DUO_ENABLED"] == "true"
    assert env["DUO_API_HOSTNAME"] == DUO["api_hostname"]
    assert env["DUO_CLIENT_ID"] == DUO["client_id"]
    assert env["DUO_CLIENT_SECRET"] == "s" * 40
    assert env["DUO_REDIRECT_URI"] == DUO["redirect_uri"]
    assert env["DUO_AUTH_TIMEOUT"] == "7"
    assert env["DUO_BYPASS_HOSTS"] == "198.51.100.0/24,192.0.2.5"
    assert "DUO_ENFORCE_HOSTS" not in env


def test_ldap_private_ca_trust_store() -> None:
    stack = services({"guacamole_auth_type": "ldap", "guacamole_ldap": LDAP,
                      "guacamole_ldap_search_bind_password": "x", "guacamole_ldap_ca_certificate_file": "/ca.pem"})
    app = stack["guacamole"]
    assert app["volumes"] == ["./trust/cacerts:/etc/guacamole-trust/cacerts:ro"]
    assert "-Djavax.net.ssl.trustStore=/etc/guacamole-trust/cacerts" in app["environment"]["CATALINA_OPTS"]
    (block,) = [t for t in load("tasks/configure/02_options.yml") if t.get("name") == "Trust the directory's CA"]
    build = {t["name"]: t for t in block["block"]}["Build the trust store from the image's Java CAs plus the directory's CA"]
    script = build["ansible.builtin.command"]["argv"][-1]
    assert 'cp "$JAVA_HOME/lib/security/cacerts"' in script  # public CAs stay trusted
    assert "-importcert" in script and "/trust/ldap-ca.pem" in script
    rule = build["when"][1]
    assert "guacamole_ldap_ca_copy is changed" in rule
    assert "not guacamole_truststore_stat.stat.exists" in rule
    # Owner review 2026-12-16: rebuilt when the image changes, so the public CAs follow it (Duo).
    assert "!= (guacamole_image_id_before.stdout | trim)" in rule
    assert "guacamole_image_id_before.rc != 0" in rule
    names = [t["name"] for t in block["block"]]
    assert names.index("Remember the image the trust store was built from") > names.index(
        "Build the trust store from the image's Java CAs plus the directory's CA")


def test_drive_and_recordings_share_folders() -> None:
    stack = services({"guacamole_drive_enabled": True, "guacamole_recording_enabled": True})
    assert stack["guacd"]["volumes"] == ["./drive:/drive:rw", "./recordings:/var/lib/guacamole/recordings:rw"]
    assert stack["guacamole"]["volumes"] == ["./recordings:/var/lib/guacamole/recordings:ro"]
    assert "CATALINA_OPTS" not in stack["guacamole"]["environment"]
    env = stack["guacamole"]["environment"]
    assert env["RECORDING_ENABLED"] == "true"
    assert env["RECORDING_SEARCH_PATH"] == "/var/lib/guacamole/recordings"


def test_bundled_proxy() -> None:
    stack = services({"guacamole_proxy_enabled": True, "guacamole_proxy_port": 8443})
    proxy = stack["nginx"]
    assert proxy["image"] == "nginx:1.28-alpine"
    assert proxy["ports"] == ["127.0.0.1:8443:443"]
    assert proxy["volumes"] == ["./nginx/guacamole.conf:/etc/nginx/conf.d/default.conf:ro", "./ssl:/etc/nginx/ssl:ro"]
    assert set(proxy["depends_on"]) == {"guacamole"}
    assert stack["guacamole"]["environment"]["REMOTE_IP_VALVE_ENABLED"] == "true"
    site = (ROLE / "templates/nginx.conf.j2").read_text(encoding="utf-8")
    assert "proxy_pass http://guacamole:8080/guacamole/;" in site
    assert "ssl_certificate /etc/nginx/ssl/guacamole.crt;" in site


def test_teardown_keeps_recordings_and_transferred_files() -> None:
    """Owner review 2026-12-16: never delete user data without an explicit choice."""
    (purge,) = [t for t in load("tasks/state/teardown.yml") if "block" in t]
    tasks = {t["name"]: t for t in purge["block"]}
    keep = tasks["Remove the role's configuration, keeping recordings and transferred files"]
    assert "not guacamole_teardown_remove_data | bool" in keep["when"]
    everything = tasks["Remove the whole role-owned directory, recordings and transferred files included"]
    assert everything["when"] == "guacamole_teardown_remove_data | bool"
    assert load("defaults/main.yml")["guacamole_teardown_remove_data"] is False
    assert "guacamole_teardown_remove_data: true" in (ROLE / "README.md").read_text(encoding="utf-8")


def test_recording_folder_permissions_match_the_images() -> None:
    tasks = {t["name"]: t for t in load("tasks/configure/02_options.yml") if "name" in t}
    folder = tasks["Create the session recording folder (guacd writes, the web application reads)"]
    assert folder["ansible.builtin.file"]["owner"] == "1001"
    assert folder["ansible.builtin.file"]["group"] == "1000"
    assert folder["ansible.builtin.file"]["mode"] == "2750"


def test_install_validates_each_setup() -> None:
    (check,) = [t for t in load("tasks/state/install.yml") if "ansible.builtin.assert" in t]
    rules = "\n".join(check["ansible.builtin.assert"]["that"])
    assert "['ssl', 'starttls', 'none']" in rules
    assert "guacamole_ldap_search_bind_password | length > 0" in rules
    assert "guacamole_duo_client_secret | length >= 40" in rules
    assert "redirect_uri | default('') is match('^https://')" in rules
    assert "(guacamole_proxy_certificate_file | length > 0) == (guacamole_proxy_key_file | length > 0)" in rules
    assert check["no_log"] is True


def test_every_default_is_specified_and_documented() -> None:
    defaults = load("defaults/main.yml")
    options = load("meta/argument_specs.yml")["argument_specs"]["main"]["options"]
    readme = (ROLE / "README.md").read_text(encoding="utf-8")
    assert set(defaults) == set(options)
    for name, value in defaults.items():
        assert options[name]["default"] == value, name
        assert f"`{name}`" in readme, name
    assert options["guacamole_ldap_search_bind_password"]["no_log"] is True
    assert options["guacamole_duo_client_secret"]["no_log"] is True
