# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The real nginx role in a scratch folder, for tests that run it with real Ansible.

Only what cannot run in a test is replaced: Docker (its modules, its command and the shared container engine), the
Docker package role, root as the owner of files, and the step into the container's network. Every machine of the
inventory has a folder of its own, "machine".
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

import yaml

ROOT = Path(__file__).resolve().parents[1]

NETWORK_MODULE = """
from ansible.module_utils.basic import AnsibleModule
module = AnsibleModule(
    {"name": {}, "driver": {}, "state": {}, "config": {"type": "raw"}}, supports_check_mode=True
)
module.exit_json(changed=False, network={"Name": module.params["name"], "IPAM": {"Config": module.params["config"]}})
"""
HOST_INFO_MODULE = """
from ansible.module_utils.basic import AnsibleModule
module = AnsibleModule(
    {"containers": {"type": "bool"}, "containers_filters": {"type": "dict"}, "running": {"type": "list", "elements": "dict"}},
    supports_check_mode=True,
)
label = (module.params["containers_filters"] or {}).get("label")
found = [c for c in module.params["running"] if label is None or label == "com.docker.compose.project.working_dir=" + c["folder"]]
module.exit_json(changed=False, containers=[{"Id": c["Id"], "Ports": c["Ports"]} for c in found])
"""
# Compose looks at its file and at the container; only the real module in check mode would do the same.
COMPOSE_MODULE = """
from pathlib import Path
from ansible.module_utils.basic import AnsibleModule
module = AnsibleModule({"project_src": {}, "state": {}, "recreate": {}}, supports_check_mode=True)
if not module.check_mode or module.params["recreate"] != "auto":
    module.fail_json(msg="the role may only ask here, not act")
now, started = Path(module.params["project_src"], "compose.yml"), Path(module.params["project_src"]).parent / "started-with"
module.exit_json(changed=not started.exists() or started.read_bytes() != now.read_bytes())
"""


def swap(path: Path, old: str, new: str, times: int | None = None) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text and times in (None, text.count(old)), f"{path.name}: {old!r}"
    path.write_text(text.replace(old, new), encoding="utf-8")


def lay_out(work: Path, engine: str, commands: dict[str, str]) -> Path:
    """The role with its stand-ins; engine is the container engine's task file, commands are programs on the PATH."""
    base = work / "collections/ansible_collections"
    role = base / "cookscodeinc/docker/roles/nginx"
    shutil.copytree(ROOT / "roles/nginx", role)
    for path in sorted((role / "tasks").rglob("*.yml")):
        text = path.read_text(encoding="utf-8")
        text = text.replace('owner: "root"', f'owner: "{getpass.getuser()}"')
        text = text.replace(
            'group: "root"', f'group: "{grp.getgrgid(os.getgid()).gr_name}"'
        )
        path.write_text(text, encoding="utf-8")
    swap(role / "vars/main.yml", '"/etc/hosts"', '"{{ machine }}/hosts"', times=1)
    # The stand-in for Docker's network module is told what Docker would answer.
    seed = role / "tasks/configure/01_seed.yml"
    swap(
        seed,
        'driver: "bridge"',
        'driver: "bridge"\n    config: "{{ network_config }}"',
        1,
    )
    listeners = role / "tasks/preflight/03_listeners.yml"
    swap(
        listeners,
        "    containers: true\n",
        '    containers: true\n    running: "{{ running }}"\n',
        2,
    )
    swap(listeners, '"/usr/bin/python3"', '"{{ ask_kernel }}"', 1)
    every_port_is_free = work / "every-port-is-free"
    every_port_is_free.write_text(
        "#!/bin/sh\ncat > /dev/null\necho '{}'\n", encoding="utf-8"
    )
    every_port_is_free.chmod(0o755)
    for name, text in {
        "community/docker/plugins/modules/docker_network.py": NETWORK_MODULE,
        "community/docker/plugins/modules/docker_host_info.py": HOST_INFO_MODULE,
        "community/docker/plugins/modules/docker_compose_v2.py": COMPOSE_MODULE,
        "cookscodeinc/pkgs/roles/docker_ce/tasks/main.yml": "[]\n",
        "cookscodeinc/utils/roles/container_engine/tasks/main.yml": engine,
    }.items():
        (base / name).parent.mkdir(parents=True, exist_ok=True)
        (base / name).write_text(text, encoding="utf-8")
    (work / "bin").mkdir()
    for name, text in commands.items():
        (work / "bin" / name).write_text(text, encoding="utf-8")
        (work / "bin" / name).chmod(0o755)
    play = {
        "hosts": "all",
        "gather_facts": False,
        "roles": ["cookscodeinc.docker.nginx"],
    }
    (work / "play.yml").write_text(yaml.safe_dump([play]), encoding="utf-8")
    (work / "ansible.cfg").write_text("", encoding="utf-8")
    return role


def run_role(
    work: Path,
    hosts: dict[str, dict[str, Any]],
    *options: str,
    inventory_name: str = "inventory.yml",
) -> str:
    """Run the role once on every machine; returns what Ansible printed."""
    common = {
        "ansible_connection": "local",
        "ansible_python_interpreter": str(ROOT / "tests/lifecycle/bin/module-python"),
        "ansible_become_exe": str(ROOT / "tests/lifecycle/bin/fake-sudo"),
        "ask_kernel": str(work / "every-port-is-free"),
        "running": [],
        "network_config": [{"Subnet": "198.51.100.0/24", "Gateway": "198.51.100.1"}],
    }
    inventory = {"all": {"hosts": hosts, "vars": common}}
    (work / inventory_name).write_text(
        yaml.safe_dump(inventory, sort_keys=False), encoding="utf-8"
    )
    path = os.pathsep.join(
        [
            str(work / "bin"),
            str(Path(sys.executable).parent),
            os.environ.get("PATH", ""),
        ]
    )
    playbook = shutil.which("ansible-playbook", path=path)
    assert (
        playbook
    ), "ansible-playbook is not on PATH (install the project venv); this test never skips"
    env = {
        **os.environ,
        "PATH": path,
        "ANSIBLE_CONFIG": str(work / "ansible.cfg"),
        "ANSIBLE_COLLECTIONS_PATH": str(work / "collections"),
        "ANSIBLE_LOCAL_TEMP": str(work / "t"),
        "ANSIBLE_REMOTE_TEMP": str(work / "r"),
        "ANSIBLE_NOCOLOR": "1",
        "ANSIBLE_FORKS": str(min(len(hosts), 8)),
        "ANSIBLE_PIPELINING": "1",
    }
    command = [
        playbook,
        "-i",
        str(work / inventory_name),
        str(work / "play.yml"),
        *options,
    ]
    result = subprocess.run(
        command, env=env, capture_output=True, text=True, check=False
    )
    return result.stdout + result.stderr


def recap(output: str) -> dict[str, dict[str, int]]:
    """Ansible's last lines: machine -> {"ok": 3, "changed": 0, "failed": 0, ...}."""
    lines = re.findall(r"^(\S+)\s+: (ok=.*)$", output, re.MULTILINE)
    return {
        name: {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", counts)}
        for name, counts in lines
    }


def failed(output: str, machine: str) -> str:
    """The one refusal of a machine, as Ansible prints it ('' when the machine passed)."""
    start = rf"^(?:fatal: \[{re.escape(machine)}\]: FAILED!|failed: \[{re.escape(machine)}\] \(item=.*?\)) => "
    found = re.findall(start + r"(.*?)(?=^\S)", output, re.MULTILINE | re.DOTALL)
    assert len(found) <= 1
    return " ".join("".join(found).split())
