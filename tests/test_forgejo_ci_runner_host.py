# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""forgejo_ci_runner, host part, run for real against a fake libvirt host (virsh, nft, ss, sysctl, systemctl).

The runtime rehearsal has no libvirt, so the host part (tasks/host/*.yml) never ran before it reached the owner and
two defects went unseen: a size check whose regular expression lost its back-references inside a Jinja string, and a
guard table variable nobody defined. These tests put executables of the same names on PATH (tests/hostpart/bin; they
print libvirt's own formats, for example "CPU(s):         4" and "Max memory:     8388608 KiB") and run the role
through ansible-playbook with the owner's real settings for the guest (4 vCPUs, 8192 MiB, names, UUIDs, units, ports).
Only the network addresses are loopback ones and the unit directory is a temporary directory. cookscodeinc.utils
(libvirt_network, libvirt_guest) is replaced by stand-ins over the same fake host (tests/hostpart/stub_collections).
Never skips.
"""

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
HOSTPART = ROOT / "tests/hostpart"
GUEST = {
    "name": "agent-forgejo-ci-runner",
    "uuid": "0f0f0f0f-1111-4222-8333-444444444444",
    "host_uuid": "0f0f0f0f-5555-4666-8777-888888888888",
    "network_uuid": "0f0f0f0f-9999-4aaa-8bbb-cccccccccccc",
    "bridge": "virbr-forgejoci",
    "mac": "52:54:00:00:00:73",
    "host_address": "127.0.0.65",
    "guest_address": "127.0.0.66",
}
SETTINGS = {  # the owner's group_vars/ai_forgejo_ci_runners.yml, except the addresses and the unit directory
    "forgejo_ci_runner_guest_name": GUEST["name"],
    "forgejo_ci_runner_guest_uuid": GUEST["uuid"],
    "forgejo_ci_runner_host_uuid": GUEST["host_uuid"],
    "forgejo_ci_runner_network_uuid": GUEST["network_uuid"],
    "forgejo_ci_runner_bridge": GUEST["bridge"],
    "forgejo_ci_runner_subnet": "127.0.0.64/28",
    "forgejo_ci_runner_mac": GUEST["mac"],
    "forgejo_ci_runner_host_address": GUEST["host_address"],
    "forgejo_ci_runner_guest_address": GUEST["guest_address"],
    "forgejo_ci_runner_disk_gib": 80,
    "forgejo_ci_runner_vcpus": 4,
    "forgejo_ci_runner_memory_mib": 8192,
    "forgejo_ci_runner_guest_autostart": True,
    "forgejo_ci_runner_boot_timeout": 3,
    "forgejo_ci_runner_relay_unit": "cookscodeinc-forgejo-ci-relay",
    "forgejo_ci_runner_relay_port": 13300,
    "forgejo_ci_runner_relay_upstream": "127.0.0.1:3300",
    "forgejo_ci_runner_proxy_unit": "cookscodeinc-forgejo-ci-package-proxy",
    "forgejo_ci_runner_proxy_port": 3128,
    "forgejo_ci_runner_guard_extra_comments": ["forgejo-ci-package-proxy-request", "forgejo-ci-package-proxy-reply"],
    "forgejo_ci_runner_change_guard": ["runner.capacity"],
}
PROXY_GUARD = """#!/usr/bin/python3
import json, os, sys
flag = os.path.join(os.environ["FAKE_STATE"], "proxy_rule")
changed = not os.path.exists(flag)
open(flag, "w").close()
print(json.dumps({"guest_uuid": sys.argv[1], "host_ip": "HOST", "guest_ip": "GUEST", "port": int(sys.argv[2]),
                  "changed": changed, "pending": 0}))
""".replace("HOST", GUEST["host_address"]).replace("GUEST", GUEST["guest_address"])
PLAYBOOK = """---
- hosts: "all"
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: "cookscodeinc.docker.forgejo"
        tasks_from: "ci_runner"
      vars:
        forgejo_ci_runner_part: "host"
        forgejo_ci_runner_state: "{{ run_state }}"
"""
SSH_GATE = "Require the guest's SSH port"


class Healthy(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"status":"pass"}')

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def forgejo():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Healthy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/api/healthz"
    server.shutdown()


@pytest.fixture(scope="module")
def ssh_port():
    """A listener on the guest address, port 22, when this account may bind it (else the SSH gate is the last task)."""
    listener = socket.socket()
    try:
        listener.bind((GUEST["guest_address"], 22))
    except OSError:
        listener.close()
        yield False
        return
    listener.listen()
    stop = threading.Event()

    def accept():
        listener.settimeout(0.2)
        while not stop.is_set():
            try:
                listener.accept()[0].close()
            except OSError:
                pass

    threading.Thread(target=accept, daemon=True).start()
    yield True
    stop.set()
    listener.close()


class World:
    def __init__(self, tmp_path: Path, health_url: str, ssh: bool):
        self.dir = tmp_path
        self.ssh = ssh
        self.units = tmp_path / "units"
        self.units.mkdir()
        self.state_dir = tmp_path / "state"
        self.state_dir.mkdir()
        self.settings = dict(
            SETTINGS, forgejo_ci_runner_forgejo_health_url=health_url, forgejo_ci_runner_unit_dir=str(self.units)
        )
        proxy = tmp_path / "ci_package_proxy_guard.py"
        proxy.write_text(PROXY_GUARD, encoding="utf-8")
        self.settings["forgejo_ci_runner_proxy_guard"] = str(proxy)
        # The package proxy's unit belongs to the package proxy's role: it is already installed.
        (self.units / "cookscodeinc-forgejo-ci-package-proxy.service").write_text("[Unit]\nDescription=proxy\n")
        self.lock = False
        table = "cookscodeinc_agent_guard_" + GUEST["bridge"].replace("-", "_")
        self.set_state(
            guest={
                "name": GUEST["name"],
                "uuid": GUEST["uuid"],
                "network_uuid": GUEST["network_uuid"],
                "bridge": GUEST["bridge"],
                "mac": GUEST["mac"],
                "host_address": GUEST["host_address"],
                "guest_address": GUEST["guest_address"],
            },
            domstate="running",
            vcpus=4,
            mem_kib=8388608,
            net=True,
            guard=True,
            ipv6_disabled="1",
            netmask_xml=False,
            persistent=True,
            net_autostart=True,
            guest_autostart=True,
            guard_table=table,
            next_handle=10,
            rules=[
                {"chain": chain, "handle": handle, "comment": "", "expr": [{"drop": None}]}
                for chain, handle in (("input", 5), ("output", 6))
            ],
            unit_dir=str(self.units),
            units={},
            listening=[],
            unit_ports={
                "cookscodeinc-forgejo-ci-relay.socket": "127.0.0.65:13300",
                "cookscodeinc-forgejo-ci-package-proxy.service": "127.0.0.65:3128",
            },
        )
        (tmp_path / "inventory.yml").write_text(
            yaml.safe_dump(
                {
                    "all": {
                        "hosts": {
                            "host.example.invalid": {
                                "ansible_connection": "local",
                                "ansible_python_interpreter": str(HOSTPART / "bin/python-as-root"),
                                "ansible_become_exe": str(ROOT / "tests/lifecycle/bin/fake-sudo"),
                            }
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        (tmp_path / "play.yml").write_text(PLAYBOOK, encoding="utf-8")
        collections = tmp_path / "collections/ansible_collections/cookscodeinc"
        collections.mkdir(parents=True)
        (collections / "docker").symlink_to(ROOT)
        (collections / "utils").symlink_to(HOSTPART / "stub_collections/ansible_collections/cookscodeinc/utils")

    def state(self) -> dict:
        return json.loads((self.state_dir / "state.json").read_text(encoding="utf-8"))

    def set_state(self, **values) -> None:
        path = self.state_dir / "state.json"
        current = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        current.update(values)
        path.write_text(json.dumps(current), encoding="utf-8")

    def run(self, run_state="present", extra=None, lock=None):
        settings = dict(self.settings, run_state=run_state, **(extra or {}))
        (self.dir / "vars.json").write_text(json.dumps(settings), encoding="utf-8")
        bin_dirs = [str(HOSTPART / "bin"), str(Path(sys.executable).parent)]
        env = dict(
            os.environ,
            PATH=os.pathsep.join([*bin_dirs, os.environ.get("PATH", "")]),
            FAKE_STATE=str(self.state_dir),
            FAKE_LOCK_HELD="1" if (self.lock if lock is None else lock) else "0",
            ANSIBLE_COLLECTIONS_PATH=str(self.dir / "collections"),
            ANSIBLE_NOCOLOR="1",
            ANSIBLE_PIPELINING="1",
            ANSIBLE_RETRY_FILES_ENABLED="0",
            ANSIBLE_LOCAL_TEMP=str(self.dir / "atmp"),
            ANSIBLE_REMOTE_TEMP=str(self.dir / "rtmp"),
            NO_PROXY="*",
            no_proxy="*",
            LC_ALL="C.UTF-8",
        )
        for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
            env.pop(name, None)
        result = subprocess.run(
            [
                shutil.which("ansible-playbook", path=env["PATH"]),
                "-i",
                str(self.dir / "inventory.yml"),
                str(self.dir / "play.yml"),
                "-e",
                "@" + str(self.dir / "vars.json"),
            ],
            env=env,
            cwd=self.dir,
            capture_output=True,
            text=True,
            check=False,
            timeout=600,
        )
        return Run(result)

    def installed_units(self):
        return sorted(path.name for path in self.units.iterdir() if "relay" in path.name)


class Run:
    def __init__(self, result):
        self.code = result.returncode
        self.out = result.stdout + result.stderr
        found = re.search(r"ok=(\d+)\s+changed=(\d+)\s+unreachable=(\d+)\s+failed=(\d+)", self.out)
        self.recap = (
            dict(zip(("ok", "changed", "unreachable", "failed"), map(int, found.groups()), strict=True))
            if found
            else {}
        )

    def failed_task(self):
        """The task that ended the run (a failed loop item prints "failed:", other tasks "fatal:")."""
        found = list(re.finditer(r"\n(?:fatal|failed): \[", self.out))
        if not found:
            return None
        names = re.findall(r"TASK \[cookscodeinc\.docker\.forgejo : ([^\]]+)\]", self.out[: found[-1].start()])
        return names[-1] if names else None

    def message(self) -> str:
        return self.out.replace("\\n", " ")


def stopped_at(run: Run, task: str) -> None:
    assert run.code == 2 and run.failed_task() == task, run.out[-4000:]


def passed(run: Run, world: World) -> None:
    """The whole host part ran. Without the right to bind port 22 the last gate but one is the SSH wait."""
    if world.ssh:
        assert run.code == 0, run.out[-3000:]
        assert run.recap["failed"] == 0
    else:
        assert run.code == 2 and run.failed_task() == SSH_GATE, run.out[-3000:]


@pytest.fixture
def world(tmp_path, forgejo, ssh_port):
    return World(tmp_path, forgejo, ssh_port)


def test_matching_guest_first_run_then_no_change(world):
    world.lock = True
    first = world.run()
    passed(first, world)
    assert world.installed_units() == ["cookscodeinc-forgejo-ci-relay.service", "cookscodeinc-forgejo-ci-relay.socket"]
    assert first.recap["changed"] > 0
    state = world.state()
    assert {"127.0.0.65:13300", "127.0.0.65:3128"} <= set(state["listening"])
    assert {rule["comment"] for rule in state["rules"]} >= {"forgejo-ci-relay-request", "forgejo-ci-relay-reply"}
    again = world.run(lock=False)  # no lifecycle transaction is needed when nothing changed
    passed(again, world)
    assert again.recap["changed"] == 0, again.out[-3000:]


@pytest.mark.parametrize(
    ("key", "value", "shown"),
    [
        ("vcpus", 2, "has 2 vCPUs and 8388608 KiB of memory; the settings say 4 vCPUs and 8192 MiB"),
        ("mem_kib", 4194304, "has 4 vCPUs and 4194304 KiB of memory; the settings say 4 vCPUs and 8192 MiB"),
    ],
)
def test_a_different_size_stops_before_any_change(world, key, value, shown):
    world.lock = True
    world.set_state(**{key: value})
    run = world.run()
    stopped_at(run, "Require the guest size the runner capacity was planned for")
    assert shown in run.message(), run.out[-3000:]
    assert "Resizing needs the guest stopped" in run.message()
    assert world.installed_units() == []
    assert world.state()["rules"] == [r for r in world.state()["rules"] if not r["comment"]]


def test_size_not_checked_when_settings_leave_it_open(world):
    world.lock = True
    world.set_state(vcpus=2, mem_kib=1048576)
    passed(world.run(extra={"forgejo_ci_runner_vcpus": 0, "forgejo_ci_runner_memory_mib": 0}), world)


def test_another_guest_is_refused(world):
    other = dict(world.state()["guest"], uuid="aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee")
    world.set_state(guest=other)
    run = world.run()
    stopped_at(run, "Refuse a missing, different or busy guest")
    assert "is missing, is not the guest 0f0f0f0f-1111-4222-8333-444444444444" in run.message()
    assert world.installed_units() == []


def test_stopped_guest_is_started_only_inside_the_lifecycle_transaction(world):
    world.set_state(
        domstate="shut off",
        net=False,
        guard=False,
        ipv6_disabled="0",
        persistent=False,
        net_autostart=False,
        guest_autostart=False,
    )
    refused = world.run(lock=False)
    stopped_at(refused, "Stop: the change needs the host lifecycle transaction, or it failed")
    assert "runs only inside the host's libvirt lifecycle transaction" in refused.message()
    assert "the libvirt lifecycle lock is not held" in refused.message()
    assert world.state()["domstate"] == "shut off" and world.installed_units() == []
    started = world.run(lock=True)
    passed(started, world)
    assert world.state()["domstate"] == "running"
    assert world.state()["persistent"] and world.state()["guest_autostart"]


def test_a_network_defined_with_a_netmask_is_accepted(world):
    world.lock = True
    world.set_state(netmask_xml=True)
    passed(world.run(), world)


def test_relay_unit_drift_is_refused_unless_the_change_guard_lists_it(world):
    world.lock = True
    passed(world.run(), world)
    unit = world.units / "cookscodeinc-forgejo-ci-relay.service"
    unit.write_text(unit.read_text(encoding="utf-8") + "# edited by hand\n", encoding="utf-8")
    refused = world.run()
    stopped_at(refused, "Refuse a relay unit change the change guard does not allow")
    assert "differs from these settings" in refused.message() and "Nothing was changed" in refused.message()
    assert unit.read_text(encoding="utf-8").endswith("# edited by hand\n")
    allowed = world.run(extra={"forgejo_ci_runner_change_guard": ["runner.capacity", "relay"]})
    passed(allowed, world)
    assert not unit.read_text(encoding="utf-8").endswith("# edited by hand\n")


def test_absent_removes_the_relay_and_its_rules_and_repeats_without_change(world):
    world.lock = True
    passed(world.run(), world)
    removed = world.run(run_state="absent")
    assert removed.code == 0, removed.out[-3000:]
    assert world.installed_units() == []
    assert not [r for r in world.state()["rules"] if r["comment"].startswith("forgejo-ci-relay")]
    again = world.run(run_state="absent")
    assert again.code == 0 and again.recap["changed"] == 0, again.out[-3000:]


def test_absent_on_a_host_that_never_had_the_relay_changes_nothing(world):
    for _ in range(2):
        run = world.run(run_state="absent")
        assert run.code == 0 and run.recap["changed"] == 0, run.out[-3000:]


def test_a_relay_that_cannot_be_stopped_is_not_removed(world):
    """The words "not found" in a real failure are no sign that the unit is gone."""
    world.lock = True
    passed(world.run(), world)
    before = world.installed_units()
    world.set_state(stop_error="Failed to connect to bus: not found")
    stopped_at(world.run(run_state="absent"), "Stop and disable the relay")
    assert world.installed_units() == before
