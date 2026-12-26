# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""nginx listeners: standard ports, the UniFi inform port, and the loopback listener for the host itself.

One ansible-playbook run applies the real role to several stand-in machines, one per case. Only what cannot run here is
replaced: Docker (its two modules and the shared container engine), the Docker package role, root as the owner of files,
and /etc/hosts (each machine has a file of its own). The machines named port-... ask this computer's real kernel about
ports that the test holds or leaves free; for the others every port is free.
"""

import json
import re
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from nginx_helper import failed, lay_out, recap, run_role

ROOT = Path(__file__).resolve().parents[1]
GATEWAY = "198.51.100.1"
HOSTS_FILE = "127.0.0.1 localhost\n192.0.2.10 proxy.example.com proxy\n"
BLOCK = (
    "# BEGIN Ansible managed: cookscodeinc.docker.nginx loopback listener\n"
    "127.0.0.1 app.example.com\n127.0.0.1 web.example.com\n"
    "# END Ansible managed: cookscodeinc.docker.nginx loopback listener\n"
)
SITES = {
    "app": {
        "enabled": True,
        "server_name": "app.example.com",
        "upstream_host": "app",
        "upstream_port": 3000,
        "allowed_clients": ["192.0.2.0/24"],
        "own_address_none": "a stand-in",
    },
    "web": {
        "enabled": True,
        "server_name": "web.example.com 192.0.2.10 *.web.example.com",
        "upstream_host": "web",
        "upstream_port": 8443,
        "upstream_scheme": "https",
        "websocket": True,
        "own_address_none": "a stand-in",
    },
    "off": {"enabled": False, "server_name": "off.example.com", "upstream_host": "off", "upstream_port": 80},
}
STANDARD = {
    "nginx_host_bind_ip": "192.0.2.10",
    "nginx_http_external_port": 80,
    "nginx_https_external_port": 443,
    "nginx_unifi_inform_enabled": True,
    "nginx_unifi_inform_external_port": 8080,
    "nginx_loopback_enabled": True,
    "nginx_loopback_manage_host_entries": True,
}
CASES: dict[str, dict[str, Any]] = {
    "defaults": {"nginx_unifi_inform_enabled": True},
    "standard": STANDARD,
    "names-by-hand": {**STANDARD, "nginx_loopback_manage_host_entries": False},
    "switched-off": {**STANDARD, "nginx_loopback_enabled": False, "hosts_before": HOSTS_FILE + BLOCK},
    "torn-down": {**STANDARD, "nginx_state": "teardown", "hosts_before": HOSTS_FILE + BLOCK},
    "every-address": {**STANDARD, "nginx_host_bind_ip": "0.0.0.0"},
    "not-loopback": {**STANDARD, "nginx_loopback_bind_ip": "192.0.2.11"},
    "same-container-port": {**STANDARD, "nginx_loopback_https_internal_port": 8443},
    "public-on-443": {**STANDARD, "nginx_public_enabled": True},
    "no-gateway": {**STANDARD, "network_config": [{"Subnet": "198.51.100.0/24"}]},
}
ENGINE = """
- name: Note what the machine looks like when the container starts or goes
  ansible.builtin.shell: >-
    cp {{ machine }}/hosts {{ machine }}/hosts-seen-by-engine &&
    echo {{ container_engine_desired_state }} >> {{ machine }}/engine
"""


def port_cases(work: Path) -> tuple[dict[str, dict[str, Any]], list[socket.socket]]:
    """Machines whose ports are asked for at the real kernel, and the sockets that hold some of them."""
    held = []

    def machine(name: str, holder: str = "", container: str = "", **more: Any) -> dict[str, Any]:
        with socket.socket() as one, socket.socket() as two:
            one.bind(("0.0.0.0", 0))
            two.bind(("0.0.0.0", 0))
            http, https = one.getsockname()[1], two.getsockname()[1]
        if holder:
            held.append(socket.create_server((holder, https)))
        ports = [
            {"IP": "127.0.0.1", "PublicPort": https, "PrivatePort": 8444, "Type": "tcp"},
            {"PrivatePort": 80, "Type": "tcp"},
        ]
        folder = str(work / name / "nginx") if container == "own" else "/opt/other/nginx"
        return {
            "nginx_host_bind_ip": "127.0.0.10",
            "nginx_http_external_port": http,
            "nginx_https_external_port": https,
            "nginx_loopback_enabled": True,
            "ask_kernel": sys.executable,
            "running": [{"Id": "1", "folder": folder, "Ports": ports}] if container else [],
            **more,
        }

    cases = {
        "port-free": machine("port-free"),
        "port-held": machine("port-held", holder="127.0.0.1"),
        "port-held-everywhere": machine("port-held-everywhere", holder="0.0.0.0", nginx_loopback_enabled=False),
        "port-own": machine("port-own", holder="127.0.0.1", container="own"),
        "port-other-container": machine("port-other-container", container="other"),
        "port-no-address": machine("port-no-address", nginx_host_bind_ip="192.0.2.10"),
    }
    return cases, held


@pytest.fixture(scope="module")
def machines(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    """Run the role once on every machine; returns their folder and what Ansible printed."""
    work = tmp_path_factory.mktemp("nginx")
    # A container that runs, and names that all answer: tests/test_nginx_served_names.py is about those.
    docker = "#!/bin/sh\n[ \"$1\" != inspect ] || echo true 1\n"
    lay_out(work, ENGINE, {"docker": docker, "nsenter": "#!/bin/sh\nexit 0\n"})
    hosts = {}
    asking, held = port_cases(work)
    cases = {**CASES, **asking}
    for name, settings in cases.items():
        machine = work / name
        machine.mkdir()
        (machine / "hosts").write_text(settings.get("hosts_before", HOSTS_FILE), encoding="utf-8")
        hosts[name] = {
            "machine": str(machine),
            "nginx_base_dir": str(machine / "nginx"),
            "nginx_proxy_sites": SITES,
            "nginx_self_signed_key_algorithm": "EC",
            "nginx_self_signed_key_option": "ec_paramgen_curve:P-256",
            **settings,
        }
    output = run_role(work, hosts)
    (work / "check.txt").write_text(run_role(work, hosts, "--check", "--limit", "port-held"), encoding="utf-8")
    for holder in held:
        holder.close()
    (work / "output.txt").write_text(output, encoding="utf-8")
    assert set(recap(output)) == set(cases), output[-3000:]
    return work, output


def published(work: Path, machine: str) -> list[str]:
    compose = yaml.safe_load((work / machine / "nginx/compose.yml").read_text(encoding="utf-8"))
    return compose["services"]["nginx"]["ports"]


def servers(work: Path, machine: str) -> list[str]:
    """Every server block of the rendered nginx.conf, one text per block."""
    config = (work / machine / "nginx/config/nginx.conf").read_text(encoding="utf-8")
    blocks = []
    for start in re.finditer(r"^    server \{\n", config, re.MULTILINE):
        blocks.append(config[start.start() : config.index("\n    }\n", start.start())])
    return blocks


def site(work: Path, machine: str, port: int, name: str) -> str:
    """The one HTTPS server block that serves a name on a container port."""
    (block,) = [b for b in servers(work, machine) if f"listen {port} ssl;" in b and f"server_name {name}" in b]
    return block


def access(block: str) -> list[str]:
    return re.findall(r"^ +((?:allow|deny) \S+);(?:  #.*)?$", block, re.MULTILINE)


def test_the_defaults_publish_and_redirect_as_before(machines: tuple[Path, str]) -> None:
    work, output = machines
    assert failed(output, "defaults") == ""
    assert published(work, "defaults") == ["0.0.0.0:8080:8080", "0.0.0.0:8443:8443"]
    config = (work / "defaults/nginx/config/nginx.conf").read_text(encoding="utf-8")
    assert config.count("return 308 https://$host:8443$request_uri;") == 2
    assert "8444" not in config
    assert "X-Forwarded-Port 8443;" in site(work, "defaults", 8443, "app.example.com")
    assert (work / "defaults/hosts").read_text(encoding="utf-8") == HOSTS_FILE


def test_a_standard_port_is_left_out_of_the_redirect(machines: tuple[Path, str]) -> None:
    work, output = machines
    assert failed(output, "standard") == ""
    config = (work / "standard/nginx/config/nginx.conf").read_text(encoding="utf-8")
    assert re.findall(r"return 308 (\S+);", config) == ["https://$host$request_uri"] * 2
    assert set(re.findall(r"X-Forwarded-Port (\d+);", config)) == {"443"}


def test_inform_keeps_its_port_and_the_loopback_listener_is_published_on_loopback_only(
    machines: tuple[Path, str],
) -> None:
    work, _ = machines
    assert published(work, "standard") == [
        "192.0.2.10:80:8080",
        "192.0.2.10:443:8443",
        "192.0.2.10:8080:8080",  # the same listener as port 80: /inform and the redirect
        "127.0.0.1:80:8080",
        "127.0.0.1:443:8444",
    ]
    plain = [b for b in servers(work, "standard") if "listen 8080" in b]
    assert len(plain) == 3 and all("location /inform {" in block for block in plain)


def test_the_loopback_listener_serves_the_same_sites_to_the_gateway_only(machines: tuple[Path, str]) -> None:
    work, _ = machines
    for name in ("app.example.com", "web.example.com"):
        network, loopback = (site(work, "standard", port, name) for port in (8443, 8444))
        assert access(loopback) == [f"allow {GATEWAY}", "deny all"]

        def rest(block: str) -> list[str]:
            return [line for line in block.splitlines() if not re.match(r" +(listen|allow|deny) ", line)]

        assert rest(loopback) == rest(network)
    # 127.0.0.1 is the role's own look, from inside the container; the loopback listener does not need it.
    network = access(site(work, "standard", 8443, "app.example.com"))
    assert network == ["allow 127.0.0.1", "allow 192.0.2.0/24", "deny all"]
    assert access(site(work, "standard", 8443, "web.example.com")) == []
    assert len([b for b in servers(work, "standard") if "listen 8444 ssl;" in b]) == 2
    (unmatched,) = [b for b in servers(work, "standard") if "listen 8444 ssl default_server;" in b]
    assert "return 444;" in unmatched and "proxy_pass" not in unmatched


def test_the_names_point_at_the_loopback_listener_once_the_container_is_up(machines: tuple[Path, str]) -> None:
    work, _ = machines
    assert (work / "standard/hosts").read_text(encoding="utf-8") == HOSTS_FILE + BLOCK
    assert (work / "standard/hosts-seen-by-engine").read_text(encoding="utf-8") == HOSTS_FILE
    assert (work / "names-by-hand/hosts").read_text(encoding="utf-8") == HOSTS_FILE
    assert published(work, "names-by-hand") == published(work, "standard")


def test_the_names_go_when_the_listener_goes(machines: tuple[Path, str]) -> None:
    work, output = machines
    assert failed(output, "switched-off") == failed(output, "torn-down") == ""
    assert (work / "switched-off/hosts").read_text(encoding="utf-8") == HOSTS_FILE
    assert not any(port.startswith("127.") for port in published(work, "switched-off"))
    assert (work / "torn-down/hosts-seen-by-engine").read_text(encoding="utf-8") == HOSTS_FILE
    assert (work / "torn-down/engine").read_text(encoding="utf-8") == "absent\n"
    assert not (work / "torn-down/nginx").exists()


@pytest.mark.parametrize(
    ("machine", "message"),
    [
        ("every-address", "Two Nginx listeners want the same host port"),
        ("public-on-443", "Two Nginx listeners want the same host port"),
        ("not-loopback", "must be an address in 127.0.0.0/8"),
        ("same-container-port", "container port that no other listener uses"),
        ("no-gateway", "Docker names no gateway address"),
    ],
)
def test_a_wrong_listener_is_refused_before_the_container_is_touched(
    machines: tuple[Path, str], machine: str, message: str
) -> None:
    work, output = machines
    assert message in failed(output, machine)
    assert not (work / machine / "engine").exists()
    assert not list((work / machine).glob("nginx/**/*.conf")) and not (work / machine / "nginx/compose.yml").exists()
    assert (work / machine / "hosts").read_text(encoding="utf-8") == HOSTS_FILE


@pytest.mark.parametrize("machine", ["port-free", "port-own"])
def test_free_ports_and_the_ports_of_its_own_container_are_accepted(machines: tuple[Path, str], machine: str) -> None:
    work, output = machines
    assert failed(output, machine) == ""
    assert (work / machine / "engine").read_text(encoding="utf-8") == "present\n"


@pytest.mark.parametrize(
    ("machine", "address", "reason", "setting"),
    [
        ("port-held", "127.0.0.1", "is held by another program", "nginx_loopback_bind_ip"),
        ("port-held-everywhere", "127.0.0.10", "is held by another program", "nginx_https_external_port"),
        ("port-other-container", "127.0.0.1", "is held by another program", "nginx_loopback_bind_ip"),
        ("port-no-address", "192.0.2.10", "this host does not have that address", "nginx_host_bind_ip"),
    ],
)
def test_a_port_nginx_cannot_get_stops_the_run_before_anything_changes(
    machines: tuple[Path, str], machine: str, address: str, reason: str, setting: str
) -> None:
    work, output = machines
    port = yaml.safe_load((work / "inventory.yml").read_text("utf-8"))["all"]["hosts"][machine][
        "nginx_https_external_port"
    ]
    (message,) = [part for part in re.findall(r'"msg": "([^"]*)"', output) if f"{address}:{port} on this host" in part]
    assert reason in message and setting in message
    assert not (work / machine / "engine").exists()
    assert not (work / machine / "nginx/compose.yml").exists() and not (work / machine / "nginx/config").exists()


def test_check_mode_reports_a_held_port_too(machines: tuple[Path, str]) -> None:
    work, _ = machines
    assert "is held by another program" in (work / "check.txt").read_text(encoding="utf-8")


def cannot_get(wanted: str, own: list[str] = [], others: list[str] = []) -> dict[str, str]:  # noqa: B006
    """Ask the role's program directly; own and others are "address port" as Docker lists them."""

    def entries(texts: list[str]) -> list[dict[str, Any]]:
        return [{"IP": t.split()[0], "PublicPort": int(t.split()[1]), "Type": "tcp"} for t in texts]

    given = json.dumps({"wanted": [wanted], "own": entries(own), "others": entries(others)})
    program = [sys.executable, "-I", str(ROOT / "roles/nginx/files/taken_ports.py"), given]
    return json.loads(subprocess.run(program, capture_output=True, text=True, check=True).stdout)


def test_listeners_on_every_address_count_and_the_own_container_hides_no_stranger() -> None:
    with socket.create_server(("127.0.0.1", 0)) as holder:
        port = holder.getsockname()[1]
        assert cannot_get(f"127.0.0.1:{port}") == {f"127.0.0.1:{port}": "taken"}
        assert cannot_get(f"127.0.0.2:{port}") == {}
        assert cannot_get(f"127.0.0.1:{port}", own=[f"127.0.0.1 {port}"]) == {}
        # Nginx moves from one address to all of them: its own container is in the way only for itself ...
        assert cannot_get(f"0.0.0.0:{port}", own=[f"127.0.0.1 {port}"]) == {}
        # ... but a stranger on another address of the same port still counts.
        assert cannot_get(f"0.0.0.0:{port}", own=[f"127.0.0.3 {port}"]) == {f"0.0.0.0:{port}": "taken"}
    with socket.create_server(("0.0.0.0", 0)) as holder:
        port = holder.getsockname()[1]
        assert cannot_get(f"127.0.0.1:{port}") == {f"127.0.0.1:{port}": "taken"}
        assert cannot_get(f"127.0.0.1:{port}", own=[f"0.0.0.0 {port}"]) == {}
        assert cannot_get(f"127.0.0.1:{port}", others=[f"0.0.0.0 {port}"]) == {f"127.0.0.1:{port}": "taken"}


def test_a_port_that_is_reserved_without_listening_counts() -> None:
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        port = holder.getsockname()[1]
        assert cannot_get(f"127.0.0.1:{port}") == {f"127.0.0.1:{port}": "taken"}
        assert cannot_get(f"127.0.0.1:{port}", own=[f"127.0.0.1 {port}"]) == {}


@pytest.mark.skipif(not socket.has_dualstack_ipv6(), reason="this computer has no IPv6")
def test_an_ipv6_listener_on_every_address_counts_only_when_it_takes_ipv4_too() -> None:
    for both, answer in ((True, "taken"), (False, None)):
        with socket.create_server(("::", 0), family=socket.AF_INET6, dualstack_ipv6=both) as holder:
            wanted = f"127.0.0.1:{holder.getsockname()[1]}"
            assert cannot_get(wanted).get(wanted) == answer
