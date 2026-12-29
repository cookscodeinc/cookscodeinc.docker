# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A changed configuration file reaches the containers, in every role that starts a Compose stack.

cookscodeinc.utils.container_engine leaves containers alone when nothing changed. It finds a changed setting, env_file,
image or single mounted file itself; a file inside a mounted folder it has to be told (<role>_mounted_configuration).
So every file that a role writes is one of three: named in its Compose template, named in that list, or here with the
reason why no container has to be made new for it."""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from jinja2.nativetypes import NativeEnvironment

ROOT = Path(__file__).resolve().parents[1]
ROLES = ROOT / "roles"
CALL = re.compile(r'container_engine_desired_state: "?present')
NOT_FOR_A_CONTAINER = {
    "cubicle_file.paperclip_password": "for the step that makes the account, root only",
    "cubicle_file.paperclip_reader": "a program of the host",
    "cubicle_file.registry": "in the mounted status folder, read for every request",
    "cubicle_file.status_relay": "a program of the host",
    "cubicle_reader_unit.destination": "a systemd unit",
    "cubicle_relay_unit.destination": "a systemd unit",
    "desktop_commander_directory.build": "goes into the image; Compose sees the new image",
    "desktop_commander_file.dockerfile": "goes into the image; Compose sees the new image",
    "docker_mcp_gateway_directory.base }}/longmemory_acceptance.py": "run by the role, then removed",
    "forgejo_api_helper": "a program of the host",
    "guacamole_file.admin_password_set": "a note of the role",
    "guacamole_file.ldap_ca": "goes into the trust store, a single mounted file",
    "guacamole_file.truststore_image": "a note of the role",
    "headscale_file.client_preauth_command": "for the administrator",
    "headscale_file.client_preauth_key": "for the administrator",
    "mcp_inspector_file.catalog": "written once; the application changes it itself",
    "nginx_file.hosts": "the host's own names",
    "nginx_file.served_names": "a program of the host and its settings",
    "nginx_public_file.logrotate": "for the host's logrotate",
    "instances/default/secrets/master.key": "written once, inside the data folder that is mounted whole",
    "ollama_file.mcp_inspector_catalog": "written once; the application changes it itself",
    "paperclip_directory.plugins }}/{{ item }}": "for npm; paperclip_file.plugins tells which list is installed",
    "paperclip_file.restored": "notes which backup is in place",
    "solidinvoice_onboarding_temp.path": "run by the role, then removed",
    "solidinvoice_existing_temp.path": "run by the role, then removed",
    "timesketch_file.secret_key": "read by the role; its value is in timesketch.conf",
    "vikunja_file.board_layout": "a program of the host",
    "vikunja_file.forgejo_client": "a note of the role; its values are in config.yml",
    "vikunja_github_boards_tmp.path": "run by the role, then removed",
    "__vikunja_service_record": "for the program that uses the account",
}
OF_THE_HOST = ("/etc/systemd/", "/etc/tmpfiles.d/")
# Mounted one by one, under names the template puts together.
MOUNTED_IN_A_LOOP = {
    "docker_mcp_gateway": (
        "/managed-base.yaml",
        "/managed-{{ item.key }}.yaml",
        "catalog_assets }}/{{ item.key }}",
    ),
    "guacamole": ("/initdb.sql", "guacamole_file.nginx_site"),
}


def callers() -> dict[str, list[Path]]:
    found: dict[str, list[Path]] = {}
    for path in sorted(ROLES.glob("*/tasks/**/*.yml")):
        if CALL.search(path.read_text(encoding="utf-8")):
            found.setdefault(path.relative_to(ROLES).parts[0], []).append(path)
    return found


CALLERS = callers()


def written(tasks: Any) -> Iterator[str]:
    """The place of every file that these tasks write."""
    for task in tasks or []:
        for module in ("template", "copy", "lineinfile", "blockinfile", "get_url"):
            settings = task.get(f"ansible.builtin.{module}")
            if isinstance(settings, dict):
                yield settings.get("dest") or settings["path"]
        for part in ("block", "rescue", "always"):
            yield from written(task.get(part))


def variables(role: str) -> dict[str, Any]:
    return (
        yaml.safe_load((ROLES / role / "vars/main.yml").read_text(encoding="utf-8"))
        or {}
    )


def files_of(role: str) -> set[str]:
    paths = (ROLES / role / "tasks").rglob("*.yml")
    # The other parts of the forgejo role (runners, mirrors, previews) are not in its Compose stack.
    if role == "forgejo":
        paths = (ROLES / role / "tasks/configure").glob("*.yml")
    return {
        place
        for path in paths
        for place in written(yaml.safe_load(path.read_text(encoding="utf-8")))
    }


def test_the_look_sees_the_roles() -> None:
    assert len(CALLERS) >= 25 and {"nginx", "forgejo", "vikunja", "guacamole"} <= set(
        CALLERS
    )
    assert "{{ searxng_file.settings }}" in files_of("searxng")


@pytest.mark.parametrize("role", CALLERS)
def test_every_file_a_role_writes_reaches_its_containers(role: str) -> None:
    compose = (ROLES / role / "templates/compose.yml.j2").read_text(encoding="utf-8")
    named = str(variables(role).get(f"{role}_mounted_configuration", ""))
    named += str({key: value for key, value in variables(role).items() if key in named})
    for place in files_of(role):
        key = (re.search(r"\w+_file\.\w+", place) or [place])[0]
        assert (
            key.endswith(("_file.compose", "_file.marker"))
            or key in compose
            or place.startswith(OF_THE_HOST)
            or key in named
            or place.endswith(MOUNTED_IN_A_LOOP.get(role, ()))
            or key in "".join(MOUNTED_IN_A_LOOP.get(role, ()))
            or any(known in place for known in NOT_FOR_A_CONTAINER)
        ), f"{role} writes {place}: name it in {role}_mounted_configuration, or say here why no container needs it"


@pytest.mark.parametrize("role", CALLERS)
def test_a_role_with_a_list_hands_it_over_in_every_call(role: str) -> None:
    listed = f"{role}_mounted_configuration" in variables(role)
    line = f'container_engine_config_paths: "{{{{ {role}_mounted_configuration }}}}"'
    for path in CALLERS[role]:
        assert (line in path.read_text(encoding="utf-8")) is listed, path


def paths(role: str, **settings: Any) -> list[str]:
    """The role's list with these settings; Ansible's bool and default are enough for it."""
    engine = NativeEnvironment()
    engine.filters["bool"] = bool
    known = variables(role) | settings
    value = known[f"{role}_mounted_configuration"]
    for _ in range(9):  # a variable names another one
        text = str(value)
        value = engine.from_string(text).render(known) if "{{" in text else value
    return list(value)


FILES = {
    name: {
        key: f"/x/{key}"
        for key in (
            "config",
            "headplane_config",
            "headplane_cookie_secret",
            "headplane_api_key",
        )
    }
    for name in ("headscale_file",)
}


def test_headscale_leaves_out_what_headplane_changes_itself() -> None:
    assert paths("headscale", **FILES) == ["/x/config"]
    both = [
        "/x/config",
        "/x/headplane_config",
        "/x/headplane_cookie_secret",
        "/x/headplane_api_key",
    ]
    assert paths("headscale", **FILES, headscale_manage_headplane=True) == both
    with_docker = {
        "headscale_manage_headplane": True,
        "headscale_headplane_docker_enabled": True,
    }
    assert paths("headscale", **FILES, **with_docker) == both[1:]


def test_guacamole_names_the_pair_its_proxy_uses_and_nothing_without_the_proxy() -> (
    None
):
    pair = {"guacamole_proxy_certificate": "/x/crt", "guacamole_proxy_key": "/x/key"}
    assert paths("guacamole", **pair, guacamole_proxy_enabled=True) == [
        "/x/crt",
        "/x/key",
    ]
    assert paths("guacamole", **pair, guacamole_proxy_enabled=False) == []


def test_ollama_names_searxng_only_when_it_runs() -> None:
    files = {
        "ollama_file": {
            "searxng_settings": "/x/settings",
            "searxng_limiter": "/x/limiter",
        }
    }
    assert paths("ollama", **files, ollama_manage_searxng=True) == [
        "/x/settings",
        "/x/limiter",
    ]
    assert paths("ollama", **files, ollama_manage_searxng=False) == []
