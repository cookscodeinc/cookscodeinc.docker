# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The whole Guacamole role, state after state, with real Ansible in a scratch folder.

The role's own task files and templates run and write real files. Stand-ins: root (the owner and group lines are left
out), the docker program, and Docker Compose. The Compose stand-in keeps the containers and the volumes of each project
in a file and follows Docker's rules: "up" starts what the Compose file names, "down" removes what the file names, and a
container whose service is no longer in the file stays unless remove_orphans is asked for. With a project name "down"
reads no file and takes what has the project's label. It also succeeds when Docker does not let go of something
("held"). Another project runs on the same machine; every test ends with a look at it.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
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
check = args["_ansible_check_mode"]
known = ["project_src", "project_name", "check_files_existing", "state", "remove_orphans", "remove_volumes"]
unknown = [name for name in args if name not in known and not name.startswith("_ansible")]
path = args["project_src"] + "/compose.yml"
if unknown or (args.get("check_files_existing", True) and not os.path.exists(path)):
    print(json.dumps({"failed": True, "msg": path + " is not there; unknown: " + str(unknown)}))
    sys.exit(1)
if args.get("project_name"):
    name = args["project_name"]
    project = state["projects"].get(name, {"running": [], "volumes": []})
    project = {"services": project["running"], "volumes": project["volumes"]}
else:
    project = yaml.safe_load(open(path))
    name = project["name"]
before = state["projects"].get(name, {"running": [], "volumes": []})
others = [] if args.get("remove_orphans") else [one for one in before["running"] if one not in project["services"]]
if args["state"] == "present":
    after = {"running": sorted([*project["services"], *others]), "volumes": sorted(project["volumes"])}
else:
    after = {
        "running": [one for one in before["running"] if one in others or one in state["held"]],
        "volumes": [one for one in before["volumes"] if not args.get("remove_volumes") or one in state["held"]],
    }
if not check:
    state["projects"][name] = after
    json.dump(state, open(os.environ["DOCKER_STATE"], "w"))
print(json.dumps({"changed": args["state"] == "present" or before != after}))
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
elif call[:3] in (["container", "ls", "--all"], ["volume", "ls", "--quiet"]):
    name = call[call.index("--filter") + 1].removeprefix("label=com.docker.compose.project=")
    project = state["projects"].get(name, {"running": [], "volumes": []})
    for one in project["running"] if call[0] == "container" else project["volumes"]:
        print(name + "-" + one + "-1" if call[0] == "container" else name + "_" + one)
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
PROJECT = "cookscodeinc-guacamole"
BYSTANDER = {"running": ["guacd", "web"], "volumes": ["database"]}


class Host:
    """A scratch machine with the real roles, a list of Docker's containers, and a folder for Guacamole."""

    def __init__(self, tmp: Path) -> None:
        self.tmp, self.base, self.docker_state = tmp, tmp / "opt/guacamole", tmp / "docker.json"
        self.base.parent.mkdir()
        projects = {"another-stack": BYSTANDER}
        self.docker_state.write_text(
            json.dumps({"projects": projects, "held": [], "image": "one", "registry": "one", "builds": 0})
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

    def run(self, state: str, *arguments: str, fails: bool = False, **settings: Any) -> str:
        """Run the role once in a state, with more arguments for ansible-playbook; returns Ansible's output."""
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
            [
                str(Path(sys.executable).parent / "ansible-playbook"),
                *("-i", "localhost,", "-c", "local", "play.yml"),
                *arguments,
            ],
            cwd=self.tmp,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert (result.returncode != 0) is fails, result.stdout + result.stderr
        return result.stdout

    def docker(self) -> dict[str, Any]:
        """Docker's state, with Guacamole's own containers and volumes as "running" and "volumes"."""
        state = json.loads(self.docker_state.read_text())
        return {**state, **state["projects"].get(PROJECT, {"running": [], "volumes": []})}

    def change_docker(self, running: list[str] | None = None, **values: Any) -> None:
        """Something happens to Docker outside the role."""
        state = json.loads(self.docker_state.read_text())
        if running is not None:
            state["projects"][PROJECT]["running"] = running
        self.docker_state.write_text(json.dumps({**state, **values}))

    def leave_out(self, role: str, tasks: str, line: str) -> None:
        """Take one line out of this machine's copy of a role."""
        (path,) = (self.tmp / "coll/ansible_collections/cookscodeinc").glob(f"*/roles/{role}/tasks/{tasks}")
        text = path.read_text(encoding="utf-8")
        assert text.count(line) == 1, line
        path.write_text(text.replace(line, ""), encoding="utf-8")

    def files(self) -> list[str]:
        return sorted(path.name for path in self.base.iterdir())


@pytest.fixture
def host(tmp_path: Path) -> Iterator[Host]:
    host = Host(tmp_path)
    yield host
    assert host.docker()["projects"]["another-stack"] == BYSTANDER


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
    host.change_docker(running=[*STACK, "nginx"])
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


@pytest.mark.parametrize("lost", [["compose.yml"], ["compose.yml", "initdb.sql"]])
def test_teardown_without_the_compose_file_removes_the_stack_by_its_name(host: Host, lost: list[str]) -> None:
    """The folder was emptied by hand and the containers still run: they go all the same, and the recordings stay."""
    host.run("present", **DATA)
    (host.base / "recordings/session").write_text("a recording")
    for name in lost:
        (host.base / name).unlink()
    host.run("teardown")
    assert (host.docker()["running"], host.docker()["volumes"]) == ([], [])
    assert host.files() == [MARKER, "recordings"]
    assert "changed=0" in host.run("teardown")


def test_teardown_stops_when_the_whole_folder_was_deleted_by_hand(host: Host) -> None:
    """Nothing shows any more that the role made the stack, but it runs: the message says how to go on."""
    host.run("present")
    shutil.rmtree(host.base)
    output = " ".join(host.run("teardown", fails=True).split())
    assert f"{PROJECT}-guacamole-1, {PROJECT}-guacd-1, {PROJECT}-postgres-1, {PROJECT}_database" in output
    assert "run the role once with guacamole_state present" in output
    assert host.docker()["running"] == STACK
    host.run("present")
    host.run("teardown")
    assert (host.docker()["running"], host.docker()["volumes"]) == ([], [])
    assert not host.base.exists()


@pytest.mark.parametrize(("held", "name"), [("database", f"{PROJECT}_database"), ("guacd", f"{PROJECT}-guacd-1")])
def test_teardown_keeps_the_folder_while_docker_still_has_something(host: Host, held: str, name: str) -> None:
    """Docker Compose reports success although a volume or a container stayed: the role does not, and deletes no file."""
    host.run("present", **DATA)
    before = host.files()
    host.change_docker(held=[held])
    output = " ".join(host.run("teardown", fails=True, guacamole_teardown_remove_data=True).split())
    assert f"Docker still has these containers or volumes of Guacamole: {name}." in output
    assert "then run the teardown again" in output
    assert host.files() == before
    host.change_docker(held=[])
    host.run("teardown")
    assert (host.docker()["running"], host.docker()["volumes"]) == ([], [])
    assert not host.base.exists()


def test_teardown_removes_the_proxy_with_an_older_deploy_role_too(host: Host) -> None:
    """A container_engine without container_engine_remove_orphans leaves a switched-off proxy running (README)."""
    orphans = '    remove_orphans: "{{ container_engine_remove_orphans | default(false) }}"\n'
    host.leave_out("container_engine", "main.yml", orphans)
    host.run("present", **PROXY)
    host.run("present")
    host.run("absent")
    assert host.docker()["running"] == ["nginx"]
    host.run("teardown")
    assert (host.docker()["running"], host.docker()["volumes"]) == ([], [])
    assert not host.base.exists()


def test_a_teardown_in_check_mode_changes_nothing(host: Host) -> None:
    host.run("present", **PROXY)
    before = host.files()
    host.run("teardown", "--check")
    assert host.docker()["running"] == ["guacamole", "guacd", "nginx", "postgres"]
    assert host.files() == before


@pytest.mark.parametrize("without_docker", [False, True])
def test_teardown_of_a_machine_that_never_had_it(host: Host, without_docker: bool) -> None:
    if without_docker:
        (host.tmp / "bin/docker").unlink()
    assert "changed=0" in host.run("teardown")
    assert not host.base.exists()


SPELLINGS = ["opt//guacamole", "opt/./guacamole", "opt/other/../guacamole", "opt/guacamole/", "opt/guacamole/."]


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_a_folder_that_is_not_plainly_written_is_refused(host: Host, spelling: str) -> None:
    output = " ".join(host.run("present", fails=True, guacamole_base_dir=f"{host.tmp}/{spelling}").split())
    assert 'guacamole_base_dir must be an absolute path below a top-level folder, written without "//"' in output
    assert list(host.base.parent.iterdir()) == []


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_the_data_is_safe_from_every_spelling_without_that_check(host: Host, spelling: str) -> None:
    """The promise of teardown does not hang on the check of the setting alone."""
    host.leave_out("guacamole", "main.yml", "      - guacamole_base_dir == guacamole_base_dir | normpath\n")
    (host.base.parent / "other").mkdir()
    settings = {**DATA, "guacamole_base_dir": f"{host.tmp}/{spelling}"}
    host.run("present", **settings)
    (host.base / "recordings/session").write_text("a recording")
    (host.base / "drive/file").write_text("a transferred file")
    host.run("teardown", **settings)
    assert host.files() == [MARKER, "drive", "recordings"]
    assert (host.base / "recordings/session").read_text() == "a recording"
    assert (host.base / "drive/file").read_text() == "a transferred file"


@pytest.mark.parametrize("password", ["", None, 987654321, "fifteen-letters"])
def test_the_message_for_the_database_password_names_the_setting(host: Host, password: Any) -> None:
    output = " ".join(host.run("present", "-vvv", fails=True, guacamole_db_password=password).split())
    assert "guacamole_db_password is missing or too short. Set it to at least 16 characters" in output
    assert "fifteen-letters" not in output and "987654321" not in output
    assert not host.base.exists()


def test_a_failed_settings_check_shows_the_rule_and_no_value(host: Host) -> None:
    settings = {
        "guacamole_duo_enabled": True,
        "guacamole_duo": {
            "api_hostname": "api.example.com",
            "client_id": "DIEXAMPLE",
            "redirect_uri": "https://a.example",
        },
        "guacamole_duo_client_secret": "a-client-secret-that-is-too-short",
    }
    output = host.run("present", "-vvv", fails=True, **settings)
    assert "guacamole_duo_client_secret | length >= 40" in output
    assert "Check the Guacamole settings" in output
    assert "a-client-secret" not in output
    assert "an example password" not in output


def openssl(*arguments: str) -> None:
    subprocess.run(["openssl", *arguments], check=True, capture_output=True)


def supplied_pair(tmp: Path) -> dict[str, str]:
    """A certificate that a certificate authority signed, as somebody buys it, and the settings that name it."""
    authority = ("-CA", f"{tmp}/ca.crt", "-CAkey", f"{tmp}/ca.key", "-CAcreateserial")
    key = ("-newkey", "rsa:2048", "-nodes")
    openssl("req", "-x509", *key, "-subj", "/CN=An authority", "-keyout", f"{tmp}/ca.key", "-out", f"{tmp}/ca.crt")
    openssl("req", *key, "-subj", "/CN=guacamole.example.com", "-keyout", f"{tmp}/own.key", "-out", f"{tmp}/own.csr")
    openssl("x509", "-req", "-in", f"{tmp}/own.csr", *authority, "-days", "90", "-out", f"{tmp}/own.crt")
    return {"guacamole_proxy_certificate_file": f"{tmp}/own.crt", "guacamole_proxy_key_file": f"{tmp}/own.key"}


def test_a_proxy_that_is_switched_off_takes_its_key_with_it(host: Host) -> None:
    """absent keeps the files, the next run with the proxy off removes them, and switched on again it gets new ones."""
    host.run("present", **PROXY)
    assert (host.base / "ssl/guacamole.key").exists()
    host.run("absent")
    assert host.files() == [MARKER, "compose.yml", "initdb.sql", "nginx", "ssl"]
    host.run("present", "--check")
    assert (host.base / "ssl/guacamole.key").exists()
    host.run("present")
    assert host.files() == [MARKER, "compose.yml", "initdb.sql"]
    assert host.docker()["running"] == STACK
    host.run("present", **PROXY)
    assert (host.base / "ssl/guacamole.key").exists()


@pytest.mark.parametrize("still_set", [True, False])
def test_a_supplied_certificate_stays_when_the_proxy_is_switched_off(host: Host, still_set: bool) -> None:
    """Also when the two file settings were emptied with it: the role did not make this pair."""
    supplied = supplied_pair(host.tmp)
    host.run("present", **PROXY, **supplied)
    host.run("present", **(supplied if still_set else {}))
    assert host.docker()["running"] == STACK
    assert (host.base / "ssl/guacamole.key").read_text() == (host.tmp / "own.key").read_text()
    assert (host.base / "nginx/guacamole.conf").exists()
    host.run("teardown")
    assert not host.base.exists()
    assert (host.tmp / "own.key").exists()


def test_a_supplied_self_signed_certificate_stays_while_it_is_set(host: Host) -> None:
    supplied = {
        "guacamole_proxy_certificate_file": f"{host.tmp}/ca.crt",
        "guacamole_proxy_key_file": f"{host.tmp}/ca.key",
    }
    supplied_pair(host.tmp)
    host.run("present", **PROXY, **supplied)
    host.run("present", **supplied)
    assert (host.base / "ssl/guacamole.key").read_text() == (host.tmp / "ca.key").read_text()


def test_the_trust_store_comes_from_the_image_that_was_just_pulled(host: Host) -> None:
    (host.tmp / "ca.pem").write_text("a private CA")
    settings = {"guacamole_ldap_ca_certificate_file": f"{host.tmp}/ca.pem", "guacamole_pull_images": True}
    host.run("present", **settings)
    host.change_docker(registry="two")
    host.run("present", **settings)
    assert (host.base / "trust/cacerts").read_text() == "the public CAs of two"
    assert (host.base / "trust/image-id").read_text() == "two\n"
    assert host.docker()["builds"] == 2
    host.run("present", **settings)
    assert host.docker()["builds"] == 2  # the same image: the store stays

    host.change_docker(registry="three")
    host.run("present", **{**settings, "guacamole_pull_images": False})
    assert host.docker()["image"] == "two"  # nothing is pulled unless asked for
