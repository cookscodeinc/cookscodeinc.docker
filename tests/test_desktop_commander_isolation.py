# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""desktop_commander checks its own running container: synthetic Docker metadata."""

import copy
import json
import runpy
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROLE = Path(__file__).resolve().parents[1] / "roles/desktop_commander"
PROGRAM = ROLE / "files/verify_runtime.py"
VERIFY = runpy.run_path(str(PROGRAM))["verify"]
HOME = "/home/agent"
GOOD: dict[str, Any] = {
    "State": {"Running": True},
    "Config": {"User": "1500:1500"},
    "HostConfig": {
        "ReadonlyRootfs": True,
        "Privileged": False,
        "CapDrop": ["ALL"],
        "CapAdd": None,
        "SecurityOpt": ["no-new-privileges:true"],
        "NetworkMode": "desktop_commander_desktop_commander",
        "PidMode": "",
        "IpcMode": "private",
        "UTSMode": "",
        "GroupAdd": None,
        "Devices": None,
        "DeviceRequests": None,
        "PortBindings": {},
        "PidsLimit": 512,
        "Memory": 1024**3,
        "Tmpfs": {"/tmp": "rw,nosuid,nodev,noexec,mode=1777,size=256m"},
    },
    "Mounts": [{"Type": "bind", "Source": HOME, "Destination": HOME}],
}


def described(part: str, key: str, value: object) -> dict[str, Any]:
    container = copy.deepcopy(GOOD)
    if part:
        container[part][key] = value
    elif key:
        container[key] = value
    return {"container": container, "home": HOME, "identity": "1500:1500"}


def test_the_container_of_the_role_passes() -> None:
    VERIFY(described("", "", None))


@pytest.mark.parametrize(
    ("part", "key", "value"),
    [
        ("State", "Running", False),
        ("HostConfig", "ReadonlyRootfs", False),
        ("HostConfig", "Privileged", True),
        ("HostConfig", "CapDrop", []),
        ("HostConfig", "CapAdd", ["NET_ADMIN"]),
        ("HostConfig", "SecurityOpt", []),
        ("HostConfig", "SecurityOpt", ["no-new-privileges", "seccomp=unconfined"]),
        ("HostConfig", "NetworkMode", "host"),
        ("HostConfig", "PidMode", "host"),
        ("HostConfig", "IpcMode", "host"),
        ("HostConfig", "UTSMode", "host"),
        ("HostConfig", "GroupAdd", ["docker"]),
        ("HostConfig", "Devices", [{"PathOnHost": "/dev/kvm"}]),
        ("HostConfig", "DeviceRequests", [{"Driver": "nvidia"}]),
        ("HostConfig", "PortBindings", {"80/tcp": [{"HostPort": "80"}]}),
        ("HostConfig", "PidsLimit", None),
        ("HostConfig", "Memory", 0),
        ("HostConfig", "Tmpfs", {"/tmp": "rw,nosuid,nodev"}),
        ("HostConfig", "Tmpfs", None),
        ("Config", "User", "0:0"),
        ("Config", "User", "1501:1501"),
        ("", "Mounts", []),
        ("", "Mounts", [{"Type": "volume", "Source": "x", "Destination": "/x"}]),
        ("", "Mounts", [{"Type": "bind", "Source": "/", "Destination": HOME}]),
        (
            "",
            "Mounts",
            GOOD["Mounts"]
            + [{"Type": "bind", "Source": "/srv", "Destination": "/srv"}],
        ),
    ],
)
def test_one_thing_less_is_refused(part: str, key: str, value: object) -> None:
    with pytest.raises(ValueError):
        VERIFY(described(part, key, value))


def test_the_program_names_the_fault_and_nothing_of_the_container() -> None:
    data = described("HostConfig", "Privileged", True)
    data["container"]["Config"]["Env"] = ["TOKEN=not-for-a-log"]
    done = subprocess.run(
        [sys.executable, "-c", PROGRAM.read_text(encoding="utf-8")],
        input=json.dumps(data),
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 1
    assert done.stderr.strip() == "Desktop Commander container: it is privileged"
    del data["container"]["HostConfig"]
    done = subprocess.run(
        [sys.executable, str(PROGRAM)],
        input=json.dumps(data),
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 1 and "not complete" in done.stderr
    assert "not-for-a-log" not in done.stdout + done.stderr


def load(name: str) -> list[dict[str, Any]]:
    steps = yaml.safe_load((ROLE / "tasks" / name).read_text(encoding="utf-8"))
    assert isinstance(steps, list)
    return steps


def test_the_checks_have_their_place() -> None:
    install = [str(step) for step in load("state/install.yml")]
    deploy = next(i for i, s in enumerate(install) if "utils.container_engine" in s)
    assert "configure/08_verify.yml" in install[deploy + 1]
    steps = load("configure/08_verify.yml")
    assert steps[0]["no_log"] is True and steps[2]["no_log"] is True
    inside = steps[-1]["community.docker.docker_container_exec"]
    assert inside["user"] == "{{ desktop_commander_identity }}"
    source = (ROLE / "files/verify_identity.js").read_text(encoding="utf-8")
    for boundary in (
        "/proc/self/status",
        "/proc/1/status",
        "NoNewPrivs",
        "Seccomp",
        "CapBnd",
        "Groups",
        "/var/run/docker.sock",
        "/dev/kvm",
    ):
        assert boundary in source
