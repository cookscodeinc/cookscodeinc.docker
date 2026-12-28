# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The role's look before an installation names every obstacle at once and changes nothing.

The whole role on the scratch machine of test_guacamole_lifecycle.py, with real listeners, real certificates and a
directory that answers on this computer. That machine has another stack with a guacd in it.
"""

import json
import socket
import ssl
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import test_guacamole_lifecycle as lifecycle
from test_guacamole_lifecycle import (
    MARKER,
    PROJECT,
    ROLE,
    STACK,
    Host,
    failures,
    self_signed_pair,
)

host, installed = lifecycle.host, lifecycle.installed
STRANGER = "old_guacamole\tguacamole/guacamole\t"
REFUSE = {"guacamole_preflight_refuse_other_installations": True}


@contextmanager
def directory(certificate: Path, key: Path) -> Iterator[int]:
    """An LDAPS directory as far as the TLS handshake; gives its port."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, key)
    server = socket.create_server(("127.0.0.1", 0))

    def answer() -> None:
        while server.fileno() >= 0:
            try:
                plain, _ = server.accept()
                context.wrap_socket(plain, server_side=True).close()
            except (
                OSError
            ):  # a client that refuses the certificate, or the end of the test
                continue

    threading.Thread(target=answer, daemon=True).start()
    with server:
        yield server.getsockname()[1]


def free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as probe:
        return probe.getsockname()[1]


def company_login(tmp: Path, port: int, ca: str) -> dict:
    """Logins from a directory on this computer, which the look asks."""
    return {
        "guacamole_port": free_port(),
        "guacamole_auth_type": "ldap",
        "guacamole_ldap": {
            "hostname": "127.0.0.1",
            "port": port,
            "user_base_dn": "dc=example",
        },
        "guacamole_ldap_ca_certificate_file": f"{tmp}/{ca}.crt",
        "guacamole_preflight_directory_timeout": 5,
    }


def test_every_obstacle_is_named_in_one_stop_and_nothing_is_changed(host: Host) -> None:
    for name in ("directory", "other"):
        self_signed_pair(host.tmp, name)
    host.base.mkdir()
    host.change_docker(
        strangers=[STRANGER], loose_volumes=["fork_guacamole_db", f"{PROJECT}_database"]
    )
    before = host.docker()
    with (
        socket.create_server(("127.0.0.1", 0)) as holder,
        directory(host.tmp / "directory.crt", host.tmp / "directory.key") as port,
    ):
        settings = {
            **company_login(host.tmp, port, "other"),
            **REFUSE,
            "guacamole_port": holder.getsockname()[1],
            "guacamole_db_password": "short",
            "guacamole_guacd_image": "127.0.0.1:1/missing",
            "guacamole_db_image": "127.0.0.1:1/database",
            "guacamole_preflight_registry_timeout": 2,
            "guacamole_preflight_min_free_disk_mb": 10**12,
            "guacamole_preflight_min_free_memory_mb": 10**12,
        }
        said = failures(host.run("present", fails=True, **settings))["localhost"]
    for expected in (
        "guacamole_db_password is missing or too short.",
        "Existing directory is not managed by this role.",
        "is held by another program (guacamole_bind_ip and guacamole_port)",
        "the container old_guacamole.",
        "An older Guacamole volume is here: fork_guacamole_db.",
        "the database keeps its old password",
        "did not pass with the CA",
        "registry 127.0.0.1:1 cannot be reached",
        "MiB are free under",
        "MiB of memory are available",
    ):
        assert expected in said, expected
    assert said.endswith("Nothing was changed.")
    assert host.docker() == before
    assert host.docker_runs() == 0
    assert list(host.base.iterdir()) == []


def test_an_installed_stack_is_not_held_up(host: Host) -> None:
    """The directory is away, another Guacamole has appeared and memory is short: the run goes on all the same."""
    self_signed_pair(host.tmp, "directory")
    with directory(host.tmp / "directory.crt", host.tmp / "directory.key") as port:
        settings = company_login(host.tmp, port, "directory")
        host.run("present", **settings)
    assert (host.base / MARKER).read_text().strip() == ROLE
    host.change_docker(strangers=[STRANGER])
    later = {**settings, **REFUSE, "guacamole_preflight_min_free_memory_mb": 10**12}
    host.run("present", "--check", **later)
    host.run("present", **later)
    assert host.docker()["running"] == STACK
    assert json.loads(host.docker_state.read_text())["strangers"] == [STRANGER]


def test_a_directory_that_does_not_answer_stops_a_first_installation(
    host: Host,
) -> None:
    self_signed_pair(host.tmp, "directory")
    settings = company_login(host.tmp, free_port(), "directory")
    said = failures(host.run("present", fails=True, **settings))["localhost"]
    assert "(guacamole_ldap) cannot be reached" in said
    assert not host.base.exists()
    host.run("present", **{**settings, "guacamole_preflight_directory_timeout": 0})
    assert host.docker()["running"] == STACK
