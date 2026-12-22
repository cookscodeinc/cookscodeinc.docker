# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The forgejo role's ci_guest entry point and ci_image's copy from another guest, run with stand-ins for the host.

cookscodeinc.utils is replaced by roles that record what they were given. virsh, nft, ip, df and sysctl are small
scripts over a state directory, and ssh and docker over one directory per guest. Never skips.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/forgejo"
HELPER = ROLE / "files/ci_guest/remove_unfinished.py"
GUEST = "agent-ci-2"
GUEST_UUID = "11111111-2222-4333-8444-555555555555"
NETWORK_UUID = "66666666-7777-4888-8999-aaaaaaaaaaaa"
TABLE = "cookscodeinc_agent_guard_virbr_ci2"
KEY = "ssh-ed25519 " + "A" * 68
SETTINGS = {
    "forgejo_ci_guest_kvm_host": "kvm",
    "forgejo_ci_guest_create_approved": True,
    "forgejo_ci_guest_image_release": "20260101",
    "forgejo_ci_guest_image_sha256": "0" * 64,
    "forgejo_ci_runner_guest_name": GUEST,
    "forgejo_ci_runner_guest_uuid": GUEST_UUID,
    "forgejo_ci_runner_network_uuid": NETWORK_UUID,
    "forgejo_ci_runner_bridge": "virbr-ci2",
    "forgejo_ci_runner_subnet": "192.168.100.32/28",
    "forgejo_ci_runner_mac": "52:54:00:00:00:02",
    "forgejo_ci_runner_guest_address": "127.0.0.1",
    "forgejo_ci_runner_vcpus": 4,
    "forgejo_ci_runner_memory_mib": 8192,
    "forgejo_ci_runner_disk_gib": 40,
    "forgejo_ci_runner_boot_timeout": 1,
}
HOST_COMMAND = r"""#!/usr/bin/env python3
import os, pathlib, sys
state = pathlib.Path(os.environ["FAKE_STATE"])
name, args = pathlib.Path(sys.argv[0]).name, sys.argv[1:]
with (state / "calls").open("a") as log:
    print(name, *args, file=log)
read = lambda item: (state / item).read_text() if (state / item).exists() else ""
if name == "virsh":
    args = [a for a in args if a != "-r"][2:]
    if args[0] == "domuuid":
        if not read("guest"):
            sys.exit("error: failed to get domain '%s'" % args[1])
        print(read("guest"))
    elif args[0] == "list":
        print("other-guest\n" + ("agent-ci-2\n" if read("guest") else ""))
    elif args[0] == "net-list":
        print("default\n" + ("agent-ci-2\n" if read("network") else ""))
    elif args[0] == "net-dumpxml":
        if args[1] == "default":
            print("<network><name>default</name><uuid>x</uuid><bridge name='%s'/></network>"
                  % (read("default_bridge") or "virbr0"))
        else:
            print("<network><name>%s</name><uuid>%s</uuid><bridge name='virbr-ci2'/></network>"
                  % (args[1], read("network")))
    elif args[0] == "net-destroy":
        (state / "network").unlink()
elif name == "nft":
    if not read("guard"):
        sys.exit("No such file or directory")
    if args[0] == "delete":
        (state / "guard").unlink()
elif name == "ip":
    sys.exit(0 if read("link") else 1)
elif name == "df":
    print("Size Avail\n" + (read("space") or "900 200"))
"""


def stand_in_helper(world: Path, owner: int | None = None) -> str:
    """The real helper; only its fixed PATH and owner (root) point at the stand-ins and this account."""
    text = HELPER.read_text(encoding="utf-8").replace('PATH = "', f'PATH = "{world / "bin"}:')
    text = text.replace("OWNER = 0", f"OWNER = {os.getuid() if owner is None else owner}")
    return text.replace('"LC_ALL": "C"}', f'"LC_ALL": "C", "FAKE_STATE": "{world / "state"}"}}')


def executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def world(tmp_path: Path) -> Path:
    for name in ("bin", "state", "images", "keys"):
        (tmp_path / name).mkdir()
    for name in ("virsh", "nft", "ip", "df", "sysctl"):
        executable(tmp_path / "bin" / name, HOST_COMMAND)
    collections = tmp_path / "collections/ansible_collections/cookscodeinc"
    collections.mkdir(parents=True)
    role = collections / "docker/roles/forgejo"
    for part in ("tasks", "defaults", "vars", "meta"):
        shutil.copytree(ROLE / part, role / part)
    (role / "files/ci_guest").mkdir(parents=True)
    (role / "files/ci_guest/remove_unfinished.py").write_text(stand_in_helper(tmp_path), encoding="utf-8")
    given = "{{ dict(names | zip(query('ansible.builtin.vars', *names))) | to_json }}"
    passed = yaml.safe_load((ROLE / "tasks/ci_guest/create.yml").read_text(encoding="utf-8"))
    passed = {
        task["ansible.builtin.include_role"]["name"].rsplit(".", 1)[1]: list(task["vars"])
        for block in passed
        for task in block.get("block", [])
        if "ansible.builtin.include_role" in task
    }
    for role, facts in {
        "cloud_image": {"cloud_image_verified_path": "/images/x.img", "cloud_image_verified_sha256": "0" * 64},
        "libvirt_network": {"libvirt_network_verified": {"addresses": {"guest": "127.0.0.1"}}},
        "libvirt_guest": {"made": True},
    }.items():
        tasks = collections / "utils/roles" / role / "tasks"
        tasks.mkdir(parents=True)
        (tasks / "main.yml").write_text(
            yaml.safe_dump(
                [
                    # Nested, as in the real roles: the delegation to the KVM host has to reach these tasks too.
                    {"ansible.builtin.include_tasks": "nested.yml"},
                ]
            ),
            encoding="utf-8",
        )
        (tasks / "nested.yml").write_text(
            yaml.safe_dump(
                [
                    {
                        "ansible.builtin.copy": {"dest": str(tmp_path / "state" / role), "content": given},
                        "vars": {"names": passed[role]},
                        "register": "written",
                    },
                    {"ansible.builtin.fail": {"msg": "broken " + role}, "when": f"fail_role | default('') == '{role}'"},
                    {"ansible.builtin.set_fact": facts},
                ]
            ),
            encoding="utf-8",
        )
    return tmp_path


def play(world: Path, tasks: list, hosts: dict, extra: dict) -> subprocess.CompletedProcess:
    inventory = {"all": {"hosts": hosts}}
    (world / "inventory.yml").write_text(yaml.safe_dump(inventory), encoding="utf-8")
    (world / "play.yml").write_text(
        yaml.safe_dump([{"hosts": "all:!kvm", "gather_facts": False, "tasks": tasks}]), encoding="utf-8"
    )
    (world / "vars.json").write_text(json.dumps(extra), encoding="utf-8")
    env = dict(
        os.environ,
        PATH=os.pathsep.join([str(world / "bin"), str(Path(sys.executable).parent), os.environ["PATH"]]),
        FAKE_STATE=str(world / "state"),
        ANSIBLE_COLLECTIONS_PATH=str(world / "collections"),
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


def create(world: Path, **extra) -> subprocess.CompletedProcess:
    # The real guest is unreachable while it does not exist: a step that is not delegated fails at once.
    hosts = {GUEST: {"ansible_host": "192.0.2.1", "ansible_connection": "ssh", "ansible_ssh_timeout": 1}, "kvm": LOCAL}
    settings = SETTINGS | {
        "forgejo_ci_guest_identity_dir": str(world / "keys/guest"),
        "__forgejo_ci_guest_storage": str(world / "images"),
    }
    role = {"name": "cookscodeinc.docker.forgejo", "tasks_from": "ci_guest"}
    return play(world, [{"ansible.builtin.include_role": role}], hosts, settings | extra)


def given(world: Path, role: str) -> dict:
    return json.loads((world / "state" / role).read_text(encoding="utf-8"))


def calls(world: Path) -> str:
    log = world / "state/calls"
    return log.read_text(encoding="utf-8") if log.exists() else ""


def test_a_missing_guest_is_created_as_the_runner_settings_describe_it(world: Path) -> None:
    run = create(world)
    # Everything but the last gate: nothing answers on the stand-in guest's SSH port.
    assert "Wait for the guest to answer on SSH" in run.stdout, run.stdout[-3000:] + run.stderr
    assert "broken" not in run.stdout and "UNREACHABLE" not in run.stdout
    guest, network, image = (given(world, name) for name in ("libvirt_guest", "libvirt_network", "cloud_image"))
    assert (guest["libvirt_guest_name"], guest["libvirt_guest_uuid"]) == (GUEST, GUEST_UUID)
    assert (guest["libvirt_guest_vcpus"], guest["libvirt_guest_memory_mib"], guest["libvirt_guest_disk_gib"]) == (
        4, 8192, 40,
    )  # fmt: skip
    assert guest["libvirt_guest_create_approved"] is True and guest["libvirt_guest_stop_on_reboot"] is True
    assert guest["libvirt_guest_image_path"] == "/images/x.img"
    assert (network["libvirt_network_uuid"], network["libvirt_network_guard_scope"]) == (NETWORK_UUID, "bridge")
    assert (network["libvirt_network_name"], network["libvirt_network_bridge"]) == (GUEST, "virbr-ci2")
    assert image["cloud_image_release"] == "20260101"
    public = (world / "keys/guest/admin_ed25519.pub").read_text(encoding="utf-8").split()
    assert guest["libvirt_guest_ssh_public_key"] == " ".join(public[:2])
    assert "sysctl -q -w net.ipv6.conf.virbr-ci2.disable_ipv6=1" in calls(world)


def test_an_existing_guest_is_left_alone(world: Path) -> None:
    (world / "state/guest").write_text(GUEST_UUID, encoding="utf-8")
    run = create(world, forgejo_ci_guest_create_approved=False)
    assert run.returncode == 0 and "changed=0" in run.stdout, run.stdout[-3000:]
    assert not (world / "state/libvirt_guest").exists() and not (world / "keys/guest").exists()


@pytest.mark.parametrize(
    ("state", "extra", "message"),
    [
        ({"guest": "99999999-2222-4333-8444-555555555555"}, {}, "never replaces a guest"),
        ({}, {"forgejo_ci_guest_create_approved": False}, "forgejo_ci_guest_create_approved to true"),
        # 900 GiB with 170 free: 40 more leave 130, less than 15 percent (135).
        ({"space": "900 170"}, {}, "would leave 130 of 900 GiB free"),
        ({}, {"forgejo_ci_guest_kvm_host": ""}, "Set forgejo_ci_guest_kvm_host"),
        ({}, {"forgejo_ci_runner_network_uuid": GUEST_UUID}, "a guest and a network UUID"),
    ],
)
def test_it_stops_before_any_change(world: Path, state: dict, extra: dict, message: str) -> None:
    for name, text in state.items():
        (world / "state" / name).write_text(text, encoding="utf-8")
    run = create(world, **extra)
    assert run.returncode == 2 and message in " ".join(run.stdout.replace("\\n", " ").split()), run.stdout[-3000:]
    assert not (world / "state/cloud_image").exists() and not (world / "keys/guest").exists()


def test_a_failed_creation_reports_the_cause(world: Path) -> None:
    run = create(world, fail_role="libvirt_guest")
    text = " ".join(run.stdout.split())
    assert run.returncode == 2 and "was not created" in text and "broken libvirt_guest" in text, run.stdout[-3000:]
    assert "run it again once the cause is fixed" in text


def helper(world: Path, *, owner: int | None = None) -> subprocess.CompletedProcess:
    argv = ["qemu:///system", GUEST, NETWORK_UUID, "virbr-ci2", TABLE, str(world / "images"), KEY]
    text = stand_in_helper(world, owner)
    return subprocess.run([sys.executable, "-c", text, *argv], capture_output=True, text=True, check=False)


def leftovers(world: Path, first_boot: str | None = KEY, network: str = NETWORK_UUID) -> Path:
    (world / "state/network").write_text(network, encoding="utf-8")
    (world / "state/guard").write_text("x", encoding="utf-8")
    directory = world / "images" / GUEST
    directory.mkdir()
    (directory / "disk.qcow2").write_text("disk", encoding="utf-8")
    if first_boot is not None:
        (directory / "user-data.yml").write_text(f'ssh_authorized_keys:\n  - "{first_boot}"\n', encoding="utf-8")
    return directory


@pytest.mark.parametrize("first_boot", [KEY, None])
def test_an_unfinished_guest_is_removed_whole(world: Path, first_boot: str | None) -> None:
    directory = leftovers(world, first_boot)
    done = helper(world)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["removed"] == [f"network {GUEST}", f"guard {TABLE}", str(directory)]
    assert not directory.exists() and not (world / "state/network").exists() and not (world / "state/guard").exists()
    again = helper(world)
    assert json.loads(again.stdout) == {"removed": []}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("guest", "exists"),
        ("network", "another UUID"),
        ("key", "another key"),
        ("file", "other files"),
        ("bridge", "uses virbr-ci2"),
        ("link", "belongs to something else"),
        ("owner", "not a directory this role made"),
    ],
)
def test_nothing_of_anyone_else_is_removed(world: Path, change: str, message: str) -> None:
    directory = leftovers(
        world,
        first_boot="ssh-ed25519 " + "B" * 68 if change == "key" else KEY,
        network=GUEST_UUID if change == "network" else NETWORK_UUID,
    )
    if change == "guest":
        (world / "state/guest").write_text(GUEST_UUID, encoding="utf-8")
    if change == "file":
        (directory / "notes.txt").write_text("mine", encoding="utf-8")
    if change == "bridge":
        (world / "state/default_bridge").write_text("virbr-ci2", encoding="utf-8")
    if change == "link":
        (world / "state/network").unlink()
        (world / "state/link").write_text("up", encoding="utf-8")
    done = helper(world, owner=os.getuid() + 1 if change == "owner" else None)
    assert done.returncode != 0 and message in done.stderr and "nothing was removed" in done.stderr, done.stderr
    assert (directory / "disk.qcow2").exists() and (world / "state/guard").exists()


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


def test_the_new_settings_are_documented_and_name_no_site() -> None:
    specs = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text(encoding="utf-8"))["argument_specs"]
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text(encoding="utf-8"))
    guide = (ROLE / "docs/ci_guest.md").read_text(encoding="utf-8")
    assert {"ci_guest", "ci_guest/engine"} <= set(specs)
    names = [name for name in defaults if name.startswith("forgejo_ci_guest_") and "_identity_" not in name]
    assert len(names) == 8
    for name in names:
        assert f"`{name}`" in guide, name
        assert specs["main"]["options"][name]["default"] == defaults[name], name
    assert defaults["forgejo_ci_guest_create_approved"] is False
