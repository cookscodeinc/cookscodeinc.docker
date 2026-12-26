# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Check actual Docker metadata for the private Cubicle stack."""

import json
import sys
from pathlib import Path
from typing import Any


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def check_container(
    data: dict[str, Any], service: str, expected: dict[str, Any]
) -> None:
    cfg, host, net = data["Config"], data["HostConfig"], data["NetworkSettings"]
    require(data["State"]["Running"] is True, "Office container is not running")
    require(cfg["Image"] == expected["image"], "Unexpected image reference")
    require(
        cfg["Labels"].get("com.docker.compose.project") == "cookscodeinc-cubicle"
        and cfg["Labels"].get("com.docker.compose.service") == service,
        "Unexpected Compose identity",
    )
    require(cfg["User"] == expected["user"], "Unexpected runtime user")
    require(
        host["ReadonlyRootfs"] is True and host["Privileged"] is False,
        "Unsafe container privilege",
    )
    require(
        set(host["CapDrop"] or []) == {"ALL"} and not host["CapAdd"],
        "Unexpected capabilities",
    )
    require(
        set(host["SecurityOpt"] or [])
        in ({"no-new-privileges:true"}, {"no-new-privileges"}),
        "Unexpected security options",
    )
    require(
        not host["Devices"]
        and not host.get("DeviceRequests")
        and not host.get("DeviceCgroupRules")
        and not host.get("GroupAdd"),
        "Unexpected device or group access",
    )
    require(
        host.get("PidMode", "") == ""
        and host.get("IpcMode") in ("private", "")
        and host.get("UTSMode", "") == "",
        "Unexpected namespace sharing",
    )
    require(
        not host.get("VolumesFrom") and not host.get("PublishAllPorts"),
        "Unexpected inherited mounts or published ports",
    )
    require(
        host["PidsLimit"] == 32
        and host["Memory"] == expected["memory"]
        and host["NanoCpus"] == 500000000,
        "Unexpected resource limits",
    )
    require(
        set(expected["networks"])
        <= set(net["Networks"])
        <= set(expected["networks"]) | set(expected.get("extra_networks", ())),
        "Unexpected network attachment",
    )
    mounts = data["Mounts"]
    if service == "ingress":
        require(
            all(m["Destination"] == "/tmp" for m in mounts if m["Type"] == "tmpfs"),
            "Unexpected temporary mount destination",
        )
        mounts = [m for m in mounts if m["Type"] != "tmpfs"]
    require(len(mounts) == len(expected["mounts"]), "Unexpected mount count")
    require(
        all(m["Type"] == "bind" and m["RW"] is False for m in mounts),
        "Unexpected writable or non-bind mount",
    )
    require(
        {m["Destination"]: m["Source"] for m in mounts} == expected["mounts"],
        "Unexpected bind mount source",
    )
    actual = {k: v for k, v in (host["PortBindings"] or {}).items() if v}
    published = {k: v for k, v in (net["Ports"] or {}).items() if v}
    require(
        actual == expected["ports"] and published == expected["ports"],
        "Unexpected published port",
    )


def verify(data: dict[str, Any]) -> dict[str, bool]:
    base = Path(data["base"])
    port = data["port"]
    require(
        base.is_absolute()
        and str(base).startswith("/opt/")
        and base.name == "cubicle"
        and ".." not in base.parts,
        "Unexpected office directory",
    )
    require(type(port) is int and 1024 <= port <= 65535, "Invalid office port")
    prefix = "cookscodeinc-cubicle_"
    network = data["network"]
    require(
        network["Name"] == prefix + "office"
        and network["Driver"] == "bridge"
        and network["Internal"] is True
        and network["Scope"] == "local",
        "Unexpected office network",
    )
    require(
        network["Labels"].get("com.docker.compose.project") == "cookscodeinc-cubicle",
        "Unexpected network ownership",
    )
    require(
        set(network["Containers"]) == {data["office"]["Id"], data["ingress"]["Id"]},
        "Unexpected private network peers",
    )
    ingress_network = data["ingress_network"]
    require(
        ingress_network["Name"] == prefix + "ingress"
        and ingress_network["Driver"] == "bridge"
        and ingress_network["Scope"] == "local"
        and ingress_network["Internal"] is False
        and ingress_network["Labels"].get("com.docker.compose.project")
        == "cookscodeinc-cubicle"
        and set(ingress_network["Containers"]) == {data["ingress"]["Id"]},
        "Unexpected ingress network peers",
    )
    check_container(
        data["office"],
        "office",
        {
            "image": data["image"],
            "user": "65534:65534",
            "memory": 128 * 1024**2,
            "networks": [prefix + "office"],
            "ports": {},
            "mounts": {
                "/app/server.py": str(base / "status_server.py"),
                "/app/assets": str(base / "assets"),
                "/app/status": str(base / "status"),
            },
        },
    )
    check_container(
        data["ingress"],
        "ingress",
        {
            "image": data["ingress_image"],
            "user": "101:101",
            "memory": 64 * 1024**2,
            "networks": [prefix + "office", prefix + "ingress"],
            "extra_networks": data.get("extra_networks", []),
            "ports": {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(port)}]},
            "mounts": {"/etc/nginx/nginx.conf": str(base / "nginx.conf")},
        },
    )
    require(
        not data["office"]["HostConfig"].get("Tmpfs"),
        "Unexpected renderer temporary mount",
    )
    tmpfs = data["ingress"]["HostConfig"].get("Tmpfs") or {}
    require(
        set(tmpfs) == {"/tmp"}
        and set(tmpfs["/tmp"].split(","))
        == {"rw", "noexec", "nosuid", "nodev", "size=16m", "mode=1777"},
        "Unexpected ingress temporary mount",
    )
    return {
        "privateNetwork": True,
        "loopbackOnly": True,
        "readOnlyMounts": True,
        "unprivileged": True,
        "resourceLimits": True,
    }


if __name__ == "__main__":
    try:
        print(json.dumps(verify(json.load(sys.stdin)), sort_keys=True))
    except (ValueError, KeyError, TypeError, AttributeError):
        raise SystemExit(
            "Cubicle runtime isolation check failed; inspect locally"
        ) from None
