# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The forgejo role's guest_relay entry point: its guard helper, its units and its tasks, checked without a host."""

import importlib.util
import json
import re
import subprocess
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
    "name": "agent_mcp_test",
    "bridge": "virbr-mcptest",
    "guard_table": "cookscodeinc_agent_guard_virbr_mcptest",
    "listen_address": "192.168.100.33",
    "client": "192.168.100.34/32",
    "port": 13300,
}
ARGS = [
    "agent_mcp_test",
    "cookscodeinc_agent_guard_virbr_mcptest",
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
    assert request.endswith('comment "guest-relay-agent_mcp_test-request"')
    assert " ".join(inserts[1]).endswith('comment "guest-relay-agent_mcp_test-reply"')
    assert GUARD.main([*ARGS, "apply"])["changed"] is False


def test_the_guard_removes_only_its_own_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    other = {"chain": "input", "comment": "egress-proxy-agent_mcp_test-request", "handle": 7}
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
    [(0, "Bad Name"), (1, "filter"), (2, "eth0"), (3, "not-an-address"), (4, "192.168.100.0/24"), (5, "80")],
)
def test_the_guard_checks_every_argument(monkeypatch: pytest.MonkeyPatch, position: int, value: str) -> None:
    monkeypatch.setattr(GUARD, "run", Nft())
    args = [*ARGS, "apply"]
    args[position] = value
    with pytest.raises(ValueError):
        GUARD.main(args)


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
    return environment.from_string((ROLE / "templates/guest_relay" / name).read_text(encoding="utf-8")).render(
        **values, **more
    )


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


def test_the_backend_is_as_sandboxed_as_the_ci_relays() -> None:
    def settings(text: str) -> set[str]:
        section = text.split("[Service]", 1)[1]
        return {line.split("=", 1)[0] for line in section.splitlines() if "=" in line}

    ci = (ROLE / "templates/ci_runner/relay.service.j2").read_text(encoding="utf-8")
    assert settings(ci) <= settings(render("relay.service.j2"))


def test_the_boot_services_re_add_the_rules_and_wait_for_the_bridge() -> None:
    guards = render("guards.service.j2")
    assert "After=cookscodeinc-agent-guards.service" in guards
    assert guards.count("ExecStart=") == 1
    assert (
        "guest_relay_guard.py agent_mcp_test cookscodeinc_agent_guard_virbr_mcptest virbr-mcptest 192.168.100.33 "
        "192.168.100.34 13300 apply" in guards
    )
    listeners = render("listeners.service.j2")
    assert "After=libvirtd.service" in listeners
    assert "ExecStart=-/bin/sh -c" in listeners  # one missing bridge must not stop the others
    assert "ip -4 -o addr show dev virbr-mcptest" in listeners
    assert "systemctl restart cookscodeinc-forgejo-guest-relay-agent_mcp_test.socket" in listeners
    script = listeners.split("ExecStart=-/bin/sh -c '", 1)[1].rsplit("'", 1)[0]
    assert subprocess.run(["/bin/sh", "-n", "-c", script], check=False).returncode == 0


def test_the_entry_point_is_declared_and_never_touches_the_ci_relay() -> None:
    specs = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text(encoding="utf-8"))["argument_specs"]
    assert "guest_relay" in specs
    options = specs["guest_relay"]["options"]
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text(encoding="utf-8"))
    for name in (
        "forgejo_guest_relay_state",
        "forgejo_guest_relays",
        "forgejo_guest_relay_upstream",
        "forgejo_guest_relay_unit_prefix",
        "forgejo_guest_relay_unit_dir",
        "forgejo_guest_relay_guard_helper",
    ):
        assert name in options and name in defaults, name
    assert defaults["forgejo_guest_relays"] == []
    text = "".join(
        path.read_text(encoding="utf-8")
        for path in [ROLE / "tasks/guest_relay.yml", *sorted((ROLE / "tasks/guest_relay").glob("*.yml"))]
    )
    assert "ci_runner" not in text.replace("(ci_runner) is separate", "")
    assert "forgejo_ci_runner" not in text
    present = yaml.safe_load((ROLE / "tasks/guest_relay/present.yml").read_text(encoding="utf-8"))
    names = [task["name"] for task in present]
    assert names.index("Allow each guest, and only that guest, to reach its relay") < names.index(
        "Start (or restart after a unit change) each relay listener"
    )
