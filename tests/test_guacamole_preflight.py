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
from test_guacamole_lifecycle import (
    DATA,
    MARKER,
    PLAIN,
    PROJECT,
    PROXY,
    REMOVALS,
    ROLE,
    STACK,
    WITH_PROXY,
    Host,
    failures,
    openssl,
    self_signed_pair,
)

host, installed = lifecycle.host, lifecycle.installed
ADMIN = {"guacamole_admin_password": "made up for this test"}
DUO = {
    "guacamole_duo_enabled": True,
    "guacamole_duo": {
        "api_hostname": "api.example.com",
        "client_id": "DI",
        "redirect_uri": "https://a.example",
    },
    "guacamole_duo_client_secret": "s" * 40,
}
NO_CERTIFICATE = (
    "(guacamole_ldap_ca_certificate_file) holds no certificate. Nothing was changed."
)


def pair_of(certificate: str, key: str) -> dict[str, str]:
    return {
        "guacamole_proxy_certificate_file": certificate,
        "guacamole_proxy_key_file": key,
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
    for name in ("one", "two"):
        self_signed_pair(host.tmp, name)
    openssl(
        "pkey",
        "-in",
        f"{host.tmp}/one.key",
        "-aes256",
        "-passout",
        "pass:made up",
        "-out",
        f"{host.tmp}/locked.key",
    )
    (host.tmp / "empty").write_text("")
    (host.tmp / "page").write_text("<html>Sign in to download</html>")
    wanted: dict[str, tuple[dict[str, Any], str]] = {
        "password": (
            {"guacamole_db_password": "short"},
            "guacamole_db_password is missing or too short.",
        ),
        "folder": ({}, "Existing directory is not managed by this role."),
        "ca": (
            {"guacamole_ldap_ca_certificate_file": "/nowhere/ca.pem"},
            "does not have the file /nowhere/ca.pem (guacamole_ldap_ca_certificate_file). Nothing was changed.",
        ),
        "pair": (
            {**PROXY, **pair_of("/nowhere/a.crt", "/nowhere/a.key")},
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
            {
                **PROXY,
                **ADMIN,
                "guacamole_proxy_bind_ip": "0.0.0.0",
                "guacamole_proxy_port": held,
            },
            f"0.0.0.0:{held} is held by another program (guacamole_proxy_bind_ip and guacamole_proxy_port)",
        ),
        "address": (
            {**PROXY, **ADMIN, "guacamole_proxy_bind_ip": "192.0.2.9"},
            "192.0.2.9:443 is no address of this host (guacamole_proxy_bind_ip and guacamole_proxy_port)",
        ),
        "container": (
            {},
            "127.0.0.1:8080 is held by another program (guacamole_bind_ip and guacamole_port)",
        ),
        "no-name": (
            {**PROXY, "guacamole_proxy_server_name": " "},
            "guacamole_proxy_server_name has to be one name or",
        ),
        "slash": (
            {**PROXY, "guacamole_proxy_server_name": "a/b"},
            "guacamole_proxy_server_name has to be one name or",
        ),
        "long-name": (
            {**PROXY, "guacamole_proxy_server_name": "a" * 65},
            "first one not longer than 64 characters",
        ),
        "colon": (
            {"guacamole_base_dir": f"{host.tmp}/a:b"},
            "without a colon or a slash at the end",
        ),
        "port-0": (
            {"guacamole_port": 0},
            'guacamole_port has to be a port from 1 to 65535; it is "0". Nothing was',
        ),
        "port-70000": (
            {**PROXY, "guacamole_proxy_port": 70000},
            "guacamole_proxy_port has to be a port from 1 to 65535",
        ),
        "host-name": (
            {"guacamole_bind_ip": "localhost", **ADMIN},
            "guacamole_bind_ip has to be an address of this host",
        ),
        "log-size": (
            {"guacamole_log_max_size": "much"},
            "guacamole_log_max_size has to be a size such as 10m",
        ),
        "upload": (
            {**PROXY, "guacamole_proxy_client_max_body_size": "1 GB"},
            "client_max_body_size has to be a size",
        ),
        "days": (
            {**PROXY, "guacamole_proxy_self_signed_days": 0},
            "guacamole_proxy_self_signed_days has to be from 1 to",
        ),
        "many-days": (
            {**PROXY, "guacamole_proxy_self_signed_days": 3000000},
            'guacamole_proxy_self_signed_days has to be from 1 to 2900000; it is "3000000".',
        ),
        "no-image": (
            {"guacamole_docker_image": ""},
            "guacamole_docker_image has to be the name of an image",
        ),
        "no-tag": (
            {"guacamole_docker_tag": ""},
            "guacamole_docker_tag has to be the tag of an image",
        ),
        "no-guacd": (
            {"guacamole_guacd_image": "a guacd"},
            "guacamole_guacd_image has to be the name of an image",
        ),
        "no-db-image": (
            {"guacamole_db_image": ""},
            "guacamole_db_image has to be the name of an image",
        ),
        "no-nginx": (
            {**PROXY, "guacamole_proxy_image": ""},
            "guacamole_proxy_image has to be the name of an image",
        ),
        "no-database": (
            {"guacamole_db_name": ""},
            "guacamole_db_name has to be the name of a database",
        ),
        "no-db-user": (
            {"guacamole_db_user": " "},
            "guacamole_db_user has to be the name of a user of the database",
        ),
        "ldap-port": (
            {
                "guacamole_auth_type": "ldap",
                "guacamole_ldap": {
                    "hostname": "ldap.example.com",
                    "user_base_dn": "dc=example",
                    "port": "ldaps",
                },
            },
            'guacamole_ldap.port has to be a port from 1 to 65535; it is "ldaps".',
        ),
        "no-ipv4": (
            {"guacamole_bind_ip": "999.1.1.1", **ADMIN},
            "guacamole_bind_ip has to be an address of this host",
        ),
        "no-ipv6": (
            {"guacamole_bind_ip": "1::2::3", **ADMIN},
            "guacamole_bind_ip has to be an address of this host",
        ),
        "empty-ca": (
            {"guacamole_ldap_ca_certificate_file": f"{host.tmp}/empty"},
            NO_CERTIFICATE,
        ),
        "key-as-ca": (
            {"guacamole_ldap_ca_certificate_file": f"{host.tmp}/one.key"},
            NO_CERTIFICATE,
        ),
        "web-page-as-ca": (
            {"guacamole_ldap_ca_certificate_file": f"{host.tmp}/page"},
            NO_CERTIFICATE,
        ),
        "other-key": (
            {**PROXY, **pair_of(f"{host.tmp}/one.crt", f"{host.tmp}/two.key")},
            "two.key (guacamole_proxy_key_file) are not a certificate and its key. Nothing was changed.",
        ),
        "locked-key": (
            {**PROXY, **pair_of(f"{host.tmp}/one.crt", f"{host.tmp}/locked.key")},
            "locked.key (guacamole_proxy_key_file) is locked with a password, which nginx cannot give.",
        ),
        "one-port-twice": (
            {**PROXY, "guacamole_proxy_port": 8080},
            "are two ports, or two addresses.",
        ),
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
    said = failures(
        host.run("present", "--forks", str(len(each)), fails=True, each=each)
    )
    assert sorted(said) == sorted(wanted)
    for name, one in hosts.items():
        assert wanted[name][1] in said[name], name
        assert one.docker() == before[name], name
        assert one.docker_runs() == 0, name
        assert one.base.exists() is (name == "folder"), name


def test_a_host_without_openssl_or_docker_is_looked_at_too(
    host: Host, held: int
) -> None:
    """The first run has no Docker, and the port is found all the same; the second has a broken openssl."""
    (host.tmp / "bin/docker").unlink()
    assert (
        "is held by another program"
        in failures(host.run("present", fails=True, guacamole_port=held))["localhost"]
    )
    (host.tmp / "bin/openssl").write_text("#!/bin/sh\nexit 127\n")
    (host.tmp / "bin/openssl").chmod(0o755)
    assert (
        "This host has no openssl"
        in failures(host.run("present", fails=True, **PROXY))["localhost"]
    )
    assert host.docker_runs() == 0
    assert not host.base.exists()


def test_the_checks_hold_in_check_mode(host: Host, held: int) -> None:
    said = failures(host.run("present", "--check", fails=True, guacamole_port=held))[
        "localhost"
    ]
    assert "is held by another program" in said


def test_the_roles_own_stack_is_not_in_its_way(host: Host, held: int) -> None:
    """Its containers listen on the port, on one address or on all of them; a run keeps them or makes them new. After the first
    start the role does not need 127.0.0.1 any more, so a stranger there stops nothing.
    """
    (host.base).mkdir()
    (host.base / MARKER).write_text(f"{ROLE}\n")
    host.change_docker(
        published=[[PROJECT, "127.0.0.1", held], ["another-stack", "127.0.0.1", 9]]
    )
    host.run("present", guacamole_port=held)
    assert (host.docker()["running"], host.files()) == (STACK, PLAIN)
    assert host.docker_runs() == 1

    other = machine(host, "other")
    other.base.mkdir()
    (other.base / MARKER).write_text(f"{ROLE}\n")
    (other.base / "admin-password-set").write_text("the time of database 1\n")
    settings = {
        **ADMIN,
        **DUO,
        "guacamole_bind_ip": "127.0.0.2",
        "guacamole_port": held,
    }
    said = failures(
        host.run(
            "present",
            fails=True,
            each={"other": other.as_machine(**settings, **BROKEN)},
        )
    )
    assert "openssl" not in said["other"] and "another program" not in said["other"]
    assert (
        other.docker_runs() == 1
    )  # it came through the checks, and stopped at an image that is not there


BROKEN = {**DATA, "guacamole_guacd_image": "nowhere/guacd"}


def test_certificates_that_are_links_are_used(host: Host) -> None:
    """As in certbot's live folder. The CA is one in bytes (DER) first and then one as text; Java reads both."""
    (host.tmp / "archive").mkdir()
    (host.tmp / "live").mkdir()
    self_signed_pair(host.tmp / "archive", "one1")
    openssl(
        "x509",
        "-in",
        f"{host.tmp}/archive/one1.crt",
        "-outform",
        "DER",
        "-out",
        f"{host.tmp}/archive/ca1.der",
    )
    for link, target in (
        ("full.pem", "one1.crt"),
        ("key.pem", "one1.key"),
        ("ca.pem", "ca1.der"),
    ):
        (host.tmp / "live" / link).symlink_to(f"../archive/{target}")
    pair = pair_of(f"{host.tmp}/live/full.pem", f"{host.tmp}/live/key.pem")
    for authority in (f"{host.tmp}/live/ca.pem", f"{host.tmp}/live/full.pem"):
        host.run(
            "present", **PROXY, **pair, guacamole_ldap_ca_certificate_file=authority
        )
        assert host.docker()["running"] == WITH_PROXY
    copy = host.base / "ssl/guacamole.crt"
    assert (
        not copy.is_symlink()
        and copy.read_text() == (host.tmp / "archive/one1.crt").read_text()
    )


def test_values_that_docker_reads_are_taken(host: Host) -> None:
    """Every spelling of a size that Docker has, and settings of a proxy that is switched off, which nobody reads."""
    off = {
        "guacamole_proxy_port": 0,
        "guacamole_proxy_bind_ip": "x",
        "guacamole_proxy_image": "",
    }
    each = {
        "short": {
            "guacamole_log_max_size": "10m",
            "guacamole_docker_tag": f"1.6.0@sha256:{'0a' * 32}",
        },
        "long": {"guacamole_log_max_size": "10MB", "guacamole_bind_ip": "::1"},
        "binary": {
            "guacamole_log_max_size": "1.5 GiB",
            "guacamole_db_image": "registry.example.com:5000/a/postgres:16",
        },
        "bytes": {"guacamole_log_max_size": 1000000, **off},
    }
    hosts = {name: machine(host, name) for name in each}
    host.run(
        "present",
        each={name: one.as_machine(**each[name]) for name, one in hosts.items()},
    )
    assert all(
        one.docker()["running"] == ["guacamole", "guacd", "postgres"]
        for one in hosts.values()
    )


def test_a_removal_without_docker_says_what_is_left(host: Host) -> None:
    host.install()
    before = host.docker(), host.files()
    (host.tmp / "bin/docker").write_text(
        "#!/bin/sh\necho 'Cannot connect to the Docker daemon' >&2\nexit 1\n"
    )
    said = failures(host.run("present", fails=True, each=REMOVALS))
    assert sorted(said) == sorted(REMOVALS)
    for one in said.values():
        assert (
            "Docker does not answer on this host (Cannot connect to the Docker daemon)"
            in one
        )
        assert (
            f"Still there: {host.base} with its files" in one
            and "Nothing was changed." in one
        )
    assert (host.docker(), host.files()) == before


def test_a_removal_brings_no_docker(host: Host) -> None:
    host.install()
    before = host.docker_runs()
    for state in REMOVALS:
        host.run(state)
    assert host.docker_runs() == before
    assert (host.docker()["running"], host.docker()["volumes"]) == ([], [])
    (host.tmp / "bin/docker").write_text(
        "#!/bin/sh\nexit 1\n"
    )  # nothing there any more, and no Docker: nothing to say
    host.run("present", each=REMOVALS)


def test_docker_is_no_dependency_of_the_role() -> None:
    """A dependency runs before the first task of a role, so before its checks."""
    text = (Path(lifecycle.ROLES) / "guacamole/meta/main.yml").read_text(
        encoding="utf-8"
    )
    assert "docker_ce" not in text


def test_the_ports_are_read_as_docker_writes_them(host: Host) -> None:
    """A container on two address families, one that exposes a port without publishing it, and one with a UDP port."""
    host.change_docker(
        published=[["another-stack", "::", 8080], ["another-stack", "0.0.0.0", 443]],
        exposed=[
            {"5432/tcp": None},
            {"8080/udp": [{"HostIp": "127.0.0.1", "HostPort": "8080"}]},
            {},
        ],
    )
    said = failures(host.run("present", fails=True, **PROXY))["localhost"]
    assert "127.0.0.1:443 is held by another program" in said
    assert "8080" not in said  # one is IPv6 only, the other UDP
    assert json.loads(host.docker_state.read_text())["starts"] == []
