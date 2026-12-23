# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The whole Guacamole role, state after state, with real Ansible in a scratch folder.

The role's own task files and templates run and write real files. Stand-ins: root (the owner and group lines are left
out), the docker program, and Docker Compose. The Compose stand-in keeps the running containers and the volumes in a
file and follows Docker's rules: "up" starts what the Compose file names, "down" removes what the file names, and a
container whose service is no longer in the file stays unless remove_orphans is asked for.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROLES = Path(__file__).resolve().parents[1] / "roles"
# "python", not "python3": Ansible then runs it with ansible_python_interpreter, which has PyYAML.
COMPOSE = """#!/usr/bin/python
# WANT_JSON
import json, os, sys
import yaml
args, state = json.load(open(sys.argv[1])), json.load(open(os.environ["DOCKER_STATE"]))
path = args["project_src"] + "/compose.yml"
if not os.path.exists(path):
    print(json.dumps({"failed": True, "msg": path + " is not there"}))
    sys.exit(1)
project = yaml.safe_load(open(path))
others = [] if args.get("remove_orphans") else [name for name in state["running"] if name not in project["services"]]
if args["state"] == "present":
    state = {**state, "running": sorted([*project["services"], *others]), "volumes": sorted(project["volumes"])}
else:
    state = {**state, "running": others, "volumes": [] if args.get("remove_volumes") else state["volumes"]}
json.dump(state, open(os.environ["DOCKER_STATE"], "w"))
print(json.dumps({"changed": True}))
"""
CONTAINER_ENGINE = """---
# What cookscodeinc.utils.container_engine does with these settings: nothing without a Compose file on a removal.
- name: "Look for the Compose file"
  ansible.builtin.stat:
    path: "{{ container_engine_project_src }}/compose.yml"
  register: container_engine_stand_in_file

- name: "Stand-in deploy step"
  ansible.legacy.compose_stand_in:
    project_src: "{{ container_engine_project_src }}"
    state: "{{ container_engine_desired_state }}"
    remove_orphans: "{{ container_engine_remove_orphans | default(false) }}"
  when:
    - container_engine_trigger_condition | bool
    - container_engine_desired_state == 'present' or container_engine_stand_in_file.stat.exists
"""
DOCKER = """#!%s
import json, os, sys
state = json.load(open(os.environ["DOCKER_STATE"]))
call = sys.argv[1:]
if call[0] == "pull":
    newer = state["image"] != state["registry"]
    state["image"] = state["registry"]
    print("Status: " + ("Downloaded newer image" if newer else "Image is up to date"))
elif call[:2] == ["image", "inspect"]:
    print(state["image"])
elif "/opt/guacamole/bin/initdb.sh" in call:
    print("CREATE TABLE example ();")
elif any("keytool" in part for part in call):
    folder = call[call.index("--volume") + 1].split(":")[0]
    open(folder + "/cacerts", "w").write("the public CAs of " + state["image"])
    state["builds"] += 1
else:
    sys.exit("unexpected: " + " ".join(call))
json.dump(state, open(os.environ["DOCKER_STATE"], "w"))
"""
MARKER = ".cookscodeinc-managed"


class Host:
    """A scratch machine with the real roles, a list of Docker's containers, and a folder for Guacamole."""

    def __init__(self, tmp: Path) -> None:
        self.tmp, self.base, self.docker_state = tmp, tmp / "opt/guacamole", tmp / "docker.json"
        self.base.parent.mkdir()
        self.docker_state.write_text(
            json.dumps({"running": [], "volumes": [], "image": "one", "registry": "one", "builds": 0})
        )
        company = tmp / "coll/ansible_collections/cookscodeinc"
        for role in ("nginx", "guacamole"):
            target = company / "docker/roles" / role
            shutil.copytree(ROLES / role, target, ignore=shutil.ignore_patterns("molecule"))
            for path in (target / "tasks").rglob("*.yml"):
                text = re.sub(r"^ +(owner|group): .*\n", "", path.read_text(encoding="utf-8"), flags=re.MULTILINE)
                text = text.replace("community.docker.docker_compose_v2:", "ansible.legacy.compose_stand_in:")
                path.write_text(text, encoding="utf-8")
        for role, tasks in (("pkgs/roles/docker_ce", "---\n[]\n"), ("utils/roles/container_engine", CONTAINER_ENGINE)):
            (company / role / "tasks").mkdir(parents=True)
            (company / role / "tasks/main.yml").write_text(tasks)
        for folder in ("bin", "library"):
            (tmp / folder).mkdir()
        (tmp / "library/compose_stand_in.py").write_text(COMPOSE)
        (tmp / "bin/docker").write_text(DOCKER % sys.executable)
        (tmp / "bin/docker").chmod(0o755)

    def run(self, state: str, *, fails: bool = False, **settings: Any) -> str:
        """Run the role once in a state; returns Ansible's output."""
        values = {
            "ansible_become": False,
            "ansible_python_interpreter": sys.executable,
            "guacamole_base_dir": str(self.base),
            "guacamole_db_password": "an example password",
            "guacamole_state": state,
            **settings,
        }
        play = [
            {"hosts": "localhost", "gather_facts": False, "vars": values, "roles": ["cookscodeinc.docker.guacamole"]}
        ]
        (self.tmp / "play.yml").write_text(yaml.safe_dump(play))
        env = {
            **os.environ,
            "PATH": f"{self.tmp}/bin:{os.environ['PATH']}",
            "ANSIBLE_COLLECTIONS_PATH": str(self.tmp / "coll"),
            "ANSIBLE_LIBRARY": str(self.tmp / "library"),
            "ANSIBLE_LOCALHOST_WARNING": "False",
            "ANSIBLE_NOCOLOR": "1",
            "ANSIBLE_NOCOWS": "1",
            "DOCKER_STATE": str(self.docker_state),
        }
        result = subprocess.run(
            [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", "-c", "local", "play.yml"],
            cwd=self.tmp,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert (result.returncode != 0) is fails, result.stdout + result.stderr
        return result.stdout

    def docker(self) -> dict[str, Any]:
        return json.loads(self.docker_state.read_text())

    def files(self) -> list[str]:
        return sorted(path.name for path in self.base.iterdir())


@pytest.fixture
def host(tmp_path: Path) -> Host:
    return Host(tmp_path)


STACK = ["guacamole", "guacd", "postgres"]
PROXY = {"guacamole_proxy_enabled": True, "guacamole_proxy_server_name": "guacamole.example.com"}
DATA = {"guacamole_drive_enabled": True, "guacamole_recording_enabled": True}


@pytest.mark.parametrize("removal", ["absent", "teardown"])
def test_a_proxy_that_is_switched_off_stops_and_nothing_is_left_after_a_removal(host: Host, removal: str) -> None:
    host.run("present", **PROXY)
    assert host.docker()["running"] == ["guacamole", "guacd", "nginx", "postgres"]
    host.run("present")
    assert host.docker()["running"] == STACK
    host.run(removal)
    assert host.docker()["running"] == []
    assert host.docker()["volumes"] == (["database"] if removal == "absent" else [])


def test_a_removal_takes_the_proxy_of_an_earlier_release_too(host: Host) -> None:
    """The proxy's container is there although the Compose file does not name it: absent removes it as well."""
    host.run("present")
    host.docker_state.write_text(json.dumps({**host.docker(), "running": [*STACK, "nginx"]}))
    host.run("absent")
    assert host.docker()["running"] == []


def test_teardown_twice_and_then_with_the_data(host: Host) -> None:
    """Recordings stay at the first teardown, a second one changes nothing, and the data can be deleted later."""
    host.run("present", **PROXY, **DATA)
    (host.base / "recordings/session").write_text("a recording")
    host.run("teardown")
    assert (host.docker()["running"], host.docker()["volumes"]) == ([], [])
    assert host.files() == [MARKER, "recordings"]  # nothing was transferred, so the drive folder goes
    assert (host.base / "recordings/session").read_text() == "a recording"

    assert "changed=0" in host.run("teardown")
    assert host.files() == [MARKER, "recordings"]

    host.run("teardown", guacamole_teardown_remove_data=True)
    assert not host.base.exists()
    assert "changed=0" in host.run("teardown", guacamole_teardown_remove_data=True)


def test_an_install_after_a_teardown_uses_the_kept_data_again(host: Host) -> None:
    host.run("present", **DATA)
    (host.base / "drive/file").write_text("a transferred file")
    host.run("teardown")
    assert host.files() == [MARKER, "drive"]
    host.run("present", **DATA)
    assert host.docker()["running"] == STACK
    assert (host.base / "drive/file").read_text() == "a transferred file"


@pytest.mark.parametrize("settings", [{}, DATA])
def test_teardown_removes_the_whole_folder_when_there_is_nothing_to_keep(host: Host, settings: dict[str, Any]) -> None:
    host.run("present", **PROXY, **settings)
    host.run("teardown")
    assert not host.base.exists()
    assert "changed=0" in host.run("teardown")


def test_teardown_keeps_a_folder_it_cannot_look_into(host: Host) -> None:
    """Not readable is not empty: such a folder may hold recordings, so it stays."""
    host.run("present", **DATA)
    recordings = host.base / "recordings"
    (recordings / "session").write_text("a recording")
    recordings.chmod(0o000)
    try:
        host.run("teardown")
    finally:
        recordings.chmod(0o700)
    assert host.files() == [MARKER, "recordings"]
    assert (recordings / "session").read_text() == "a recording"


def test_teardown_deletes_the_data_at_once_when_asked(host: Host) -> None:
    host.run("present", **DATA)
    (host.base / "recordings/session").write_text("a recording")
    host.run("teardown", guacamole_teardown_remove_data=True)
    assert not host.base.exists()
    assert (host.docker()["running"], host.docker()["volumes"]) == ([], [])


def test_teardown_stops_when_only_the_compose_file_was_lost(host: Host) -> None:
    """Without the Compose file the running containers cannot be removed: nothing is deleted, and the message says how
    to go on."""
    host.run("present")
    (host.base / "compose.yml").unlink()
    output = " ".join(host.run("teardown", fails=True).split())
    assert "Run the role once with guacamole_state present" in output
    assert host.docker()["running"] == STACK
    assert host.files() == [MARKER, "initdb.sql"]
    host.run("present")
    host.run("teardown")
    assert host.docker()["running"] == []
    assert not host.base.exists()


def test_the_trust_store_comes_from_the_image_that_was_just_pulled(host: Host) -> None:
    (host.tmp / "ca.pem").write_text("a private CA")
    settings = {"guacamole_ldap_ca_certificate_file": f"{host.tmp}/ca.pem", "guacamole_pull_images": True}
    host.run("present", **settings)
    host.docker_state.write_text(json.dumps({**host.docker(), "registry": "two"}))
    host.run("present", **settings)
    assert (host.base / "trust/cacerts").read_text() == "the public CAs of two"
    assert (host.base / "trust/image-id").read_text() == "two\n"
    assert host.docker()["builds"] == 2
    host.run("present", **settings)
    assert host.docker()["builds"] == 2  # the same image: the store stays

    host.docker_state.write_text(json.dumps({**host.docker(), "registry": "three"}))
    host.run("present", **{**settings, "guacamole_pull_images": False})
    assert host.docker()["image"] == "two"  # nothing is pulled unless asked for
