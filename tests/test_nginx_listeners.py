# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""nginx listeners: standard ports, the UniFi inform port, and the loopback listener for the host itself.

One ansible-playbook run applies the real role to several stand-in machines, one per case. Only what cannot run here is
replaced: Docker (the network module and the shared container engine), the Docker package role, root as the owner of
files, and /etc/hosts (each machine has a file of its own).
"""

import getpass
import grp
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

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
    },
    "web": {
        "enabled": True,
        "server_name": "web.example.com 192.0.2.10 *.web.example.com",
        "upstream_host": "web",
        "upstream_port": 8443,
        "upstream_scheme": "https",
        "websocket": True,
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
NETWORK_MODULE = """
from ansible.module_utils.basic import AnsibleModule
module = AnsibleModule({"name": {}, "driver": {}, "state": {}, "config": {"type": "raw"}})
module.exit_json(changed=False, network={"Name": module.params["name"], "IPAM": {"Config": module.params["config"]}})
"""
ENGINE = """
- name: Note what the machine looks like when the container starts or goes
  ansible.builtin.shell: >-
    cp {{ machine }}/hosts {{ machine }}/hosts-seen-by-engine &&
    echo {{ container_engine_desired_state }} >> {{ machine }}/engine
"""


def swap(path: Path, old: str, new: str, times: int | None = None) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text and times in (None, text.count(old)), f"{path.name}: {old!r}"
    path.write_text(text.replace(old, new), encoding="utf-8")


@pytest.fixture(scope="module")
def machines(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    """Run the role once on every machine; returns their folder and what Ansible printed."""
    work = tmp_path_factory.mktemp("nginx")
    base = work / "collections/ansible_collections"
    role = base / "cookscodeinc/docker/roles/nginx"
    shutil.copytree(ROOT / "roles/nginx", role)
    for name in ("00_upstream_sockets.yml", "01_seed.yml", "02_public.yml"):
        swap(role / "tasks/configure" / name, 'owner: "root"', f'owner: "{getpass.getuser()}"')
        swap(role / "tasks/configure" / name, 'group: "root"', f'group: "{grp.getgrgid(os.getgid()).gr_name}"')
    swap(role / "vars/main.yml", '"/etc/hosts"', '"{{ machine }}/hosts"', times=1)
    # The stand-in for Docker's network module is told what Docker would answer.
    swap(
        role / "tasks/configure/01_seed.yml",
        'driver: "bridge"',
        'driver: "bridge"\n    config: "{{ network_config }}"',
        1,
    )
    for path, text in {
        "community/docker/plugins/modules/docker_network.py": NETWORK_MODULE,
        "cookscodeinc/pkgs/roles/docker_ce/tasks/main.yml": "[]\n",
        "cookscodeinc/utils/roles/container_engine/tasks/main.yml": ENGINE,
    }.items():
        (base / path).parent.mkdir(parents=True)
        (base / path).write_text(text, encoding="utf-8")

    hosts = {}
    for name, settings in CASES.items():
        machine = work / name
        (machine / "nginx/certs").mkdir(parents=True)
        for pair in ("server.key", "server.crt"):
            (machine / "nginx/certs" / pair).write_text("stand-in\n", encoding="utf-8")
        (machine / "hosts").write_text(settings.get("hosts_before", HOSTS_FILE), encoding="utf-8")
        hosts[name] = {
            "machine": str(machine),
            "nginx_base_dir": str(machine / "nginx"),
            "nginx_proxy_sites": SITES,
            "network_config": [{"Subnet": "198.51.100.0/24", "Gateway": GATEWAY}],
            **settings,
        }
    common = {
        "ansible_connection": "local",
        "ansible_python_interpreter": sys.executable,
        "ansible_become_exe": str(ROOT / "tests/lifecycle/bin/fake-sudo"),
    }
    (work / "inventory.yml").write_text(yaml.safe_dump({"all": {"hosts": hosts, "vars": common}}), encoding="utf-8")
    play = {"hosts": "all", "gather_facts": False, "roles": ["cookscodeinc.docker.nginx"]}
    (work / "play.yml").write_text(yaml.safe_dump([play]), encoding="utf-8")
    (work / "ansible.cfg").write_text("", encoding="utf-8")
    path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
    playbook = shutil.which("ansible-playbook", path=path)
    assert playbook, "ansible-playbook is not on PATH (install the project venv); this test never skips"
    env = {
        **os.environ,
        "PATH": path,
        "ANSIBLE_CONFIG": str(work / "ansible.cfg"),
        "ANSIBLE_COLLECTIONS_PATH": str(work / "collections"),
        "ANSIBLE_LOCAL_TEMP": str(work / "t"),
        "ANSIBLE_REMOTE_TEMP": str(work / "r"),
        "ANSIBLE_NOCOLOR": "1",
        "ANSIBLE_FORKS": str(len(CASES)),
        "ANSIBLE_PIPELINING": "1",
    }
    result = subprocess.run(
        [playbook, "-i", str(work / "inventory.yml"), str(work / "play.yml")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    (work / "output.txt").write_text(result.stdout + result.stderr, encoding="utf-8")
    recap = dict(re.findall(r"^(\S+)\s+: .*?failed=(\d+)", result.stdout, re.MULTILINE))
    assert set(recap) == set(CASES), (result.stdout + result.stderr)[-3000:]
    return work, result.stdout + result.stderr


def failed(output: str, machine: str) -> str:
    """The one refusal of a machine, as Ansible prints it ('' when the machine passed)."""
    found = re.findall(rf"^fatal: \[{re.escape(machine)}\]: FAILED! => (.*?)(?=^\S)", output, re.MULTILINE | re.DOTALL)
    assert len(found) <= 1
    return " ".join("".join(found).split())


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
    return re.findall(r"^ +((?:allow|deny) \S+);$", block, re.MULTILINE)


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
    assert access(site(work, "standard", 8443, "app.example.com")) == ["allow 192.0.2.0/24", "deny all"]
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
