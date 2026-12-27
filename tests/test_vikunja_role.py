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
    values["role_path"] = str(ROLE)  # Ansible has it for every role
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
    # These values build on each other, which one pass cannot render. Real Ansible has them: test_vikunja_backup.py
    # (the backup), test_vikunja_forgejo_accounts.py (the accounts) and test_vikunja_by_name.py (the addresses).
    later = (
        "__vikunja_backup",
        "__vikunja_accounts",
        "__vikunja_urls",
        "__vikunja_return",
    )
    role_vars = {k: v for k, v in role_vars.items() if not k.startswith(later)}
    rendered = env.from_string(json.dumps(role_vars)).render(values)
    values.update(json.loads(rendered))
    values["inventory_hostname"] = "host.example.invalid"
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
        ("http://host.example.invalid:3456", "http://host.example.invalid:3456/"),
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


# --- Sign in with Forgejo, set up with no manual steps (decided; design D5, D6) ---


def tasks_of(name: str) -> list[dict[str, Any]]:
    data = yaml.safe_load((ROLE / "tasks" / name).read_text("utf-8"))
    assert isinstance(data, list)
    return data


def flatten(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for task in tasks:
        out.append(task)
        out.extend(flatten(task.get("block", [])))
    return out


def render_config(**overrides: Any) -> dict[str, Any]:
    env = Environment(undefined=StrictUndefined, autoescape=False)
    env.filters["to_json"] = json.dumps
    values = context(**overrides)
    values["__vikunja_forgejo_client"] = {
        "id": 7,
        "client_id": "cid-123",
        "client_secret": "s3cret",
    }
    text = env.from_string(
        (ROLE / "templates/config.yml.j2").read_text("utf-8")
    ).render(values)
    data = yaml.safe_load(text)
    assert isinstance(data, dict)
    return data


def test_forgejo_login_is_off_by_default() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text("utf-8"))
    assert defaults["vikunja_forgejo_login_enabled"] is False
    assert defaults["vikunja_host_network"] is False
    assert defaults["vikunja_forgejo_admin_password"] == ""
    svc = service()
    assert all("config.yml" not in v for v in svc["volumes"])
    assert svc["environment"]["VIKUNJA_SERVICE_INTERFACE"] == ":3456"


def test_host_network_listens_only_on_the_bind_address() -> None:
    svc = service(vikunja_host_network=True)
    assert svc["network_mode"] == "host"
    assert "ports" not in svc
    assert svc["environment"]["VIKUNJA_SERVICE_INTERFACE"] == "127.0.0.1:3456"
    assert (
        service(vikunja_host_network=True, vikunja_bind_ip="::1")["environment"][
            "VIKUNJA_SERVICE_INTERFACE"
        ]
        == "[::1]:3456"
    )


def test_forgejo_login_mounts_the_provider_config_read_only() -> None:
    svc = service(vikunja_forgejo_login_enabled=True, vikunja_host_network=True)
    assert "/opt/vikunja/config.yml:/etc/vikunja/config.yml:ro" in svc["volumes"]
    assert svc["environment"]["VIKUNJA_SERVICE_ENABLEREGISTRATION"] == "false"
    assert svc["environment"]["VIKUNJA_AUTH_LOCAL_ENABLED"] == "true"
    assert (
        service(vikunja_local_login_enabled=False)["environment"][
            "VIKUNJA_AUTH_LOCAL_ENABLED"
        ]
        == "false"
    )


def test_provider_config_names_forgejo_as_the_exact_issuer() -> None:
    provider = render_config()["auth"]["openid"]["providers"]["forgejo"]
    assert render_config()["auth"]["openid"]["enabled"] is True
    assert provider == {
        "name": "Forgejo",
        "authurl": "http://127.0.0.1:3300",
        "clientid": "cid-123",
        "clientsecret": "s3cret",
        "scope": "openid profile email",
    }


def test_secret_never_reaches_the_compose_file() -> None:
    text = (ROLE / "templates/compose.yml.j2").read_text("utf-8")
    assert "client_secret" not in text
    assert "clientsecret" not in text.lower()


def test_forgejo_login_tasks_never_log_credentials() -> None:
    tasks = flatten(tasks_of("configure/02_forgejo_login.yml"))
    for task in tasks:
        text = json.dumps(task)
        if "admin_password" in text or "client_secret" in text or "slurp" in text:
            assert task.get("no_log") is True or any(
                parent.get("no_log") is True
                and task in flatten(parent.get("block", []))
                for parent in tasks
            ), task["name"]


def test_forgejo_api_calls_stay_on_forgejo() -> None:
    calls = [
        t["ansible.builtin.uri"]
        for t in flatten(tasks_of("configure/02_forgejo_login.yml"))
        if "ansible.builtin.uri" in t
    ]
    assert len(calls) == 3
    for call in calls:
        assert call["url"].startswith(
            "{{ vikunja_forgejo_url }}api/v1/user/applications/oauth2"
        )
        assert call["follow_redirects"] == "none"
        assert call["use_proxy"] is False
        assert call["force_basic_auth"] is True
        assert call["unredirected_headers"] == ["Authorization"]


def test_application_is_replaced_only_when_the_saved_client_does_not_match() -> None:
    tasks = tasks_of("configure/02_forgejo_login.yml")
    block = next(t for t in tasks if "block" in t)
    assert block["when"] == "not (__vikunja_client_matches | bool)"
    record = next(
        t for t in block["block"] if t["name"] == "Save the new client record root-only"
    )
    copy = record["ansible.builtin.copy"]
    assert copy["mode"] == "0600" and copy["owner"] == "root"
    written = next(
        t for t in tasks if t["name"] == "Write Vikunja's sign-in provider config"
    )
    tmpl = written["ansible.builtin.template"]
    assert tmpl["mode"] == "0400"
    assert tmpl["owner"] == "{{ vikunja_runtime_uid }}"


def test_loopback_forgejo_requires_host_network() -> None:
    check = next(
        t
        for t in tasks_of("preflight/02_inputs.yml")
        if t["name"] == "Require a Forgejo address Vikunja can reach"
    )
    joined = " ".join(check["ansible.builtin.assert"]["that"])
    assert "vikunja_host_network" in joined
    assert "127.0.0.1" in joined


def test_every_run_proves_vikunja_answers_with_the_asked_sign_in() -> None:
    install = flatten(tasks_of("state/install.yml"))
    names = [t.get("ansible.builtin.include_tasks") for t in install]
    assert names[:2] == [None, "configure/01_seed.yml"]
    assert names[-1] == "configure/03_verify.yml"
    login = next(
        t
        for t in install
        if t.get("ansible.builtin.include_tasks") == "configure/02_forgejo_login.yml"
    )
    assert login["when"] == "vikunja_forgejo_login_enabled | bool and not ansible_check_mode"
    verify = tasks_of("configure/03_verify.yml")
    assert (
        verify[0]["ansible.builtin.uri"]["url"]
        == "{{ vikunja_local_url | trim }}api/v1/info"
    )
    assert "frontend_url" in verify[1]["ansible.builtin.assert"]["that"]
    that = " ".join(verify[2]["ansible.builtin.assert"]["that"])
    assert "openid_connect" in that and "auth_url" in that


def test_issuer_matches_what_forgejo_reports() -> None:
    """manual run 2026-12-09: Forgejo's discovery says "issuer": "http://127.0.0.1:3300" (no slash), and Vikunja
    requires an exact match, so the slash in vikunja_forgejo_url must not reach the issuer.
    """
    provider = render_config(vikunja_forgejo_url="http://127.0.0.1:3300/")["auth"][
        "openid"
    ]["providers"]
    assert provider["forgejo"]["authurl"] == "http://127.0.0.1:3300"
    custom = render_config(vikunja_forgejo_issuer="https://git.example.invalid/")[
        "auth"
    ]["openid"]["providers"]
    assert custom["forgejo"]["authurl"] == "https://git.example.invalid/"


# --- Agent accounts (PB-05; owner decision D7: the server makes them, cookscodeinc.ai only uses the token) ---


def service_account_tasks() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for name in (
        "service_accounts.yml",
        "service_accounts/account.yml",
        "service_accounts/lookup.yml",
        "service_accounts/token.yml",
    ):
        out.extend(flatten(tasks_of(name)))
    return out


def test_service_accounts_never_get_board_deletion() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text("utf-8"))
    assert defaults["vikunja_service_accounts"] == []
    assert defaults["vikunja_service_token_group_prefixes"] == [
        "projects",
        "tasks",
        "labels",
    ]
    denied = defaults["vikunja_service_token_denied"]
    for group in ("projects", "projects_views", "projects_views_buckets"):
        assert denied[group] == ["delete"]
    block = next(t for t in tasks_of("service_accounts/token.yml") if "block" in t)
    check = next(t for t in block["block"] if "ansible.builtin.assert" in t)
    assert (
        "'delete' not in (__vikunja_service_permissions.projects | default([]))"
        in check["ansible.builtin.assert"]["that"]
    )


def test_service_account_secrets_are_never_logged() -> None:
    secret_words = (
        "password",
        "__vikunja_service_login",
        "__vikunja_service_new",
        "__vikunja_service_saved",
        "record_file",
        "vikunja_service_tokens",
    )
    in_quiet_block = [
        child
        for task in service_account_tasks()
        if "block" in task and task.get("no_log") is True
        for child in flatten(task["block"])
    ]
    for task in service_account_tasks():
        if any(
            k in task
            for k in (
                "block",
                "ansible.builtin.assert",
                "ansible.builtin.include_tasks",
            )
        ):
            continue
        text = json.dumps({k: v for k, v in task.items() if k != "name"})
        if any(word in text for word in secret_words):
            assert task.get("no_log") is True or task in in_quiet_block, task["name"]


def test_token_record_is_root_only() -> None:
    tasks = service_account_tasks()
    record = next(
        t for t in tasks if t["name"] == "Service token: save the record root-only"
    )
    copy = record["ansible.builtin.copy"]
    assert (copy["owner"], copy["group"], copy["mode"]) == ("root", "root", "0600")
    folder = next(
        t
        for t in tasks
        if t["name"] == "Keep the token records in a root-only directory"
    )
    assert folder["ansible.builtin.file"]["mode"] == "0700"


def test_service_accounts_use_vikunjas_own_command_line() -> None:
    role_vars = yaml.safe_load((ROLE / "vars/main.yml").read_text("utf-8"))
    assert role_vars["vikunja_cli"] == [
        "docker",
        "exec",
        "{{ vikunja_container_name }}",
        "/app/vikunja/vikunja",
    ]
    argvs = [
        json.dumps(t["ansible.builtin.command"]["argv"])
        for t in service_account_tasks()
        if "ansible.builtin.command" in t
    ]
    assert any("'user', 'create'" in a for a in argvs)
    # this run's password, then an unknown one at the end
    assert sum("'reset-password'" in a for a in argvs) == 2


def test_service_accounts_entry_point_is_documented() -> None:
    specs = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text("utf-8"))[
        "argument_specs"
    ]
    assert (
        specs["service_accounts"]["options"]["vikunja_service_accounts"]["required"] is True
    )
    assert "service_accounts" in (ROLE / "README.md").read_text("utf-8")


# --- Read-only accounts and the company team (GitHub mirror design D9, D10) ---


def test_read_accounts_get_only_read_permissions() -> None:
    token = next(t for t in tasks_of("service_accounts/token.yml") if "block" in t)
    choose = next(t for t in token["block"] if "ansible.builtin.set_fact" in t)
    text = choose["ansible.builtin.set_fact"]["__vikunja_service_permissions"]
    assert "select('match', '^read' if (__vikunja_service_access == 'read'" in text
    account = tasks_of("service_accounts/account.yml")
    known = next(
        t for t in account if t["name"] == "Service account: require a known access level"
    )
    assert (
        known["ansible.builtin.assert"]["that"]
        == "__vikunja_service_access in ['write', 'read']"
    )


def test_agents_only_read_teams() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text("utf-8"))
    assert defaults["vikunja_service_token_read_group_prefixes"] == ["teams"]
    assert "teams" not in defaults["vikunja_service_token_group_prefixes"]
    block = next(t for t in tasks_of("service_accounts/token.yml") if "block" in t)
    choose = next(t for t in block["block"] if "choose the permissions" in t["name"])
    rule = choose["ansible.builtin.set_fact"]["__vikunja_service_permissions"]
    assert "is match(__vikunja_service_read_only_groups)" in rule
    assert "vikunja_service_token_read_group_prefixes" in choose["loop"]
    variables = yaml.safe_load((ROLE / "vars/main.yml").read_text("utf-8"))
    assert (
        "vikunja_service_token_read_group_prefixes"
        in variables["__vikunja_service_read_only_groups"]
    )


def test_tokens_are_replaced_when_access_or_policy_changes() -> None:
    tasks = tasks_of("service_accounts/token.yml")
    keep = next(
        t for t in tasks if t["name"] == "Service token: decide whether to keep it"
    )
    rule = keep["ansible.builtin.set_fact"]["__vikunja_service_keep"]
    assert (
        "__vikunja_service_saved.access | default('write') == __vikunja_service_access"
        in rule
    )
    assert (
        "__vikunja_service_saved.policy | default(1) | int == vikunja_service_token_policy | int"
        in rule
    )
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text("utf-8"))
    assert defaults["vikunja_service_token_policy"] == 3
    assert defaults["vikunja_service_token_denied"]["projects_teams"] == ["delete"]
    assert defaults["vikunja_service_token_denied"]["projects_users"] == ["delete"]


def test_team_is_kept_by_a_service_account_and_never_loses_people() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text("utf-8"))
    assert defaults["vikunja_team"] == {}
    assert (
        defaults["vikunja_team_service_account"]["username"] == "cookscodeinc-ansible"
    )
    team = flatten(tasks_of("team.yml"))
    signin = next(
        t for t in team if t["name"] == "Team: sign the service account in for this run"
    )
    assert signin["vars"]["__vikunja_service"]["token"] is False
    methods = [
        t["ansible.builtin.uri"].get("method", "GET")
        for t in team
        if "ansible.builtin.uri" in t
    ]
    assert "DELETE" not in methods
    block = next(t for t in tasks_of("team.yml") if "block" in t)
    retire = block["always"][0]
    assert "'reset-password'" in json.dumps(retire["ansible.builtin.command"]["argv"])
    assert retire["no_log"] is True


def test_team_entry_point_is_documented() -> None:
    specs = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text("utf-8"))[
        "argument_specs"
    ]
    assert specs["team"]["options"]["vikunja_team"]["required"] is True
    readme = (ROLE / "README.md").read_text("utf-8")
    assert "entry point `team`" in readme and "access: read" in readme
