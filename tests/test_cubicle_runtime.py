# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Test the deployed runtime acceptance against synthetic Docker metadata."""

import runpy
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/cubicle"
VERIFY = runpy.run_path(str(ROLE / "files/verify_runtime.py"))["verify"]
DEFAULTS = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
PROJECT = "cookscodeinc-cubicle"
BASE = "/opt/cubicle"
NETWORK = PROJECT + "_office"
INGRESS = PROJECT + "_ingress"


def container(service: str) -> dict[str, Any]:
    office = service == "office"
    ports = (
        {} if office else {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "3200"}]}
    )
    binds = (
        {
            "/app/server.py": BASE + "/status_server.py",
            "/app/assets": BASE + "/assets",
            "/app/status": BASE + "/status",
        }
        if office
        else {"/etc/nginx/nginx.conf": BASE + "/nginx.conf"}
    )
    return {
        "Id": service + "-test-id",
        "State": {"Running": True},
        "Config": {
            "Image": DEFAULTS["cubicle_image" if office else "cubicle_ingress_image"],
            "Labels": {
                "com.docker.compose.project": PROJECT,
                "com.docker.compose.service": service,
            },
            "User": "65534:65534" if office else "101:101",
        },
        "HostConfig": {
            "ReadonlyRootfs": True,
            "Privileged": False,
            "CapDrop": ["ALL"],
            "CapAdd": None,
            "SecurityOpt": ["no-new-privileges:true"],
            "Devices": [],
            "DeviceRequests": None,
            "PidMode": "",
            "IpcMode": "private",
            "UTSMode": "",
            "VolumesFrom": None,
            "PublishAllPorts": False,
            "PidsLimit": 32,
            "Memory": (128 if office else 64) * 1024**2,
            "NanoCpus": 500000000,
            "PortBindings": ports,
            "Tmpfs": (
                None
                if office
                else {"/tmp": "rw,noexec,nosuid,nodev,size=16m,mode=1777"}
            ),
        },
        "Mounts": [
            {"Type": "bind", "RW": False, "Destination": k, "Source": v}
            for k, v in binds.items()
        ],
        "NetworkSettings": {
            "Networks": {k: {} for k in ([NETWORK] if office else [NETWORK, INGRESS])},
            "Ports": ports,
        },
    }


@pytest.fixture
def metadata() -> dict[str, Any]:
    office, ingress = container("office"), container("ingress")
    return {
        "base": BASE,
        "port": 3200,
        "image": DEFAULTS["cubicle_image"],
        "ingress_image": DEFAULTS["cubicle_ingress_image"],
        "office": office,
        "ingress": ingress,
        "network": {
            "Name": NETWORK,
            "Driver": "bridge",
            "Internal": True,
            "Scope": "local",
            "Labels": {"com.docker.compose.project": PROJECT},
            "Containers": {office["Id"]: {}, ingress["Id"]: {}},
        },
        "ingress_network": {
            "Name": INGRESS,
            "Driver": "bridge",
            "Internal": False,
            "Scope": "local",
            "Labels": {"com.docker.compose.project": PROJECT},
            "Containers": {ingress["Id"]: {}},
        },
    }


def test_expected_metadata(metadata: dict[str, Any]) -> None:
    assert VERIFY(metadata) == {
        "privateNetwork": True,
        "loopbackOnly": True,
        "readOnlyMounts": True,
        "unprivileged": True,
        "resourceLimits": True,
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("Privileged", True),
        ("ReadonlyRootfs", False),
        ("CapDrop", []),
        ("CapAdd", ["SYS_ADMIN"]),
        ("SecurityOpt", ["seccomp:unconfined"]),
        ("Devices", [{"PathOnHost": "/dev/example"}]),
        ("DeviceRequests", [{}]),
        ("DeviceCgroupRules", ["c 1:3 rwm"]),
        ("GroupAdd", ["0"]),
        ("PidMode", "host"),
        ("IpcMode", "host"),
        ("UTSMode", "host"),
        ("VolumesFrom", ["other"]),
        ("PublishAllPorts", True),
        ("PidsLimit", 0),
        ("Memory", 0),
        ("NanoCpus", 0),
        ("Tmpfs", {"/other": "rw"}),
    ],
)
def test_reject_unsafe_runtime(
    metadata: dict[str, Any], field: str, value: Any
) -> None:
    metadata["office"]["HostConfig"][field] = value
    with pytest.raises(ValueError):
        VERIFY(metadata)


@pytest.mark.parametrize(
    "case",
    [
        "mount",
        "mount_source",
        "extra_mount",
        "network",
        "peer",
        "external_network",
        "ingress_peer",
        "port",
        "user",
        "image",
        "stopped",
        "tmpfs",
    ],
)
def test_reject_boundary_drift(metadata: dict[str, Any], case: str) -> None:
    office, ingress = metadata["office"], metadata["ingress"]
    if case == "mount":
        office["Mounts"][0]["RW"] = True
    elif case == "mount_source":
        office["Mounts"][0]["Source"] = "/unrelated"
    elif case == "extra_mount":
        office["Mounts"].append(
            {"Type": "bind", "RW": False, "Destination": "/extra", "Source": "/extra"}
        )
    elif case == "network":
        office["NetworkSettings"]["Networks"]["extra"] = {}
    elif case == "peer":
        metadata["network"]["Containers"]["extra"] = {}
    elif case == "external_network":
        metadata["network"]["Internal"] = False
    elif case == "ingress_peer":
        metadata["ingress_network"]["Containers"]["extra"] = {}
    elif case == "port":
        ingress["HostConfig"]["PortBindings"]["8080/tcp"][0]["HostIp"] = "0.0.0.0"
    elif case == "user":
        office["Config"]["User"] = "0:0"
    elif case == "image":
        office["Config"]["Image"] = "python:latest"
    elif case == "stopped":
        office["State"]["Running"] = False
    elif case == "tmpfs":
        ingress["HostConfig"]["Tmpfs"]["/tmp"] = "rw"
    with pytest.raises(ValueError):
        VERIFY(metadata)


def test_ingress_on_a_front_proxy_network_only_when_named(
    metadata: dict[str, Any],
) -> None:
    networks = metadata["ingress"]["NetworkSettings"]["Networks"]
    networks["front_proxy"] = {}
    with pytest.raises(ValueError, match="network attachment"):
        VERIFY(metadata)
    metadata["extra_networks"] = ["front_proxy"]
    assert VERIFY(metadata)["privateNetwork"]
    networks["other"] = {}
    with pytest.raises(ValueError, match="network attachment"):
        VERIFY(metadata)
    del networks["other"]
    metadata["office"]["NetworkSettings"]["Networks"]["front_proxy"] = {}
    with pytest.raises(ValueError, match="network attachment"):
        VERIFY(metadata)


def test_read_only_acceptance_is_opt_in() -> None:
    play = yaml.safe_load((ROOT / "playbooks/cubicle_acceptance.yml").read_text())[0]
    assert play["hosts"] == "docker_cubicle_servers"
    assert DEFAULTS["cubicle_acceptance_approved"] is False
    assert play["tasks"][0]["when"] == [
        "cubicle_acceptance_approved | default(false) | bool",
        "not ansible_check_mode",
    ]
    tasks = yaml.safe_load((ROLE / "tasks/acceptance.yml").read_text())
    assert all(
        task.get("no_log") is True
        for task in tasks
        if "community.docker.docker_container_info" in task
        or "community.docker.docker_network_info" in task
    )
    assert all(
        task["ansible.builtin.uri"].get("method", "GET") in ("GET", "OPTIONS")
        for task in tasks
        if "ansible.builtin.uri" in task
    )
