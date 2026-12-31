# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""nginx socket routes: a route may reach a Unix socket on the host; off unless a route asks for it."""

import json
import os
import re
from pathlib import Path
from typing import Any

import yaml
from jinja2 import Environment, StrictUndefined

ROLE = Path(__file__).resolve().parents[1] / "roles/nginx"

SOCKET_SITE = {
    "app": {
        "enabled": True,
        "server_name": "app.example.com",
        "upstream_socket": "/run/example-app/http.sock",
        "upstream_socket_group": "example-app-proxy",
        "allowed_clients": ["192.0.2.0/24"],
    }
}
HOST_SITE = {
    "web": {"enabled": True, "server_name": "web.example.com", "upstream_host": "web", "upstream_port": 8080}
}


def render(template: str, **overrides: Any) -> str:
    variables = yaml.safe_load((ROLE / "defaults/main.yml").read_text("utf-8"))
    variables["nginx_proxy_network_name"] = "proxy"
    variables["inventory_hostname"] = "test"
    variables["nginx_file"] = {
        "config": "/opt/nginx/config/nginx.conf",
        "upstream_socket_group": "/opt/nginx/config/upstream-socket-group",
    }
    variables["nginx_directory"] = {"certs": "/opt/nginx/certs"}
    variables.update(overrides)
    env = Environment(undefined=StrictUndefined, autoescape=False, trim_blocks=True)
    env.filters["to_json"] = json.dumps
    env.filters["bool"] = bool
    env.filters["dirname"] = os.path.dirname
    return env.from_string((ROLE / "templates" / template).read_text("utf-8")).render(variables)


def volumes(compose: str) -> list[str]:
    return yaml.safe_load(compose)["services"]["nginx"]["volumes"]


def test_nothing_changes_without_a_socket_route() -> None:
    compose = render("compose.yml.j2", nginx_proxy_sites=HOST_SITE)
    assert volumes(compose) == [
        "/opt/nginx/nginx.conf:/etc/nginx/nginx.conf:ro",
        "/opt/nginx/config:/etc/nginx/managed:ro",
        "/opt/nginx/certs:/etc/nginx/tls:ro",
    ]
    config = render("nginx.conf.j2", nginx_proxy_sites=HOST_SITE)
    assert "unix:" not in config
    assert 'set $proxy_target "http://web:8080";' in config


def test_socket_route_proxies_to_the_socket_and_keeps_the_allow_list() -> None:
    config = render("nginx.conf.j2", nginx_proxy_sites=SOCKET_SITE)
    assert "proxy_pass http://unix:/run/example-app/http.sock:;" in config
    assert "$proxy_target" not in config
    route = config[config.index("# Route: app") :]
    assert "allow 192.0.2.0/24;" in route and "deny all;" in route
    assert "proxy_set_header X-Forwarded-Proto https;" in route


def test_socket_directory_is_mounted_read_only_with_the_group_file() -> None:
    mounts = volumes(render("compose.yml.j2", nginx_proxy_sites=SOCKET_SITE))
    assert "/run/example-app:/run/example-app:ro" in mounts
    assert "/opt/nginx/config/upstream-socket-group:/etc/group:ro" in mounts
    assert all(mount.endswith(":ro") for mount in mounts)


def test_disabled_socket_route_mounts_nothing() -> None:
    site = {"app": {**SOCKET_SITE["app"], "enabled": False}}
    assert len(volumes(render("compose.yml.j2", nginx_proxy_sites=site))) == 3
    assert "unix:" not in render("nginx.conf.j2", nginx_proxy_sites=site)


def test_two_routes_in_one_directory_mount_it_once() -> None:
    sites = {**SOCKET_SITE, "app2": {**SOCKET_SITE["app"], "server_name": "b.example.com"}}
    mounts = volumes(render("compose.yml.j2", nginx_proxy_sites=sites))
    assert mounts.count("/run/example-app:/run/example-app:ro") == 1


def test_group_file_gives_the_socket_group_to_the_nginx_user() -> None:
    text = render(
        "upstream-socket-group.j2",
        nginx_upstream_socket_groups=["example-app-proxy"],
        getent_group={"example-app-proxy": ["x", "987", ""]},
    )
    lines = text.strip().splitlines()
    assert "nginx:x:101:nginx" in lines
    assert "example-app-proxy:x:987:nginx" in lines
    assert all(len(line.split(":")) == 4 for line in lines)


def test_checks_run_before_anything_is_written_and_refuse_unsafe_paths() -> None:
    main = yaml.safe_load((ROLE / "tasks/preflight/main.yml").read_text("utf-8"))
    (step,) = [task for task in main if task["ansible.builtin.include_tasks"] == "04_upstream_sockets.yml"]
    assert "nginx_upstream_socket_sites | length > 0" in step["when"]
    tasks = yaml.safe_load((ROLE / "tasks/preflight/04_upstream_sockets.yml").read_text("utf-8"))
    assert "ansible.builtin.assert" in tasks[0]
    rules = "\n".join(tasks[0]["ansible.builtin.assert"]["that"])
    pattern = re.search(r"upstream_socket is match\('([^']+)'\)", rules).group(1)
    assert re.match(pattern, "/run/example-app/http.sock")
    for bad in ("/etc/passwd", "/http.sock", "run/app/http.sock", "/run/../etc/x.sock", "/run/app/a b.sock", "/run/app/x;"):
        assert not re.match(pattern, bad), bad
    assert "upstream_host is not defined" in rules
    # The role only reads the host's groups and the socket directory; it never creates or changes either.
    modules = {key for task in tasks for key in task if key.startswith("ansible.builtin.")}
    assert modules == {
        "ansible.builtin.assert",
        "ansible.builtin.getent",
        "ansible.builtin.stat",
    }
    writes = yaml.safe_load((ROLE / "tasks/configure/00_upstream_sockets.yml").read_text("utf-8"))
    file_task = next(task for task in writes if "ansible.builtin.file" in task)
    assert "upstream_socket" not in json.dumps(file_task)


def test_another_group_number_makes_the_container_new() -> None:
    """The group file is mounted as one file, so a running container does not see a new one."""
    compose = render("compose.yml.j2", nginx_proxy_sites=SOCKET_SITE, nginx_upstream_socket_group_numbers="app:987")
    assert yaml.safe_load(compose)["services"]["nginx"]["labels"] == {"cookscodeinc.nginx.socket-groups": "app:987"}
    assert "labels" not in yaml.safe_load(render("compose.yml.j2", nginx_proxy_sites=HOST_SITE))["services"]["nginx"]
