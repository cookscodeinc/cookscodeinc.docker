# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Check what Docker says of the running Desktop Commander container.

Input on standard input: {"container": the container as Docker describes it, "home": the one folder of the host it
may see, "identity": "UID:GID"}. Nothing of the container is printed, only the first thing that is wrong.
"""

import json
import re
import sys
from typing import Any


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def verify(data: dict[str, Any]) -> None:
    container, home, identity = data["container"], data["home"], data["identity"]
    config, host = container["Config"], container["HostConfig"]
    require(container["State"]["Running"] is True, "the container is not running")
    require(host["ReadonlyRootfs"] is True, "its root filesystem can be written")
    require(host["Privileged"] is False, "it is privileged")
    require(
        "ALL" in (host.get("CapDrop") or []) and not host.get("CapAdd"),
        "it has capabilities",
    )
    options = host.get("SecurityOpt") or []
    require(
        any(o in ("no-new-privileges", "no-new-privileges:true") for o in options)
        and not any("unconfined" in o for o in options),
        "its security options are not the role's",
    )
    require(
        all(
            host.get(mode) != "host"
            for mode in ("NetworkMode", "PidMode", "IpcMode", "UTSMode")
        ),
        "it shares a namespace with the host",
    )
    require(
        not host.get("GroupAdd")
        and not host.get("Devices")
        and not host.get("DeviceRequests"),
        "it has an extra group or a device",
    )
    require(not host.get("PortBindings"), "it publishes a port")
    require(
        int(host.get("PidsLimit") or 0) > 0 and int(host.get("Memory") or 0) > 0,
        "it has no limit for processes or memory",
    )
    mounts = container.get("Mounts") or []
    require(
        [(m["Source"], m["Destination"]) for m in mounts if m["Type"] == "bind"]
        == [(home, home)]
        and all(m["Type"] in ("bind", "tmpfs") for m in mounts),
        "it sees more of the host than the home folder",
    )
    temporary = set((host.get("Tmpfs") or {}).get("/tmp", "").split(","))
    require({"noexec", "nosuid", "nodev"} <= temporary, "its /tmp is not restricted")
    require(
        config["User"] == identity
        and re.fullmatch(r"[1-9][0-9]*:[1-9][0-9]*", identity) is not None,
        "it does not run as the dedicated account",
    )


if __name__ == "__main__":
    try:
        verify(json.load(sys.stdin))
    except ValueError as error:
        sys.exit(f"Desktop Commander container: {error}")
    except (KeyError, TypeError):
        sys.exit("Desktop Commander container: Docker's description is not complete")
