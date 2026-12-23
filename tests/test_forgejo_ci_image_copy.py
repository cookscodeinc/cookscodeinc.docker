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
    "ansible_python_interpreter": sys.executable,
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


def copy(world: Path, damage: bool = False) -> subprocess.CompletedProcess:
    executable(world / "bin/docker-any", DOCKER)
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
        "__forgejo_ci_image_content": "content",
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
