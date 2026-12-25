# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A Guacamole run that cannot finish stops before it changes anything, Docker included.

The machines are those of test_guacamole_lifecycle.py. The stand-in for cookscodeinc.pkgs.docker_ce writes down that it
ran. The ports are real: the role's program asks this computer's own list of listeners. The containers that hold a port
without a listener, as with Docker's userland proxy off, come from the Docker stand-in ("published").
"""

import json
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import test_guacamole_lifecycle as lifecycle
from test_guacamole_lifecycle import DATA, MARKER, PLAIN, PROJECT, PROXY, REMOVALS, ROLE, STACK, Host, failures

host, installed = lifecycle.host, lifecycle.installed
ADMIN = {"guacamole_admin_password": "made up for this test"}
DUO = {
    "guacamole_duo_enabled": True,
    "guacamole_duo": {"api_hostname": "api.example.com", "client_id": "DI", "redirect_uri": "https://a.example"},
    "guacamole_duo_client_secret": "s" * 40,
}


@pytest.fixture
def held() -> Iterator[int]:
    """A port of 127.0.0.1 that another program listens on."""
    with socket.create_server(("127.0.0.1", 0)) as holder:
        yield holder.getsockname()[1]


def machine(host: Host, name: str) -> Host:
    (host.tmp / name).mkdir()
    return Host(host.tmp / name, host.installed)


def test_every_condition_stops_the_run_before_docker(host: Host, held: int) -> None:
    here = f"127.0.0.1:{held}"
    wanted: dict[str, tuple[dict[str, Any], str]] = {
        "password": ({"guacamole_db_password": "short"}, "guacamole_db_password is missing or too short."),
        "folder": ({}, "Existing directory is not managed by this role."),
        "ca": (
            {"guacamole_ldap_ca_certificate_file": "/nowhere/ca.pem"},
            "does not have the file /nowhere/ca.pem (guacamole_ldap_ca_certificate_file). Nothing was changed.",
        ),
        "pair": (
            {
                **PROXY,
                "guacamole_proxy_certificate_file": "/nowhere/a.crt",
                "guacamole_proxy_key_file": "/nowhere/a.key",
            },
            "the file /nowhere/a.crt (guacamole_proxy_certificate_file), and not the file /nowhere/a.key "
            "(guacamole_proxy_key_file)",
        ),
        "web-port": (
            {"guacamole_port": held},
            f"{here} is held by another program (guacamole_bind_ip and guacamole_port). Nothing was changed.",
        ),
        "proxy-port": (
            {**PROXY, "guacamole_proxy_port": held},
            f"{here} is held by another program (guacamole_proxy_bind_ip and guacamole_proxy_port)",
        ),
        "every-address": (
            {**PROXY, **ADMIN, "guacamole_proxy_bind_ip": "0.0.0.0", "guacamole_proxy_port": held},
            f"0.0.0.0:{held} is held by another program (guacamole_proxy_bind_ip and guacamole_proxy_port)",
        ),
        "address": (
            {**PROXY, **ADMIN, "guacamole_proxy_bind_ip": "192.0.2.9"},
            "192.0.2.9:443 is no address of this host (guacamole_proxy_bind_ip and guacamole_proxy_port)",
        ),
        "container": ({}, "127.0.0.1:8080 is held by another program (guacamole_bind_ip and guacamole_port)"),
        "one-port-twice": ({**PROXY, "guacamole_proxy_port": 8080}, "are two ports, or two addresses."),
        "closed-start": (
            {**ADMIN, **DUO, "guacamole_bind_ip": "127.0.0.2", "guacamole_port": held},
            f"{here} is held by another program (guacamole_bind_ip and guacamole_port)",
        ),
    }
    hosts = {name: machine(host, name) for name in wanted}
    hosts["folder"].base.mkdir()
    hosts["container"].change_docker(published=[["another-stack", "127.0.0.1", 8080]])
    before = {name: one.docker() for name, one in hosts.items()}
    each = {name: one.as_machine(**wanted[name][0]) for name, one in hosts.items()}
    said = failures(host.run("present", "--forks", str(len(each)), fails=True, each=each))
    assert sorted(said) == sorted(wanted)
    for name, one in hosts.items():
        assert wanted[name][1] in said[name], name
        assert one.docker() == before[name], name
        assert one.docker_runs() == 0, name
        assert one.base.exists() is (name == "folder"), name


def test_a_host_without_openssl_or_docker_is_looked_at_too(host: Host, held: int) -> None:
    """The first run has no Docker, and the port is found all the same; the second has a broken openssl."""
    (host.tmp / "bin/docker").unlink()
    assert "is held by another program" in failures(host.run("present", fails=True, guacamole_port=held))["localhost"]
    (host.tmp / "bin/openssl").write_text("#!/bin/sh\nexit 127\n")
    (host.tmp / "bin/openssl").chmod(0o755)
    assert "This host has no openssl" in failures(host.run("present", fails=True, **PROXY))["localhost"]
    assert host.docker_runs() == 0
    assert not host.base.exists()


def test_the_checks_hold_in_check_mode(host: Host, held: int) -> None:
    said = failures(host.run("present", "--check", fails=True, guacamole_port=held))["localhost"]
    assert "is held by another program" in said


def test_the_roles_own_stack_is_not_in_its_way(host: Host, held: int) -> None:
    """Its containers listen on the port, on one address or on all of them; every run makes them new. After the first
    start the role does not need 127.0.0.1 any more, so a stranger there stops nothing."""
    (host.base).mkdir()
    (host.base / MARKER).write_text(f"{ROLE}\n")
    host.change_docker(published=[[PROJECT, "127.0.0.1", held], ["another-stack", "127.0.0.1", 9]])
    host.run("present", guacamole_port=held)
    assert (host.docker()["running"], host.files()) == (STACK, PLAIN)
    assert host.docker_runs() == 1

    other = machine(host, "other")
    other.base.mkdir()
    (other.base / MARKER).write_text(f"{ROLE}\n")
    (other.base / "admin-password-set").write_text("the time of database 1\n")
    settings = {**ADMIN, **DUO, "guacamole_bind_ip": "127.0.0.2", "guacamole_port": held}
    said = failures(host.run("present", fails=True, each={"other": other.as_machine(**settings, **BROKEN)}))
    assert "openssl" not in said["other"] and "another program" not in said["other"]
    assert other.docker_runs() == 1  # it came through the checks, and stopped at an image that is not there


BROKEN = {**DATA, "guacamole_guacd_image": "nowhere/guacd"}


def test_a_removal_brings_no_docker(host: Host) -> None:
    host.install()
    before = host.docker_runs()
    for state in REMOVALS:
        host.run(state)
    assert host.docker_runs() == before
    assert (host.docker()["running"], host.docker()["volumes"]) == ([], [])


def test_docker_is_no_dependency_of_the_role() -> None:
    """A dependency runs before the first task of a role, so before its checks."""
    text = (Path(lifecycle.ROLES) / "guacamole/meta/main.yml").read_text(encoding="utf-8")
    assert "docker_ce" not in text


def test_the_ports_are_read_as_docker_writes_them(host: Host) -> None:
    """A container on two address families, one that exposes a port without publishing it, and one with a UDP port."""
    host.change_docker(
        published=[["another-stack", "::", 8080], ["another-stack", "0.0.0.0", 443]],
        exposed=[{"5432/tcp": None}, {"8080/udp": [{"HostIp": "127.0.0.1", "HostPort": "8080"}]}, {}],
    )
    said = failures(host.run("present", fails=True, **PROXY))["localhost"]
    assert "127.0.0.1:443 is held by another program" in said
    assert "8080" not in said  # one is IPv6 only, the other UDP
    assert json.loads(host.docker_state.read_text())["starts"] == []
