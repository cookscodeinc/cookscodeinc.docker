# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The forgejo role's guest_relay entry point: its guard helper, its units and its tasks, checked without a host."""

import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import jinja2
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/forgejo"
SPEC = importlib.util.spec_from_file_location("guest_relay_guard", ROLE / "files/guest_relay_guard.py")
assert SPEC and SPEC.loader
GUARD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GUARD)

RELAY = {
    "name": "mcp_test",
    "bridge": "virbr-mcptest",
    "guard_table": "example_guard_virbr_mcptest",
    "listen_address": "192.168.100.33",
    "client": "192.168.100.34/32",
    "port": 13300,
}
ARGS = [
    "mcp_test",
    "example_guard_virbr_mcptest",
    "virbr-mcptest",
    "192.168.100.33",
    "192.168.100.34",
    "13300",
]
DROPS = 'iifname "virbr-mcptest" drop\noifname "virbr-mcptest" drop\n'


class Nft:
    """A stand-in for nft: it holds the tagged rules and records every change."""

    def __init__(self, listed: str = DROPS, rules: list[dict[str, Any]] | None = None) -> None:
        self.listed = listed
        self.rules = rules or []
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *args: str) -> str:
        self.calls.append(args)
        if args[:2] == ("nft", "-j"):
            return json.dumps({"nftables": [{"rule": rule} for rule in self.rules]})
        if args[:2] == ("nft", "list"):
            return self.listed
        if args[:3] == ("nft", "insert", "rule"):
            self.rules.append({"chain": args[5], "comment": args[-1].strip('"'), "handle": 100 + len(self.rules)})
            return ""
        if args[:3] == ("nft", "delete", "rule"):
            self.rules = [rule for rule in self.rules if str(rule["handle"]) != args[-1]]
            return ""
        raise AssertionError(args)


def test_the_guard_adds_exactly_two_tagged_rules_and_nothing_on_a_repeat(monkeypatch: pytest.MonkeyPatch) -> None:
    nft = Nft()
    monkeypatch.setattr(GUARD, "run", nft)
    first = GUARD.main([*ARGS, "apply"])
    assert first == {"changed": True, "rules": ["input", "output"]}
    inserts = [call for call in nft.calls if call[:3] == ("nft", "insert", "rule")]
    assert len(inserts) == 2
    request = " ".join(inserts[0])
    assert 'iifname "virbr-mcptest" ip saddr 192.168.100.34 ip daddr 192.168.100.33 tcp dport 13300' in request
    assert request.endswith('comment "guest-relay-mcp_test-request"')
    assert " ".join(inserts[1]).endswith('comment "guest-relay-mcp_test-reply"')
    assert GUARD.main([*ARGS, "apply"])["changed"] is False


def test_the_guard_removes_only_its_own_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    other = {"chain": "input", "comment": "egress-proxy-mcp_test-request", "handle": 7}
    nft = Nft(rules=[other])
    monkeypatch.setattr(GUARD, "run", nft)
    GUARD.main([*ARGS, "apply"])
    assert GUARD.main([*ARGS, "remove"]) == {"changed": True, "rules": []}
    assert nft.rules == [other]


def test_the_guard_refuses_a_table_without_the_bridge_drop_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(GUARD, "run", Nft(listed=""))
    with pytest.raises(ValueError, match="drop rule"):
        GUARD.main([*ARGS, "apply"])


@pytest.mark.parametrize(
    ("position", "value"),
    [(0, "Bad Name"), (1, "inet filter"), (2, "eth0"), (3, "not-an-address"), (4, "192.168.100.0/24"), (5, "80")],
)
def test_the_guard_checks_every_argument(monkeypatch: pytest.MonkeyPatch, position: int, value: str) -> None:
    monkeypatch.setattr(GUARD, "run", Nft())
    args = [*ARGS, "apply"]
    args[position] = value
    with pytest.raises(ValueError):
        GUARD.main(args)


# The unit of a relay to the loopback front, as it was before another upstream was possible: SHA-256 of the whole file.
AS_BEFORE = "859611f75d9af5ddcabfb25329e8e3adb2f1a2cd1da1a50f8bb6fc2a7609c0d0"


def render(name: str, **more: Any) -> str:
    environment = jinja2.Environment(undefined=jinja2.StrictUndefined, autoescape=False)  # noqa: S701 - unit files
    environment.filters["regex_replace"] = lambda value, pattern, replacement: re.sub(pattern, replacement, value)
    values = {
        "ansible_managed": "Ansible managed",
        "forgejo_guest_relay": RELAY,
        "forgejo_guest_relays": [RELAY],
        "forgejo_guest_relay_unit_prefix": "cookscodeinc-forgejo-guest-relay",
        "forgejo_guest_relay_upstream": "127.0.0.1:3300",
        "forgejo_guest_relay_guard_helper": "/opt/cookscodeinc-forgejo-guest-relay/guest_relay_guard.py",
    }
    text = (ROLE / "templates/guest_relay" / name).read_text(encoding="utf-8")
    return environment.from_string(text).render(**(values | more))


def test_the_listener_is_bound_to_the_bridge_and_the_backend_reaches_only_loopback() -> None:
    socket = render("relay.socket.j2")
    assert "ListenStream=192.168.100.33:13300" in socket
    assert "BindToDevice=virbr-mcptest" in socket
    assert "[Install]" not in socket  # started by the role and the boot service, once the bridge exists
    service = render("relay.service.j2")
    assert "ExecStart=/lib/systemd/systemd-socket-proxyd 127.0.0.1:3300" in service
    assert "IPAddressDeny=any" in service
    assert "IPAddressAllow=127.0.0.1/32 192.168.100.34/32" in service
    for line in ("DynamicUser=yes", "NoNewPrivileges=yes", "CapabilityBoundingSet=", "ProtectHome=yes"):
        assert line in service


def test_the_networks_of_a_container_are_allowed_beside_the_loopback_and_only_when_named() -> None:
    line = next(line for line in render("relay.service.j2").splitlines() if line.startswith("IPAddressAllow="))
    assert line == "IPAddressAllow=127.0.0.1/32 192.168.100.34/32"  # as before: an existing relay is not restarted
    named = render("relay.service.j2", __forgejo_guest_relay_subnets=["172.26.0.0/16", "192.168.32.0/20"])
    assert "IPAddressAllow=127.0.0.1/32 192.168.100.34/32 172.26.0.0/16 192.168.32.0/20\n" in named
    assert "systemd-socket-proxyd 127.0.0.1:3300\n" in named


def test_a_relay_to_another_guest_reaches_its_ssh_and_not_the_host() -> None:
    assert hashlib.sha256(render("relay.service.j2").encode()).hexdigest() == AS_BEFORE
    unit = render("relay.service.j2", forgejo_guest_relay_upstream="192.168.100.98:22")
    assert "systemd-socket-proxyd 192.168.100.98:22\n" in unit
    assert "IPAddressAllow=192.168.100.98/32 192.168.100.34/32\n" in unit


def test_the_backend_keeps_its_sandbox() -> None:
    section = render("relay.service.j2").split("[Service]", 1)[1]
    has = {line.split("=", 1)[0] for line in section.splitlines() if "=" in line}
    assert has >= {
        "DynamicUser", "NoNewPrivileges", "ProtectSystem", "ProtectHome", "PrivateTmp", "PrivateDevices",
        "CapabilityBoundingSet", "RestrictAddressFamilies", "IPAddressDeny", "IPAddressAllow", "RestrictSUIDSGID",
    }  # fmt: skip


def test_the_boot_services_re_add_the_rules_and_wait_for_the_bridge() -> None:
    alone = render("guards.service.j2", forgejo_guest_relay_guard_service="")
    assert "Requires=" not in alone and "After=\n" not in alone
    guards = render("guards.service.j2", forgejo_guest_relay_guard_service="example-guards.service")
    assert "After=example-guards.service\nRequires=example-guards.service\n" in guards
    assert guards.count("ExecStart=") == 1
    assert (
        "guest_relay_guard.py mcp_test example_guard_virbr_mcptest virbr-mcptest 192.168.100.33 "
        "192.168.100.34 13300 apply" in guards
    )
    listeners = render("listeners.service.j2")
    assert "After=libvirtd.service" in listeners
    assert "ExecStart=-/bin/sh -c" in listeners  # one missing bridge must not stop the others
    assert "ip -4 -o addr show dev virbr-mcptest" in listeners
    assert "systemctl restart cookscodeinc-forgejo-guest-relay-mcp_test.socket" in listeners
    script = listeners.split("ExecStart=-/bin/sh -c '", 1)[1].rsplit("'", 1)[0]
    assert subprocess.run(["/bin/sh", "-n", "-c", script], check=False).returncode == 0


def test_the_entry_point_is_declared_and_never_touches_the_ci_runners() -> None:
    specs = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text(encoding="utf-8"))["argument_specs"]
    assert "guest_relay" in specs
    options = specs["guest_relay"]["options"]
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text(encoding="utf-8"))
    for name in (
        "forgejo_guest_relay_state",
        "forgejo_guest_relays",
        "forgejo_guest_relay_upstream",
        "forgejo_guest_relay_upstream_container",
        "forgejo_guest_relay_unit_prefix",
        "forgejo_guest_relay_unit_dir",
        "forgejo_guest_relay_guard_helper",
        "forgejo_guest_relay_guard_service",
    ):
        assert name in options and name in defaults, name
    assert defaults["forgejo_guest_relays"] == []
    text = "".join(
        path.read_text(encoding="utf-8")
        for path in [ROLE / "tasks/guest_relay.yml", *sorted((ROLE / "tasks/guest_relay").glob("*.yml"))]
    )
    assert "ci_runner" not in text
    present = yaml.safe_load((ROLE / "tasks/guest_relay/present.yml").read_text(encoding="utf-8"))
    names = [task["name"] for task in present]
    assert names.index("Allow each guest, and only that guest, to reach its relay") < names.index(
        "Start (or restart after a unit change) each relay listener"
    )


# The entry point's present and absent task files run through ansible-playbook for two relay sets that share the
# guard helper, as two callers with their own unit prefixes do. systemctl, ss and systemd-analyze are the stand-ins of
# tests/hostpart; sudo and nft are below. The units and the helper go to a temporary folder. Never skips.
HOSTPART = ROOT / "tests/hostpart/bin"
PLAYBOOK = Path(sys.executable).parent / "ansible-playbook"
if not PLAYBOOK.exists():
    PLAYBOOK = Path(shutil.which("ansible-playbook") or "ansible-playbook")

SUDO = """#!/bin/sh
while [ $# -gt 0 ]; do
  case "$1" in -u|-p) shift 2;; -*) shift;; *) break;; esac
done
exec "$@"
"""
# The nft calls of guest_relay_guard.py; the tagged rules of each table are kept in $FAKE_STATE/nft.json.
FAKE_NFT = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
store = Path(os.environ["FAKE_STATE"]) / "nft.json"
tables = json.loads(store.read_text()) if store.exists() else {}
args = sys.argv[1:]
if args[:4] == ["-j", "list", "table", "inet"]:
    print(json.dumps({"nftables": [{"rule": rule} for rule in tables.get(args[4], [])]}))
elif args[:3] == ["list", "table", "inet"]:
    bridge = "virbr-" + args[3].removeprefix("example_guard_").replace("_", "-")
    print(f'iifname "{bridge}" drop')
    print(f'oifname "{bridge}" drop')
elif args[:3] == ["insert", "rule", "inet"]:
    rules = tables.setdefault(args[3], [])
    handle = 1 + max((rule["handle"] for rule in rules), default=0)
    rules.append({"chain": args[4], "comment": args[-1].strip('"'), "handle": handle})
elif args[:3] == ["delete", "rule", "inet"]:
    tables[args[3]] = [rule for rule in tables[args[3]] if str(rule["handle"]) != args[-1]]
else:
    sys.exit("fake nft does not implement " + " ".join(args))
store.write_text(json.dumps(tables))
"""


# Docker with one container in two networks; the file "address" is its address in the first, empty when it is stopped.
FAKE_DOCKER = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
state = Path(os.environ["FAKE_STATE"])
args = sys.argv[1:]
with (state / "docker-calls").open("a") as log:
    log.write(" ".join(args) + "\\n")
address = state / "address"
if args[0] == "inspect" and args[-1] == "gateway" and address.exists():
    where = address.read_text()
    print(json.dumps({"front": {"IPAddress": where}, "back": {"IPAddress": where and "192.0.2.130"}}))
elif args[:2] == ["network", "inspect"]:
    known = {"front": [{"Subnet": "198.51.100.0/24"}, {"Subnet": "2001:db8::/64"}], "back": [{"Subnet": "192.0.2.128/25"}]}
    print(json.dumps([{"Name": name, "IPAM": {"Config": known[name]}} for name in args[2:]]))
else:
    sys.exit("Error: No such object: " + args[-1])
"""


class Host:
    """A temporary folder that stands for the host: the unit folder, the helper's folder and the stand-ins."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.units = tmp / "units"
        self.helper = tmp / "opt/guest-relay/guest_relay_guard.py"
        self.units.mkdir()
        bindir = tmp / "bin"
        bindir.mkdir()
        for name, text in (("sudo", SUDO), ("nft", FAKE_NFT), ("docker", FAKE_DOCKER)):
            (bindir / name).write_text(text)
            (bindir / name).chmod(0o755)
        (tmp / "state.json").write_text(
            json.dumps(
                {
                    "unit_dir": str(self.units),
                    "units": {},
                    "unit_ports": {
                        f"example-relay-{one}-guest_{one}.socket": f"192.0.2.{host}:13300"
                        for one, host in (("a", 1), ("b", 5))
                    },
                    "listening": [],
                }
            )
        )
        self.env = {
            **os.environ,
            "PATH": f"{bindir}:{HOSTPART}:{os.environ['PATH']}",
            "FAKE_STATE": str(tmp),
            "ANSIBLE_ROLES_PATH": str(ROOT / "roles"),
            "ANSIBLE_BECOME_EXE": str(bindir / "sudo"),
            "ANSIBLE_LOCALHOST_WARNING": "False",
            "ANSIBLE_NOCOLOR": "1",
            "ANSIBLE_PIPELINING": "1",
            "ANSIBLE_NOCOWS": "1",
        }

    def run(self, state: str, one: str, container: str = "", ends: int = 0) -> str:
        """Run tasks/guest_relay/<state>.yml for relay set "a" or "b" and return the output."""
        host = 1 if one == "a" else 5
        variables = {
            "forgejo_guest_relay_unit_prefix": f"example-relay-{one}",
            "forgejo_guest_relay_unit_dir": str(self.units),
            "forgejo_guest_relay_guard_helper": str(self.helper),
            "forgejo_guest_relay_upstream": "127.0.0.1:3300",
            "forgejo_guest_relay_upstream_container": container,
            "forgejo_guest_relays": [
                {
                    "name": f"guest_{one}",
                    "bridge": f"virbr-guest-{one}",
                    "guard_table": f"example_guard_guest_{one}",
                    "listen_address": f"192.0.2.{host}",
                    "client": f"192.0.2.{host + 1}/32",
                    "port": 13300,
                }
            ],
        }
        role = {"name": "forgejo", "tasks_from": f"guest_relay/{state}"}
        play = [{"hosts": "localhost", "gather_facts": False, "tasks": [{"ansible.builtin.include_role": role}]}]
        (self.tmp / "play.yml").write_text(yaml.safe_dump(play))
        python = "ansible_python_interpreter=" + str(HOSTPART / "python-as-root")
        command = [str(PLAYBOOK), "-i", "localhost,", "-c", "local", "-e", python, "-e", json.dumps(variables)]
        result = subprocess.run(
            [*command, str(self.tmp / "play.yml")],
            cwd=self.tmp,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == ends, result.stdout + result.stderr
        return result.stdout

    def installed(self) -> list[str]:
        return sorted(path.name for path in self.units.iterdir())

    def tags(self) -> list[str]:
        tables = json.loads((self.tmp / "nft.json").read_text())
        return sorted(rule["comment"] for rules in tables.values() for rule in rules)

    def boot(self, one: str) -> None:
        """Run what set one's guards.service runs at boot, with the guards loaded without any relay rule."""
        (self.tmp / "nft.json").unlink()
        unit = (self.units / f"example-relay-{one}-guards.service").read_text()
        for line in unit.splitlines():
            if line.startswith("ExecStart="):
                subprocess.run(shlex.split(line.removeprefix("ExecStart=")), env=self.env, check=True)


def units_of(one: str) -> list[str]:
    prefix = f"example-relay-{one}"
    return [
        f"{prefix}-guards.service",
        f"{prefix}-guest_{one}.service",
        f"{prefix}-guest_{one}.socket",
        f"{prefix}-listeners.service",
    ]


def changed(output: str) -> int:
    found = re.search(r"changed=(\d+)", output.split("PLAY RECAP", 1)[1])
    assert found
    return int(found.group(1))


def test_absent_keeps_the_guard_helper_until_the_last_relay_set_goes(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.run("present", "a")
    host.run("present", "b")
    assert host.installed() == sorted([*units_of("a"), *units_of("b")])

    # One set goes: the other keeps its units, its rules and the helper its boot service calls.
    assert changed(host.run("absent", "a")) > 0
    assert host.installed() == units_of("b")
    assert host.helper.is_file()
    assert host.tags() == ["guest-relay-guest_b-reply", "guest-relay-guest_b-request"]
    host.boot("b")
    assert host.tags() == ["guest-relay-guest_b-reply", "guest-relay-guest_b-request"]
    assert changed(host.run("absent", "a")) == 0
    assert host.helper.is_file()

    # The last set goes: the helper and its empty folder go with it, and a repeat changes nothing.
    assert changed(host.run("absent", "b")) > 0
    assert host.installed() == []
    assert not host.helper.parent.exists()
    assert host.helper.parent.parent.is_dir()
    assert changed(host.run("absent", "b")) == 0


def test_absent_leaves_a_helper_folder_that_holds_something_else(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.run("present", "a")
    other = host.helper.parent / "kept.txt"
    other.write_text("not ours")
    host.run("absent", "a")
    assert not host.helper.exists()
    assert other.read_text() == "not ours"


def test_a_container_behind_the_upstream_may_get_a_new_address(tmp_path: Path) -> None:
    host = Host(tmp_path)
    (tmp_path / "address").write_text("198.51.100.6")
    host.run("present", "a", container="gateway")
    unit = host.units / "example-relay-a-guest_a.service"
    allowed = "IPAddressAllow=127.0.0.1/32 192.0.2.2/32 192.0.2.128/25 198.51.100.0/24\n"
    assert allowed in unit.read_text()
    (tmp_path / "address").write_text("198.51.100.77")
    assert "changed=0" in host.run("present", "a", container="gateway")
    # A relay without a container after one with it: nothing is carried over, and Docker is not asked.
    (tmp_path / "docker-calls").unlink()
    host.run("present", "b")
    assert "IPAddressAllow=127.0.0.1/32 192.0.2.6/32\n" in (host.units / "example-relay-b-guest_b.service").read_text()
    assert not (tmp_path / "docker-calls").exists()


@pytest.mark.parametrize("address", [None, ""])
def test_a_container_that_is_not_there_or_stopped_stops_the_run_before_a_change(tmp_path: Path, address: str | None) -> None:
    host = Host(tmp_path)
    if address is not None:
        (tmp_path / "address").write_text(address)
    said = " ".join(host.run("present", "a", container="gateway", ends=2).split())
    assert "The container gateway behind 127.0.0.1:3300 does not run" in said
    assert host.installed() == []


@pytest.mark.parametrize(
    ("upstream", "container", "good"),
    [
        ("127.0.0.1:3300", "", True),
        ("127.0.0.1:3300", "gateway", True),
        ("192.168.100.98:22", "", True),
        ("10.11.12.13:22", "", True),
        ("192.168.100.98:2222", "", False),  # a guest's SSH and nothing else in it
        ("203.0.113.5:22", "", False),  # no way to the internet
        ("0.0.0.0:22", "", False),
        ("192.168.100.98:22", "gateway", False),  # a container is behind the loopback address only
    ],
)
def test_where_a_relay_may_lead(tmp_path: Path, upstream: str, container: str, good: bool) -> None:
    """The first check of tasks/guest_relay.yml, run by Ansible."""
    check = yaml.safe_load((ROLE / "tasks/guest_relay.yml").read_text(encoding="utf-8"))[0]
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text(encoding="utf-8"))
    values = {name: value for name, value in defaults.items() if name.startswith("forgejo_guest_relay")}
    values |= {"forgejo_guest_relays": [RELAY], "forgejo_guest_relay_upstream": upstream}
    values["forgejo_guest_relay_upstream_container"] = container
    play = [{"hosts": "localhost", "gather_facts": False, "vars": values, "tasks": [check]}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play), encoding="utf-8")
    command = [str(PLAYBOOK), "-i", "localhost,", "-c", "local", str(tmp_path / "play.yml")]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    assert done.returncode == (0 if good else 2), done.stdout + done.stderr
