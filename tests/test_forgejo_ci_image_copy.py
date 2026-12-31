# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The forgejo role's ci_image copy from another CI guest, run with stand-ins: ssh and docker are small scripts over one
directory per guest. Never skips."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/forgejo"
VARS = yaml.safe_load((ROLE / "vars/main.yml").read_text(encoding="utf-8"))


def executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def world(tmp_path: Path) -> Path:
    for name in ("bin", "state"):
        (tmp_path / name).mkdir()
    return tmp_path


def play(world: Path, tasks: list, hosts: dict, extra: dict) -> subprocess.CompletedProcess:
    inventory = {"all": {"hosts": hosts}}
    (world / "inventory.yml").write_text(yaml.safe_dump(inventory), encoding="utf-8")
    (world / "play.yml").write_text(
        yaml.safe_dump([{"hosts": "all", "gather_facts": False, "tasks": tasks}]), encoding="utf-8"
    )
    (world / "vars.json").write_text(json.dumps(extra), encoding="utf-8")
    env = dict(
        os.environ,
        PATH=os.pathsep.join([str(world / "bin"), str(Path(sys.executable).parent), os.environ["PATH"]]),
        FAKE_STATE=str(world / "state"),
        ANSIBLE_NOCOLOR="1",
        ANSIBLE_PIPELINING="1",
        ANSIBLE_LOCAL_TEMP=str(world / "atmp"),
        ANSIBLE_REMOTE_TEMP=str(world / "rtmp"),
        LC_ALL="C.UTF-8",
    )
    argv = [str(Path(sys.executable).parent / "ansible-playbook"), "-i", str(world / "inventory.yml")]
    return subprocess.run(
        [*argv, str(world / "play.yml"), "-e", "@" + str(world / "vars.json")],
        env=env, cwd=world, capture_output=True, text=True, check=False, timeout=300,
    )  # fmt: skip


LOCAL = {
    "ansible_connection": "local",
    "ansible_python_interpreter": str(ROOT / "tests/lifecycle/bin/module-python"),
    "ansible_become_exe": str(ROOT / "tests/lifecycle/bin/fake-sudo"),
}


DOCKER = r"""#!/usr/bin/env python3
import os, pathlib, sys
store = pathlib.Path(os.environ["DOCKER_STORE"])
args = sys.argv[1:]
file = lambda image: store / image.replace("/", "_").replace(":", "@")
if args[:2] == ["image", "ls"]:
    print("\n".join(p.name.replace("_", "/").replace("@", ":") for p in sorted(store.iterdir())))
elif args[:2] == ["image", "inspect"]:
    print(file(args[-1]).read_text())
elif args[0] == "save":
    print(args[1] + "\n" + file(args[1]).read_text())
elif args[0] == "load":
    name, content = sys.stdin.read().rstrip("\n").split("\n", 1)
    file(name).write_text("damaged" if os.environ.get("DAMAGE") else content)
elif args[:2] == ["image", "rm"]:
    file(args[-1]).unlink()
"""
SSH = """#!/bin/sh
# The last argument is the remote command, the one before it the host: run it on that guest's Docker.
for last; do host="$command"; command="$last"; done
shift $(($# - 1))
export DOCKER_STORE="$FAKE_STATE/$host"
eval "$command"
"""


def copy(
    world: Path, damage: bool = False, docker: str = DOCKER, content: str = "content"
) -> subprocess.CompletedProcess:
    executable(world / "bin/docker-any", docker)
    if not (world / "ci_image").exists():
        (world / "ci_image").symlink_to(ROLE / "tasks/ci_image")
    executable(world / "bin/ssh", SSH)
    executable(world / "bin/sudo", '#!/bin/sh\nshift\nexec "$@"\n')
    hosts = {}
    for name in ("ci-1", "ci-2"):
        (world / "state" / name).mkdir(exist_ok=True)
        hosts[name] = LOCAL | {
            "ansible_host": name,
            "ansible_user": "admin",
            "ansible_ssh_private_key_file": "/keys/" + name,
            "ansible_ssh_common_args": "-F /dev/null -o 'UserKnownHostsFile=/with space/known_hosts'",
        }
        # Docker on each guest, as a task there sees it.
        executable(
            world / "bin" / ("docker-" + name),
            f'#!/bin/sh\nexport DOCKER_STORE="${{DOCKER_STORE:-$FAKE_STATE/{name}}}"\nexec docker-any "$@"\n',
        )
    plan = [
        {"name": "ci/tools:1", "from": "ci/base:1", "state": "present"},
        {"name": "ci/new:1", "from": "ci/base:1", "state": "present"},
        {"name": "ci/flatpak:1", "from": "ci/gnome:1", "state": "absent"},
    ]
    tasks = [
        {
            "ansible.builtin.include_tasks": str(ROLE / "tasks/ci_image/copy.yml"),
            "when": "inventory_hostname == 'ci-2'",
            "vars": {"__forgejo_ci_image_plan": plan},
        }
    ]
    settings = {
        "forgejo_ci_image_copy_from": "ci-1",
        "forgejo_ci_image_copy_extra": ["registry/default:9"],
        "forgejo_ci_image_docker_command": "docker-any",
        "__forgejo_ci_image_content": content,
        "__forgejo_ci_image_settings": VARS["__forgejo_ci_image_settings"],
    }
    # A task delegated to a guest runs locally here, so each guest's own shell environment names its Docker.
    for name, variables in hosts.items():
        variables["ansible_shell_executable"] = str(world / "bin" / ("sh-" + name))
        executable(
            world / "bin" / ("sh-" + name), f'#!/bin/sh\nexport DOCKER_STORE="$FAKE_STATE/{name}"\nexec /bin/sh "$@"\n'
        )
    if damage:
        executable(world / "bin/docker-any", DOCKER.replace('os.environ.get("DAMAGE")', "True"))
    return play(world, tasks, hosts, settings)


def store(world: Path, guest: str) -> dict:
    return {path.name: path.read_text(encoding="utf-8") for path in (world / "state" / guest).iterdir()}


def fill(world: Path) -> None:
    for guest, images in {
        "ci-1": ["ci_base@1", "ci_tools@1", "ci_flatpak@1", "ci_gnome@1", "registry_default@9", "other_thing@1"],
        "ci-2": ["ci_base@1"],
    }.items():
        (world / "state" / guest).mkdir()
        for image in images:
            (world / "state" / guest / image).write_text("layers of " + image, encoding="utf-8")


def test_only_the_missing_listed_images_are_copied(world: Path) -> None:
    fill(world)
    run = copy(world)
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr
    # ci/new is not on the other guest yet (built here later); the excluded and unlisted images stay away.
    assert store(world, "ci-2") == {
        name: "layers of " + name for name in ("ci_base@1", "ci_tools@1", "registry_default@9")
    }
    again = copy(world)
    assert again.returncode == 0 and "changed=0" in again.stdout, again.stdout[-3000:]


def test_a_copy_that_differs_is_removed_and_stops_the_run(world: Path) -> None:
    fill(world)
    run = copy(world, damage=True)
    assert run.returncode == 2 and "differs from the one on ci-1" in " ".join(run.stdout.split()), run.stdout[-3000:]
    assert set(store(world, "ci-2")) == {"ci_base@1"}


# A Docker that keeps an image as JSON and renders --format the way the real versions do: "20.10" has every field of a
# container in .Config, empty or not; "29" has only an image's own settings and leaves out what is not set (Docker's API
# versions 1.50 and 1.52). Maps print with sorted keys, as Go prints them. An unknown field is an error, as in Docker.
VERSIONED = r"""#!/usr/bin/env python3
import json, os, pathlib, re, sys
store = pathlib.Path(os.environ["DOCKER_STORE"])
version = (store.parent / (store.name + ".version")).read_text()
args = sys.argv[1:]
file = lambda image: store / image.replace("/", "_").replace(":", "@")
SETTINGS = {"User": "", "ExposedPorts": None, "Env": None, "Entrypoint": None, "Cmd": None, "Volumes": None,
            "WorkingDir": "", "Labels": None, "StopSignal": "", "Healthcheck": None, "Shell": None, "OnBuild": None}
CONTAINER = {"Hostname": "", "Domainname": "", "AttachStdin": False, "AttachStdout": False, "AttachStderr": False,
             "Tty": False, "OpenStdin": False, "StdinOnce": False, "Image": ""}
OMITTED = ("ExposedPorts", "StopSignal", "Healthcheck", "Shell")  # 20.10 leaves out only these when they are not set


def inspected(image):
    known = {**(CONTAINER if version == "20.10" else {}), **SETTINGS}
    config = {**known, **{k: v for k, v in image["Config"].items() if k in known}}
    printed = {k: v for k, v in config.items() if v or (version == "20.10" and k not in OMITTED)}
    return {"RootFS": {"Layers": image["Layers"]}, "Os": "linux", "Architecture": "amd64", "Config": config}, printed


def render(text, image):
    root, printed = inspected(image)
    parts, out = re.split(r"\{\{(.*?)\}\}", text), []

    def look(name, dot):
        for key in [part for part in name.split(".") if part]:
            if key not in dot:
                sys.exit(f"template: can't evaluate field {key}")
            dot = dot[key]
        return dot

    def body(at, dot, shown):
        while at < len(parts):
            word = parts[at].split() if at % 2 else []
            if at % 2 == 0:
                shown and out.append(parts[at])
            elif word == ["end"]:
                return at
            elif word[0] == "with":
                value = look(word[1], dot) if shown else None
                at = body(at + 1, value, shown and bool(value))
            elif shown:
                value = look(word[-1], dot)
                value = printed if value is root["Config"] else value
                out.append(json.dumps(value, separators=(",", ":"), sort_keys=True) if word[0] == "json" else str(value))
            at += 1
        return at

    body(0, root, True)
    return "".join(out)


if args[:2] == ["image", "ls"]:
    print("\n".join(p.name.replace("_", "/").replace("@", ":") for p in sorted(store.iterdir())))
elif args[:2] == ["image", "inspect"]:
    print(render(args[args.index("--format") + 1], json.loads(file(args[-1]).read_text())))
elif args[0] == "save":
    print(args[1] + "\n" + file(args[1]).read_text())
elif args[0] == "load":
    name, content = sys.stdin.read().rstrip("\n").split("\n", 1)
    image = json.loads(content)
    image["Config"].update(json.loads(os.environ.get("CHANGE_CONFIG", "{}")))
    image["Layers"] += json.loads(os.environ.get("CHANGE_LAYERS", "[]"))
    file(name).write_text(json.dumps(image))
elif args[:2] == ["image", "rm"]:
    file(args[-1]).unlink()
"""
FULL = {
    "User": "1000:1000", "ExposedPorts": {"80/tcp": {}, "443/tcp": {}}, "Env": ["PATH=/usr/bin", "A=1"],
    "Entrypoint": ["/bin/sh"], "Cmd": ["-c", "id"], "Volumes": {"/data": {}}, "WorkingDir": "/work",
    "Labels": {"b": "2", "a": "1"}, "StopSignal": "SIGINT", "Healthcheck": {"Test": ["CMD", "true"]},
    "Shell": ["/bin/sh", "-c"], "OnBuild": ["ENV C=3"],
    # What docker commit writes on an old version; a new one does not have these for an image.
    "Hostname": "0123456789ab", "Image": "sha256:0123", "AttachStdout": True,
}  # fmt: skip


def copy_between(world: Path, source: str, target: str, monkeypatch: pytest.MonkeyPatch, **change: object):
    """Copy a plain and a full image from a guest with Docker `source` to one with Docker `target`."""
    for guest, version in (("ci-1", source), ("ci-2", target)):
        (world / "state" / guest).mkdir(exist_ok=True)
        (world / "state" / (guest + ".version")).write_text(version)
    for name, config in (("ci_base@1", {"Cmd": ["bash"]}), ("ci_tools@1", FULL), ("registry_default@9", {})):
        image = {"Layers": ["sha256:" + name], "Config": config}
        (world / "state/ci-1" / name).write_text(json.dumps(image), encoding="utf-8")
    for name, value in change.items():
        monkeypatch.setenv(name, json.dumps(value))
    return copy(world, docker=VERSIONED, content=VARS["__forgejo_ci_image_content"])


@pytest.mark.parametrize(("source", "target"), [("20.10", "29"), ("29", "20.10"), ("29", "29"), ("20.10", "20.10")])
def test_the_same_image_is_recognised_whatever_the_docker_versions(
    world: Path, monkeypatch: pytest.MonkeyPatch, source: str, target: str
) -> None:
    run = copy_between(world, source, target, monkeypatch)
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr
    assert set(store(world, "ci-2")) == {"ci_base@1", "ci_tools@1", "registry_default@9"}
    again = copy(world, docker=VERSIONED, content=VARS["__forgejo_ci_image_content"])
    assert again.returncode == 0 and "changed=0" in again.stdout, again.stdout[-3000:]


@pytest.mark.parametrize(("source", "target"), [("20.10", "29"), ("29", "29")])
@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"CHANGE_CONFIG": {setting: value}}, id=setting)
        for setting, value in {
            "User": "0", "ExposedPorts": {"22/tcp": {}}, "Env": ["PATH=/usr/bin", "INJECTED=1"],
            "Entrypoint": ["/bin/other"], "Cmd": ["other"], "Volumes": {"/other": {}}, "WorkingDir": "/other",
            "Labels": {"a": "other"}, "StopSignal": "SIGKILL", "Healthcheck": {"Test": ["NONE"]},
            "Shell": ["/bin/other"], "OnBuild": ["RUN other"],
        }.items()
    ]
    + [pytest.param({"CHANGE_LAYERS": ["sha256:one-more"]}, id="layers")],
)  # fmt: skip
def test_another_setting_or_layer_is_still_refused(
    world: Path, monkeypatch: pytest.MonkeyPatch, source: str, target: str, change: dict
) -> None:
    run = copy_between(world, source, target, monkeypatch, **change)
    assert run.returncode == 2 and "differs from the one on ci-1" in " ".join(run.stdout.split()), run.stdout[-3000:]
    assert store(world, "ci-2") == {}
