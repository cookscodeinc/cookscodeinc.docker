# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The whole Guacamole role, state after state, with real Ansible in a scratch folder.

The role's own task files and templates run and write real files. Stand-ins: root (the owner and group lines are left
out, and a step that gives a folder to another user writes that user down), the docker program, which knows the user of
each image, and Docker Compose. The Compose stand-in keeps the containers and the volumes of each project in a file, with
every start, and follows Docker's rules: "up" starts what the Compose file names, "down" removes what the file names, and a container
whose service is no longer in the file stays unless remove_orphans is asked for. With a project name "down" reads no
file and takes what has the project's label. It also succeeds when Docker does not let go of something ("held").
Another project runs on the same machine; every test ends with a look at it.

One run of the role takes seconds, so runs are shared: tests that start with an installed stack get a copy of what one
run wrote (Host.install), and cases that differ only in a setting are several machines of one run (each).
"""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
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
    state["made"] += not before["volumes"]
    services = project["services"]
    ports = [port for service in services.values() for port in service.get("ports", [])]
    duo = "DUO_ENABLED" in services["guacamole"]["environment"]
    state["starts"].append({"services": sorted(services), "ports": ports, "duo": duo})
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
# What cookscodeinc.utils.container_engine does with these settings: nothing without a Compose file on a removal, and
# in a dry run without one it says that a real run starts the stack.
- name: "Look for the file"
  ansible.builtin.stat:
    path: "{{ container_engine_project_src }}/compose.yml"
  register: container_engine_stat
- name: "Stand-in says that a real run starts the stack"
  ansible.builtin.debug:
    msg: "no file yet"
  changed_when: true
  when:
    - container_engine_trigger_condition | bool
    - container_engine_desired_state == 'present' and ansible_check_mode and not container_engine_stat.stat.exists
- name: "Stand-in deploy step"
  ansible.legacy.compose_stand_in:
    project_src: "{{ container_engine_project_src }}"
    state: "{{ container_engine_desired_state }}"
    remove_orphans: "{{ container_engine_remove_orphans | default(false) }}"
  when:
    - container_engine_trigger_condition | bool
    - container_engine_stat.stat.exists or container_engine_desired_state == 'present' and not ansible_check_mode
"""
# Only root can give a folder to somebody else: this makes the folder and writes down whose it would be.
FOLDER = """#!/usr/bin/python
# WANT_JSON
import json, os, sys
args, state = json.load(open(sys.argv[1])), json.load(open(os.environ["DOCKER_STATE"]))
path, name = args["path"], os.path.basename(args["path"])
known = {"path", "state", "owner", "group", "mode"}
if args["state"] != "directory" or {one for one in args if not one.startswith("_ansible")} - known:
    sys.exit("unexpected: " + str(args))
before = state["owners"].get(name, ["0", "0"])
after = [args.get("owner", before[0]), args.get("group", before[1])]
changed = before != after or not os.path.isdir(path)
if not args["_ansible_check_mode"]:
    os.makedirs(path, exist_ok=True)
    os.chmod(path, int(args["mode"], 8))
    state["owners"][name] = after
    json.dump(state, open(os.environ["DOCKER_STATE"], "w"))
print(json.dumps({"changed": changed}))
"""
# Needs nothing but Python itself and starts faster this way (-IS). It writes the state only when it changes it, so
# several machines may look at the same time.
DOCKER = """#!%s -IS
import json, os, sys
state = json.load(open(os.environ["DOCKER_STATE"]))
call = sys.argv[1:]
image = next((part for part in call if part in state["registry"]), None)
if image and image not in state["images"] and call[0] != "pull":
    sys.exit("Unable to find image '" + image + "' locally")
if call[0] == "pull":
    newer = state["images"].get(image) != state["registry"][image]
    state["images"][image] = state["registry"][image]
    json.dump(state, open(os.environ["DOCKER_STATE"], "w"))
    print("Status: " + ("Downloaded newer image" if newer else "Image is up to date"))
elif call[0] == "version":
    print("29.1.3")
elif call[:2] == ["image", "inspect"]:
    print(state["images"][image]["id"])
elif call[:5] == ["run", "--rm", "--entrypoint", "sh", image] and call[5:] == ["-c", "id -u && id -g"]:
    print(*state["images"][image]["user"], sep="\\n")
elif call[:2] == ["volume", "inspect"]:
    if not state["projects"].get(call[-1].removesuffix("_database"), {"volumes": []})["volumes"]:
        sys.exit("Error response from daemon: get " + call[-1] + ": no such volume")
    print("the time of database " + str(state["made"]))
elif call == ["container", "ls", "--quiet", "--no-trunc"]:
    print(*range(len(state["published"]) + len(state["exposed"])), sep="\\n")
elif call[:3] == ["container", "inspect", "--format"]:
    lines = [
        {"project": one, "ports": {"80/tcp": [{"HostIp": address, "HostPort": str(port)}]}}
        for one, address, port in state["published"]
    ]
    lines += [{"project": "", "ports": ports} for ports in state["exposed"]]
    print(*[json.dumps(lines[int(one)]) for one in call[4:]], sep="\\n")
elif call == ["volume", "ls", "--quiet"]:
    for name, project in state["projects"].items():
        print(*[name + "_" + one for one in project["volumes"]], sep="\\n")
    print(*state.get("loose_volumes", []), sep="\\n")
elif call[:3] == ["container", "ls", "--all"] and "--filter" not in call:
    for name, project in state["projects"].items():
        for one in project["running"]:
            print(name + "-" + one + "-1", one, name, sep="\\t")
    print(*state.get("strangers", []), sep="\\n")
elif call[:3] in (["container", "ls", "--all"], ["volume", "ls", "--quiet"]):
    name = call[call.index("--filter") + 1].removeprefix("label=com.docker.compose.project=")
    project = state["projects"].get(name, {"running": [], "volumes": []})
    for one in project["running"] if call[0] == "container" else project["volumes"]:
        print(name + "-" + one + "-1" if call[0] == "container" else name + "_" + one)
elif "/opt/guacamole/bin/initdb.sh" in call:
    print("CREATE TABLE example ();")
elif any("keytool" in part for part in call):
    folder = call[call.index("--volume") + 1].split(":")[0]
    open(folder + "/cacerts", "w").write("the public CAs of " + state["images"][image]["id"])
    state["builds"] += 1
    json.dump(state, open(os.environ["DOCKER_STATE"], "w"))
else:
    sys.exit("unexpected: " + " ".join(call))
"""
# Writes down that cookscodeinc.pkgs.docker_ce ran.
DOCKER_CE = """---
- name: "Stand-in for Docker's own role"
  ansible.builtin.shell: 'echo ran >> "$DOCKER_STATE.docker_ce"'
  changed_when: false
"""
MARKER = ".cookscodeinc-managed"
PROJECT = "cookscodeinc-guacamole"
ROLE = "cookscodeinc.docker.guacamole"
BYSTANDER = {"running": ["guacd", "web"], "volumes": ["database"]}
GUACD, WEB = "guacamole/guacd:1.6.0", "guacamole/guacamole:1.6.0"
# The user and the group that "docker exec CONTAINER id" shows in the official images.
IMAGES = {GUACD: {"id": "one", "user": [1000, 1000]}, WEB: {"id": "one", "user": [1001, 1001]}}
# The module name of a file step that names an owner (the lines that say root are gone when this is looked for).
OTHER_OWNER = r"ansible\.builtin\.file:(?=\n(?: +\w+: .*\n)*? +owner: )"


class Host:
    """A scratch machine with the real roles, a list of Docker's containers, and a folder for Guacamole."""

    def __init__(self, tmp: Path, installed: dict[str, "Host"]) -> None:
        self.tmp, self.base, self.docker_state = tmp, tmp / "opt/guacamole", tmp / "docker.json"
        self.installed = installed
        self.base.parent.mkdir()
        projects = {"another-stack": BYSTANDER}
        nothing = {"projects": projects, "held": [], "builds": 0, "owners": {}, "starts": [], "made": 0}
        nothing |= {"published": [], "exposed": []}
        self.docker_state.write_text(json.dumps({**nothing, "images": IMAGES, "registry": IMAGES}))
        company = tmp / "coll/ansible_collections/cookscodeinc"
        for role in ("nginx", "guacamole"):
            target = company / "docker/roles" / role
            shutil.copytree(ROLES / role, target, ignore=shutil.ignore_patterns("molecule"))
            for path in (target / "tasks").rglob("*.yml"):
                text = re.sub(r'^ +(owner|group): "root"\n', "", path.read_text(encoding="utf-8"), flags=re.MULTILINE)
                text = re.sub(OTHER_OWNER, "ansible.legacy.folder_stand_in:", text)
                text = text.replace("community.docker.docker_compose_v2:", "ansible.legacy.compose_stand_in:")
                path.write_text(text, encoding="utf-8")
        for role, tasks in (("pkgs/roles/docker_ce", DOCKER_CE), ("utils/roles/container_engine", CONTAINER_ENGINE)):
            (company / role / "tasks").mkdir(parents=True)
            (company / role / "tasks/main.yml").write_text(tasks)
        for folder in ("bin", "library"):
            (tmp / folder).mkdir()
        (tmp / "library/compose_stand_in.py").write_text(COMPOSE)
        (tmp / "library/folder_stand_in.py").write_text(FOLDER)
        (tmp / "bin/docker").write_text(DOCKER % sys.executable)
        (tmp / "bin/docker").chmod(0o755)

    def install(self, **settings: Any) -> None:
        """The role ran once with state present and these settings, on another machine: this one gets a copy of it."""
        key = json.dumps(settings, sort_keys=True)
        if key not in self.installed:
            tmp = Path(tempfile.mkdtemp(prefix="installed", dir=self.tmp.parent))
            self.installed[key] = Host(tmp, {})
            self.installed[key].run("present", **settings)
        shutil.copytree(self.installed[key].base, self.base)
        shutil.copy(self.installed[key].docker_state, self.docker_state)

    def run(
        self,
        state: str,
        *arguments: str,
        fails: bool = False,
        each: dict[str, dict[str, Any]] | None = None,
        **settings: Any,
    ) -> str:
        """Run the role once in a state, with more arguments for ansible-playbook; returns Ansible's output.

        each: the machines of the run, with the settings that only one of them has.
        """
        values = {
            "ansible_become": False,
            "ansible_python_interpreter": str(ROLES.parent / "tests/lifecycle/bin/module-python"),
            "docker_state": str(self.docker_state),
            "guacamole_base_dir": str(self.base),
            "guacamole_db_password": "an example password",
            "guacamole_state": state,
            # The looks that depend on this computer are off here; test_guacamole_looks.py switches them on.
            "guacamole_preflight_refuse_other_installations": False,
            "guacamole_preflight_min_free_disk_mb": 0,
            "guacamole_preflight_min_free_memory_mb": 0,
            "guacamole_preflight_registry_timeout": 0,
            "guacamole_preflight_directory_timeout": 0,
            **settings,
        }
        machines = {name: {**values, **own} for name, own in (each or {"localhost": {}}).items()}
        (self.tmp / "machines.yml").write_text(yaml.safe_dump({"all": {"hosts": machines}}))
        environment = {"DOCKER_STATE": "{{ docker_state }}"}
        play = {"hosts": "all", "gather_facts": False, "environment": environment, "roles": [ROLE]}
        (self.tmp / "play.yml").write_text(yaml.safe_dump([play]))
        env = {
            **os.environ,
            "PATH": f"{self.tmp}/bin:{Path(sys.executable).parent}:{os.environ['PATH']}",
            "ANSIBLE_PIPELINING": "1",
            "ANSIBLE_COLLECTIONS_PATH": str(self.tmp / "coll"),
            "ANSIBLE_LIBRARY": str(self.tmp / "library"),
            "ANSIBLE_LOCALHOST_WARNING": "False",
            "ANSIBLE_NOCOLOR": "1",
            "ANSIBLE_NOCOWS": "1",
        }
        result = subprocess.run(
            [
                str(Path(sys.executable).parent / "ansible-playbook"),
                *("-i", "machines.yml", "-c", "local", "play.yml"),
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

    def as_machine(self, **settings: Any) -> dict[str, Any]:
        """This machine as one of several ("each") in a run that another one starts."""
        return {"guacamole_base_dir": str(self.base), "docker_state": str(self.docker_state), **settings}

    def docker(self) -> dict[str, Any]:
        """Docker's state, with Guacamole's own containers and volumes as "running" and "volumes"."""
        state = json.loads(self.docker_state.read_text())
        return {**state, **state["projects"].get(PROJECT, {"running": [], "volumes": []})}

    def docker_runs(self) -> int:
        """How often the role of Docker itself ran on this machine."""
        log = self.docker_state.with_name(self.docker_state.name + ".docker_ce")
        return len(log.read_text().splitlines()) if log.exists() else 0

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
        return files(self.base)

    def site(self) -> list[str]:
        """The proxy's site as nginx reads it: every directive and every bracket, without the comments."""
        text = (self.base / "nginx/guacamole.conf").read_text(encoding="utf-8")
        text = re.sub(r"^ *#.*\n", "", text, flags=re.MULTILINE)
        return [" ".join(part.split()) for part in re.findall(r"[^;{}]+[;{]|}", text)]

    def proxy_uses(self) -> list[str]:
        """The names of the certificate and the key in the proxy's site."""
        return re.findall(r"ssl_certificate(?:_key)? /etc/nginx/ssl/(.+?);", " ".join(self.site()))


def files(folder: Path) -> list[str]:
    """Every file in a folder, and every folder that is empty."""
    found = [path for path in folder.rglob("*") if not path.is_dir() or not any(path.iterdir())]
    return sorted(str(path.relative_to(folder)) for path in found)


def failures(output: str) -> dict[str, str]:
    """What the step that failed said, for each machine."""
    parts = re.split(r"fatal: \[(.+?)\]: FAILED! => ", output)
    said = [json.JSONDecoder().raw_decode(part)[0]["msg"] for part in parts[2::2]]
    return dict(zip(parts[1::2], said, strict=True))


@pytest.fixture(scope="module")
def installed() -> dict[str, Host]:
    """The machines that Host.install copies, by their settings."""
    return {}


@pytest.fixture
def host(tmp_path: Path, installed: dict[str, Host]) -> Iterator[Host]:
    host = Host(tmp_path, installed)
    yield host
    assert host.docker()["projects"]["another-stack"] == BYSTANDER


STACK = ["guacamole", "guacd", "postgres"]
WITH_PROXY = ["guacamole", "guacd", "nginx", "postgres"]
PLAIN = [MARKER, "compose.yml", "initdb.sql"]
SELF_SIGNED = ["ssl/guacamole-self-signed.crt", "ssl/guacamole-self-signed.key"]
SUPPLIED = ["ssl/guacamole.crt", "ssl/guacamole.key"]
PROXY = {"guacamole_proxy_enabled": True, "guacamole_proxy_server_name": "guacamole.example.com"}
DATA = {"guacamole_drive_enabled": True, "guacamole_recording_enabled": True}


def test_the_proxys_site_fits_the_stack_beside_it(host: Host) -> None:
    """No nginx runs here, so every directive is named, with the reason for those that are easily lost."""
    host.install(**PROXY)
    assert host.site() == [
        "server {",
        "listen 443 ssl;",
        "server_name guacamole.example.com;",
        "ssl_certificate /etc/nginx/ssl/guacamole-self-signed.crt;",
        "ssl_certificate_key /etc/nginx/ssl/guacamole-self-signed.key;",
        "ssl_protocols TLSv1.2 TLSv1.3;",
        "location / {",
        "proxy_pass http://guacamole:8080/guacamole/;",
        "proxy_cookie_path ~^/guacamole/? /;",  # Tomcat names the path of a cookie without the slash at the end
        "proxy_buffering off;",  # without these four there is no tunnel
        "proxy_http_version 1.1;",
        "proxy_set_header Upgrade $http_upgrade;",
        "proxy_set_header Connection $http_connection;",
        "proxy_set_header Host $http_host;",
        "proxy_set_header X-Forwarded-For $remote_addr;",  # not a list that the visitor began: Duo's bypass_hosts
        "proxy_set_header X-Forwarded-Proto https;",
        "client_max_body_size 1g;",
        "access_log off;",  # the address of the tunnel contains the session's token
        "}",
        "}",
    ]
    services = yaml.safe_load((host.base / "compose.yml").read_text(encoding="utf-8"))["services"]
    assert services["nginx"]["ports"] == ["127.0.0.1:443:443"]
    assert "./ssl:/etc/nginx/ssl:ro" in services["nginx"]["volumes"]
    assert services["guacamole"]["ports"] == ["127.0.0.1:8080:8080"]
    assert services["guacamole"]["environment"]["REMOTE_IP_VALVE_ENABLED"] == "true"


def test_a_proxy_that_is_switched_off_takes_only_its_own_files_with_it(host: Host) -> None:
    """The container, the site and the pair that the role made go; what somebody else put beside them stays."""
    host.install(**PROXY)
    assert host.docker()["running"] == WITH_PROXY
    assert host.files() == [*PLAIN, "nginx/guacamole.conf", *SELF_SIGNED]
    assert host.proxy_uses() == ["guacamole-self-signed.crt", "guacamole-self-signed.key"]
    (host.base / "nginx/my-site.conf").write_text("server {}")
    self_signed_pair(host.base / "ssl", "my")
    host.run("present")
    assert host.docker()["running"] == STACK
    assert host.files() == [*PLAIN, "nginx/my-site.conf", "ssl/my.crt", "ssl/my.key"]


def test_a_run_without_the_proxy_deletes_nothing_that_it_did_not_make(host: Host) -> None:
    """The proxy was never on. Somebody's own self-signed pair has the names of a supplied one: it is not the role's."""
    host.install()
    for folder in ("nginx", "ssl"):
        (host.base / folder).mkdir()
    (host.base / "nginx/my-site.conf").write_text("server {}")
    self_signed_pair(host.base / "ssl", "guacamole")
    host.run("present", guacamole_proxy_bind_ip="0.0.0.0")  # and the address of a proxy that is off opens nothing
    assert host.files() == [*PLAIN, "nginx/my-site.conf", *SUPPLIED]


def openssl(*arguments: str) -> None:
    subprocess.run(["openssl", *arguments], check=True, capture_output=True)


NEW_KEY = ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes")


def self_signed_pair(folder: Path, name: str) -> dict[str, str]:
    """Somebody's own self-signed certificate, and the settings that name it."""
    crt, key = f"{folder}/{name}.crt", f"{folder}/{name}.key"
    openssl("req", "-x509", *NEW_KEY, "-subj", "/CN=somebody", "-keyout", key, "-out", crt)
    return {"guacamole_proxy_certificate_file": crt, "guacamole_proxy_key_file": key}


def bought_pair(tmp: Path) -> dict[str, str]:
    """A certificate that a certificate authority signed, as somebody buys it, and the settings that name it."""
    self_signed_pair(tmp, "ca")
    authority = ("-CA", f"{tmp}/ca.crt", "-CAkey", f"{tmp}/ca.key", "-CAcreateserial")
    openssl(
        "req", *NEW_KEY, "-subj", "/CN=guacamole.example.com", "-keyout", f"{tmp}/own.key", "-out", f"{tmp}/own.csr"
    )
    openssl("x509", "-req", "-in", f"{tmp}/own.csr", *authority, "-days", "90", "-out", f"{tmp}/own.crt")
    return {"guacamole_proxy_certificate_file": f"{tmp}/own.crt", "guacamole_proxy_key_file": f"{tmp}/own.key"}


def test_a_supplied_pair_stays_when_the_proxy_is_switched_off(host: Host) -> None:
    """Somebody keeps the pair in the proxy's folder, self-signed as the role's own is. It stays, and so does the role's
    copy, which may be the only one on a host: while the two file settings are set and when they are emptied."""
    host.install()
    (host.base / "ssl").mkdir()
    supplied = self_signed_pair(host.base / "ssl", "my")
    key = (host.base / "ssl/my.key").read_text()
    stays = [*PLAIN, *SUPPLIED, "ssl/my.crt", "ssl/my.key"]
    host.run("present", **PROXY, **supplied, guacamole_proxy_client_max_body_size="500m")
    assert host.proxy_uses() == ["guacamole.crt", "guacamole.key"]
    assert "client_max_body_size 500m;" in host.site()
    host.run("present", **supplied)
    assert (host.docker()["running"], host.files()) == (STACK, stays)
    host.run("present", **PROXY)  # emptied while the proxy is on: from now on it uses a pair that the role makes
    assert host.proxy_uses() == ["guacamole-self-signed.crt", "guacamole-self-signed.key"]
    assert (host.base / "ssl/guacamole-self-signed.key").read_text() != key
    host.run("present")
    assert (host.docker()["running"], host.files()) == (STACK, stays)
    assert (host.base / "ssl/my.key").read_text() == (host.base / "ssl/guacamole.key").read_text() == key


def test_absent_keeps_the_proxys_files_and_the_next_run_removes_them(host: Host) -> None:
    """Switched on again with a certificate that was bought, the proxy uses that one. Teardown leaves nothing in the
    role's folder, and the bought files where they were."""
    host.install(**PROXY)
    before = host.files()
    host.run("absent")
    assert (host.docker()["running"], host.docker()["volumes"]) == ([], ["database"])
    assert host.files() == before
    host.run("present")
    assert (host.docker()["running"], host.files()) == (STACK, PLAIN)
    bought, key = bought_pair(host.tmp), (host.tmp / "own.key").read_text()
    host.run("present", **PROXY, **bought)
    assert host.docker()["running"] == WITH_PROXY
    assert host.files() == [*PLAIN, "nginx/guacamole.conf", *SUPPLIED]
    assert host.proxy_uses() == ["guacamole.crt", "guacamole.key"]
    assert (host.base / "ssl/guacamole.key").read_text() == key
    host.run("teardown", **bought)
    assert (host.docker()["running"], host.docker()["volumes"]) == ([], [])
    assert not host.base.exists()
    assert (host.tmp / "own.key").read_text() == key


def test_a_removal_takes_the_proxy_that_an_older_deploy_role_left(host: Host) -> None:
    """A container_engine without container_engine_remove_orphans leaves a switched-off proxy running (README)."""
    orphans = '    remove_orphans: "{{ container_engine_remove_orphans | default(false) }}"\n'
    host.leave_out("container_engine", "main.yml", orphans)
    host.install(**PROXY)
    host.run("present")
    assert host.docker()["running"] == WITH_PROXY
    host.run("absent")
    assert (host.docker()["running"], host.docker()["volumes"]) == ([], ["database"])


def with_data(host: Host) -> list[str]:
    """Everything is installed, and there are a recording and a transferred file; returns what a teardown keeps."""
    host.install(**PROXY, **DATA)
    (host.base / "recordings/session").write_text("a recording")
    (host.base / "drive/file").write_text("a transferred file")
    return [MARKER, "drive/file", "recordings/session"]


def test_teardown_twice_and_then_with_the_data(host: Host) -> None:
    """Recordings stay at the first teardown, a second one changes nothing, and the data can be deleted later."""
    with_data(host)
    (host.base / "drive/file").unlink()
    host.run("teardown")
    assert (host.docker()["running"], host.docker()["volumes"]) == ([], [])
    kept = [MARKER, "recordings/session"]  # nothing was transferred, so the drive folder goes
    assert host.files() == kept
    assert "changed=0" in host.run("teardown")
    assert host.files() == kept
    host.run("teardown", guacamole_teardown_remove_data=True)
    assert not host.base.exists()


def test_an_install_after_a_teardown_uses_the_kept_data_again(host: Host) -> None:
    """And a teardown that is asked to deletes the data at once."""
    kept = with_data(host)
    host.run("teardown")
    assert host.files() == kept
    host.run("present", **DATA)
    assert host.docker()["running"] == STACK
    assert host.files() == sorted([*PLAIN, "drive/file", "recordings/session"])
    assert (host.base / "recordings/session").read_text() == "a recording"
    host.run("teardown", guacamole_teardown_remove_data=True)
    assert not host.base.exists()
    assert (host.docker()["running"], host.docker()["volumes"]) == ([], [])


def test_teardown_keeps_a_folder_it_cannot_look_into(host: Host) -> None:
    """Not readable is not empty: such a folder may hold recordings, so it stays."""
    kept = with_data(host)
    recordings = host.base / "recordings"
    recordings.chmod(0o000)
    try:
        host.run("teardown")
    finally:
        recordings.chmod(0o700)
    assert host.files() == kept
    assert (recordings / "session").read_text() == "a recording"


def test_a_removal_needs_no_compose_file(host: Host) -> None:
    """It was lost and the stack runs: absent removes the containers and nothing else, teardown the volumes too."""
    kept = with_data(host)
    (host.base / "compose.yml").unlink()
    before = host.files()
    host.run("absent")
    assert (host.docker()["running"], host.docker()["volumes"]) == ([], ["database"])
    assert host.files() == before
    (host.base / "initdb.sql").unlink()
    host.change_docker(running=WITH_PROXY)
    host.run("teardown")
    assert (host.docker()["running"], host.docker()["volumes"]) == ([], [])
    assert host.files() == kept


REMOVALS = {"absent": {"guacamole_state": "absent"}, "teardown": {"guacamole_state": "teardown"}}


def test_a_removal_stops_when_the_whole_folder_was_deleted_by_hand(host: Host) -> None:
    """Nothing shows any more that the role made the stack, but it runs: the message says how to go on."""
    host.install()
    shutil.rmtree(host.base)
    said = failures(host.run("present", fails=True, each=REMOVALS))
    containers = f"{PROJECT}-guacamole-1, {PROJECT}-guacd-1, {PROJECT}-postgres-1"
    assert f"of Guacamole: {containers}. This run deleted nothing" in said["absent"]
    assert f"of Guacamole: {containers}, {PROJECT}_database. This run deleted nothing" in said["teardown"]
    advice = "run the role once with guacamole_state present, which writes it again, and then with "
    for state, one in said.items():
        assert "If the stack was installed in another folder, set guacamole_base_dir to it." in one
        assert advice + state in one
    assert host.docker()["running"] == STACK
    host.run("present")
    assert (host.docker()["running"], host.files()) == (STACK, PLAIN)


def test_a_removal_deletes_no_file_while_docker_still_has_something(host: Host) -> None:
    """Docker Compose reports success although a volume or a container stayed: the role does not."""
    host.install(**PROXY, **DATA)
    before = host.files()
    host.change_docker(held=["database", "guacd"])
    container, volume = f"{PROJECT}-guacd-1", f"{PROJECT}_database"
    for state, left in (("absent", container), ("teardown", f"{container}, {volume}")):
        said = failures(host.run(state, fails=True, guacamole_teardown_remove_data=True))["localhost"]
        assert f"Docker still has these containers or volumes of Guacamole: {left}. This run deleted nothing" in said
        assert f"then run it again with guacamole_state {state}." in said
        assert host.files() == before
    host.change_docker(held=[])
    host.run("teardown")
    assert (host.docker()["running"], host.docker()["volumes"]) == ([], [])
    assert not host.base.exists()  # nothing was recorded or transferred: nothing is kept


def test_a_run_in_check_mode_changes_nothing(host: Host) -> None:
    """Also not a run with the proxy switched off, which would remove the proxy and its files, and with file transfer
    and recordings switched on, whose folders need numbers that such a run does not ask the images for."""
    host.install(**PROXY)
    before = host.docker(), host.files()
    host.run("present", "--check", each={"present": DATA, **REMOVALS})
    assert (host.docker(), host.files()) == before


NEED_SOMETHING = (
    "Install the supplied certificate",
    "Install the supplied private key",
    "Keep the proxy private key root-only",
)


def what_changes(output: str) -> set[str]:
    """The steps that changed something, or would in a dry run."""
    steps = re.findall(r"^TASK \[(?:.+ : )?(.+?)\] \*+\n(?:(?!TASK |PLAY ).*\n)*?changed: ", output, flags=re.MULTILINE)
    return set(steps)


@pytest.mark.parametrize("there", [False, True])
def test_a_dry_run_goes_to_its_end_before_the_files_are_there(host: Host, there: bool) -> None:
    """A real run would come through, so --check has to. Nothing is written: no step may need a file or a folder that an
    earlier one would have made. Also when the proxy or the directory's CA is new to a stack that is there."""
    if there:
        host.install()
    before = host.docker(), files(host.tmp / "opt")
    pair = self_signed_pair(host.tmp, "own")
    ca = {"guacamole_ldap_ca_certificate_file": pair["guacamole_proxy_certificate_file"]}
    machines = {
        "plain": {},
        "own-certificate": PROXY,
        "supplied-certificate": {**PROXY, **pair},
        "directory-ca": ca,
        "everything": {**PROXY, **DATA, **ca, "guacamole_admin_password": "made up for this test"},
    }
    said = host.run("present", "--check", each=machines)
    assert (host.docker(), files(host.tmp / "opt")) == before
    changes = what_changes(said)
    assert {*NEED_SOMETHING, "Copy the directory's CA certificate"} <= changes
    assert ("Stand-in deploy step" in changes) is there
    assert ("Stand-in says that a real run starts the stack" in changes) is not there


@pytest.mark.parametrize("step", [*NEED_SOMETHING, "Copy the directory's CA certificate"])
def test_a_dry_run_forgives_only_what_is_missing(host: Host, step: str) -> None:
    """Everything is there, and something else is wrong: folders that nobody can write to, a key that is no file."""
    pair = self_signed_pair(host.tmp, "own")
    settings = {**PROXY, **pair, "guacamole_ldap_ca_certificate_file": pair["guacamole_proxy_certificate_file"]}
    host.run("present", **settings)
    if step == "Install the supplied certificate":
        (host.base / "ssl/guacamole.crt").unlink()
        (host.base / "ssl").chmod(0o500)
    elif step == "Install the supplied private key":
        (host.base / "ssl/guacamole.key").unlink()
        (host.base / "ssl/guacamole.key").mkdir(0o500)
    elif step == "Keep the proxy private key root-only":
        settings = PROXY
        (host.base / "ssl/guacamole-self-signed.key").mkdir()
    else:
        (host.base / "trust/ldap-ca.pem").unlink()
        (host.base / "trust").chmod(0o500)
    output = host.run("present", "--check", fails=True, **settings)
    for folder in ("ssl", "trust"):
        (host.base / folder).chmod(0o700)
    failed = re.findall(r"^TASK \[(?:.+ : )?(.+?)\] \*+\n(?:(?!TASK |PLAY ).*\n)*?fatal: ", output, flags=re.MULTILINE)
    assert failed == [step]


def test_a_dry_run_over_an_installed_stack_says_what_would_change(host: Host) -> None:
    pair = self_signed_pair(host.tmp, "own")
    settings = {**PROXY, **pair, "guacamole_ldap_ca_certificate_file": f"{host.tmp}/own.crt"}
    host.run("present", **settings)
    (host.base / "ssl/guacamole.key").chmod(0o644)
    self_signed_pair(host.tmp, "own")  # renewed under the same names
    wanted = {
        "Install the supplied certificate",
        "Install the supplied private key",
        "Keep the proxy private key root-only",
        "Copy the directory's CA certificate",
        "Stand-in deploy step",
    }
    assert what_changes(host.run("present", "--check", **settings)) == wanted


@pytest.mark.parametrize("without_docker", [False, True])
def test_a_removal_where_nothing_is_left(host: Host, without_docker: bool) -> None:
    """A machine that never had it, or where it is gone already."""
    if without_docker:
        (host.tmp / "bin/docker").unlink()
    with_the_data = {"guacamole_state": "teardown", "guacamole_teardown_remove_data": True}
    assert host.run("present", each={**REMOVALS, "with-the-data": with_the_data}).count("changed=0") == 3
    assert not host.base.exists()


def test_no_run_uses_another_name_for_the_project(host: Host) -> None:
    """ "-e" is stronger than every variable of a role; under another name a removal takes somebody else's stack."""
    host.install()
    before = host.docker(), host.files()
    states = {"present": {}, **REMOVALS}
    said = failures(host.run("present", "-e", "guacamole_compose_project=another-stack", fails=True, each=states))
    assert sorted(said) == sorted(states)
    for one in said.values():
        assert one.startswith("guacamole_compose_project is not a setting")
    assert (host.docker(), host.files()) == before


SPELLINGS = ["opt//guacamole", "opt/./guacamole", "opt/other/../guacamole", "opt/guacamole/", "opt/guacamole/."]


def test_a_folder_that_is_not_plainly_written_is_refused(host: Host) -> None:
    machines = {f"machine{n}": {"guacamole_base_dir": f"{host.tmp}/{one}"} for n, one in enumerate(SPELLINGS)}
    said = failures(host.run("present", fails=True, each=machines))
    assert sorted(said) == sorted(machines)
    for one in said.values():
        assert 'guacamole_base_dir must be an absolute path below a top-level folder, written without "//"' in one
    assert list(host.base.parent.iterdir()) == []


def test_the_data_is_safe_from_every_spelling_without_that_check(host: Host) -> None:
    """The promise of teardown does not hang on the check of the setting alone."""
    host.leave_out(
        "guacamole", "preflight/02_inputs.yml", "      - guacamole_base_dir == guacamole_base_dir | normpath\n"
    )
    kept, machines = with_data(host), {}
    for number, spelling in enumerate(SPELLINGS):
        top = host.tmp / f"machine{number}"
        shutil.copytree(host.base, top / "opt/guacamole")
        (top / "opt/other").mkdir()
        shutil.copy(host.docker_state, top)
        machines[top.name] = {"guacamole_base_dir": f"{top}/{spelling}", "docker_state": f"{top}/docker.json"}
    host.run("teardown", each=machines)
    for name in machines:
        base = host.tmp / name / "opt/guacamole"
        assert files(base) == kept, name
        assert (base / "recordings/session").read_text() == "a recording"
        assert (base / "drive/file").read_text() == "a transferred file"


def test_a_refused_setting_is_named_and_no_value_is_shown(host: Host) -> None:
    passwords = {"empty": "", "none": None, "number": 987654321, "short": "fifteen-letters"}
    machines = {name: {"guacamole_db_password": value} for name, value in passwords.items()}
    machines["duo"] = {
        "guacamole_duo_enabled": True,
        "guacamole_duo": {
            "api_hostname": "api.example.com",
            "client_id": "DIEXAMPLE",
            "redirect_uri": "https://a.example",
        },
        "guacamole_duo_client_secret": "a-client-secret-that-is-too-short",
    }
    output = host.run("present", "-vvv", fails=True, each=machines)
    said = failures(output)
    assert sorted(said) == sorted(machines)
    for name in passwords:
        assert said[name].startswith("guacamole_db_password is missing or too short. Set it to at least 16 characters")
    assert said["duo"].startswith("Duo needs guacamole_duo.api_hostname")
    assert "a guacamole_duo_client_secret of at least 40 characters" in said["duo"]
    for value in ("fifteen-letters", "987654321", "a-client-secret", "an example password"):
        assert value not in output
    assert not host.base.exists()


def newer_images(name: str, guacd: list[int], web: list[int]) -> dict[str, Any]:
    return {GUACD: {"id": name, "user": guacd}, WEB: {"id": name, "user": web}}


def test_what_is_read_from_an_image_comes_from_the_one_that_was_just_pulled(host: Host) -> None:
    """The trust store, and the users that the two folders belong to: newer images may have others."""
    self_signed_pair(host.tmp, "ca")
    settings = {"guacamole_ldap_ca_certificate_file": f"{host.tmp}/ca.crt", "guacamole_pull_images": True, **DATA}
    host.run("present", **settings)
    assert host.docker()["owners"] == {"drive": ["1000", "1000"], "recordings": ["1000", "1001"]}
    two = newer_images("two", guacd=[2000, 2001], web=[3000, 3001])
    host.change_docker(registry=two)
    host.run("present", **settings)
    assert (host.base / "trust/cacerts").read_text() == "the public CAs of two"
    assert (host.base / "trust/image-id").read_text() == "two\n"
    assert host.docker()["builds"] == 2
    assert host.docker()["owners"] == {"drive": ["2000", "2001"], "recordings": ["2000", "3001"]}

    host.change_docker(registry=newer_images("three", guacd=[4000, 4001], web=[5000, 5001]))
    before = host.docker()
    host.run("present", **{**settings, "guacamole_pull_images": False})
    after = {**host.docker(), "starts": before["starts"]}
    assert after == before  # nothing is pulled unless asked for, and the same images keep their store and users


def as_it_is(path: Path) -> tuple[str, int, int]:
    """What is in a file, its mode, and when anything of it last changed, the owner and the mode too."""
    return path.read_text(), path.stat().st_mode, path.stat().st_ctime_ns


def test_an_ordinary_run_corrects_the_owners_and_keeps_what_is_in_the_folders(host: Host) -> None:
    """An installed stack whose two folders belong to the wrong users: guacd could write in neither. In the same run a
    machine whose image cannot be asked: the run stops there before the deploy step and names the image."""
    (host.tmp / "other").mkdir()
    other = Host(host.tmp / "other", host.installed)
    other.install()
    other.change_docker(images={WEB: IMAGES[WEB]})
    untouched = other.docker()
    with_data(host)
    data = [host.base / "drive/file", host.base / "recordings/session"]
    data[0].chmod(0o604)
    before = [as_it_is(path) for path in data]
    host.change_docker(owners={"drive": ["1001", "1001"], "recordings": ["1001", "1000"]})
    machines = {"wrong-owners": host.as_machine(**DATA), "no-image": other.as_machine(**DATA)}
    output = host.run("present", fails=True, each=machines)
    assert list(failures(output)) == ["no-image"]
    assert f"Unable to find image '{GUACD}' locally" in output
    assert other.docker() == untouched
    assert host.docker()["owners"] == {"drive": ["1000", "1000"], "recordings": ["1000", "1001"]}
    modes = [stat.S_IMODE((host.base / name).stat().st_mode) for name in ("drive", "recordings")]
    assert modes == [0o750, 0o2750]
    assert [as_it_is(path) for path in data] == before
