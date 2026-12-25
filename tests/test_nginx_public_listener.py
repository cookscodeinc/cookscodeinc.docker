# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""nginx public listener: off by default; only named sites and listed paths; everything else dropped."""

import json
from pathlib import Path
from typing import Any

import yaml
from jinja2 import Environment, StrictUndefined

ROLE = Path(__file__).resolve().parents[1] / "roles/nginx"

SITE = {
    "headscale": {
        "enabled": True,
        "server_name": "headscale.cookscodehq.com",
        "upstream_host": "headscale",
        "upstream_port": 8080,
        "websocket": True,
        "exact_paths": ["/key", "/ts2021"],
        "prefix_paths": ["/register/"],
    }
}


def render(template: str, **overrides: Any) -> str:
    variables = yaml.safe_load((ROLE / "defaults/main.yml").read_text("utf-8"))
    variables["nginx_public_bind_ip"] = "192.0.2.25"
    variables["nginx_proxy_network_name"] = "proxy"
    variables["inventory_hostname"] = "test"
    variables["nginx_file"] = {"config": "/opt/nginx/config/nginx.conf"}
    variables["nginx_directory"] = {"certs": "/opt/nginx/certs"}
    variables["nginx_public_directory"] = {"certs": "/opt/nginx/public-certs", "logs": "/opt/nginx/logs"}
    variables.update(overrides)
    env = Environment(undefined=StrictUndefined, autoescape=False, trim_blocks=True)
    env.filters["to_json"] = json.dumps
    env.filters["bool"] = bool
    return env.from_string((ROLE / "templates" / template).read_text("utf-8")).render(variables)


def public_part(config: str) -> str:
    return config[config.index("# Public listener") :]


def test_off_by_default() -> None:
    assert yaml.safe_load((ROLE / "defaults/main.yml").read_text("utf-8"))["nginx_public_enabled"] is False
    assert "Public listener" not in render("nginx.conf.j2")
    compose = yaml.safe_load(render("compose.yml.j2"))
    assert len(compose["services"]["nginx"]["ports"]) == 2
    assert not any("public" in volume for volume in compose["services"]["nginx"]["volumes"])


def test_unknown_names_are_refused_at_the_handshake() -> None:
    public = public_part(render("nginx.conf.j2", nginx_public_enabled=True, nginx_public_sites=SITE))
    default = public[: public.index("# Public route")]
    assert "listen 9443 ssl default_server;" in default
    assert "ssl_reject_handshake on;" in default
    assert "proxy_pass" not in default


def test_only_listed_paths_are_proxied_and_the_rest_dropped() -> None:
    public = public_part(render("nginx.conf.j2", nginx_public_enabled=True, nginx_public_sites=SITE))
    route = public[public.index("# Public route") :]
    assert "server_name headscale.cookscodehq.com;" in route
    assert "location = /key {" in route
    assert "location = /ts2021 {" in route
    assert "location ^~ /register/ {" in route
    assert route.count("proxy_pass") == 3
    catch_all = route[route.index("location / {") :]
    assert "return 444;" in catch_all
    assert "proxy_pass" not in catch_all
    for private in ("/api", "/swagger", "/metrics", "/admin"):
        assert private not in route


def test_rate_limits_own_log_and_own_certificate() -> None:
    public = public_part(render("nginx.conf.j2", nginx_public_enabled=True, nginx_public_sites=SITE))
    assert "limit_req_zone $binary_remote_addr zone=public_req:10m rate=10r/s;" in public
    assert "limit_req zone=public_req burst=20 nodelay;" in public
    assert "limit_conn public_conn 20;" in public
    assert "access_log /var/log/nginx-public/public-access.log public;" in public
    assert "ssl_certificate_key /etc/nginx/public-tls/headscale/privkey.pem;" in public
    assert "/etc/nginx/tls/server.key" not in public
    assert "proxy_set_header Upgrade $http_upgrade;" in public
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in public


def test_disabled_sites_are_left_out() -> None:
    site = {"headscale": {**SITE["headscale"], "enabled": False}}
    public = public_part(render("nginx.conf.j2", nginx_public_enabled=True, nginx_public_sites=site))
    assert "# Public route" not in public
    assert "ssl_reject_handshake on;" in public


def test_compose_publishes_only_the_public_port_on_the_bind_address() -> None:
    compose = yaml.safe_load(render("compose.yml.j2", nginx_public_enabled=True, nginx_public_sites=SITE))
    service = compose["services"]["nginx"]
    assert "192.0.2.25:443:9443" in service["ports"]
    assert "/opt/nginx/public-certs:/etc/nginx/public-tls:ro" in service["volumes"]
    assert "/opt/nginx/logs:/var/log/nginx-public:rw" in service["volumes"]
    assert service["read_only"] is True


def test_sites_must_list_paths_and_cannot_publish_everything() -> None:
    checks = yaml.safe_load((ROLE / "tasks/preflight/02_routes.yml").read_text("utf-8"))
    check = next(t for t in checks if t["name"] == "Require safe public sites")
    rules = " ".join(check["ansible.builtin.assert"]["that"])
    assert "length > 0" in rules
    assert "'/' not in (site.value.prefix_paths | default([]))" in rules
    tasks = yaml.safe_load((ROLE / "tasks/configure/02_public.yml").read_text("utf-8"))
    keys = next(t for t in tasks if t["name"] == "Keep the public private keys root-only")
    assert keys["ansible.builtin.file"]["mode"] == "0600"
