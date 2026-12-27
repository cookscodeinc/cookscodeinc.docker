# SPDX-FileCopyrightText: Copyright © 2026, Cook's Code, Inc.
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Look at the Paperclip that is on this machine, and set it aside when the owner approved that. Nothing is deleted.

usage: existing.py look|replace, with the settings as JSON on stdin (tasks/configure/00_existing.yml). Prints JSON.
"""

import json
import os
import stat
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MARKER_TEXT = "cookscodeinc.docker.paperclip:v1\n"
UNITS = Path("/etc/systemd/system")


def run(*command: str) -> str:
    result = subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    if result.returncode != 0:
        raise ValueError(
            f"{' '.join(command[:3])} failed: {result.stderr.strip()[-300:]}"
        )
    return result.stdout


def containers(*filters: str) -> list[dict[str, Any]]:
    found = run("docker", "ps", "--all", "--no-trunc", "--quiet", *filters).split()
    return json.loads(run("docker", "inspect", *found)) if found else []


def look(want: dict[str, Any]) -> dict[str, Any]:
    """What is there: fresh (made by this role), plain (the role's own, made before it left a mark), or other."""
    base = Path(want["base"])
    marker = base / ".cookscodeinc-paperclip"
    project = containers(
        "--filter", f"label=com.docker.compose.project={want['project']}"
    )
    own_networks = {
        f"{want['project']}_{name}" for name in ("paperclip", "ingress")
    } | set(want["networks"])
    more: list[str] = []
    ids, app = [], []
    for one in project:
        labels = one["Config"]["Labels"]
        name = one["Name"].lstrip("/")
        service = labels.get("com.docker.compose.service", "")
        if service not in want["services"]:
            more.append(f"the container {name}")
            continue
        if service == "paperclip":
            ids.append(one["Id"])
            app.append(name)
        for path in labels.get("com.docker.compose.project.config_files", "").split(
            ","
        ):
            if path and path != f"{base}/compose.yml":
                more.append(f"what the file {path} added to {name}")
        for mount in one["Mounts"]:
            if mount.get("Source") and not Path(mount["Source"]).is_relative_to(base):
                more.append(f"the mount {mount['Destination']} in {name}")
        if service in ("paperclip", "ingress"):
            more += [
                f"the network {net} at {name}"
                for net in sorted(
                    set(one["NetworkSettings"]["Networks"]) - own_networks
                )
            ]
    joined = [
        one["Name"].lstrip("/")
        for one in (containers() if ids else [])
        if one["HostConfig"]["NetworkMode"] in {f"container:{i}" for i in ids}
        and one["Config"]["Labels"].get("com.docker.compose.project") != want["project"]
    ]
    more += [f"the container {name}, which uses Paperclip's network" for name in joined]
    there = os.path.lexists(base)
    state = (
        "none"
        if not there and not project
        else "fresh" if marker.is_file() else "other" if more else "plain"
    )
    return {
        "state": state,
        "more": list(dict.fromkeys(more)),
        "app": app,
        "containers": [one["Name"].lstrip("/") for one in project] + joined,
        "volumes": sorted(
            {
                m["Name"]
                for one in project
                for m in one["Mounts"]
                if m["Type"] == "volume"
            }
        ),
    }


def real_folder(path: Path) -> bool:
    """A folder of root's in folders that only root can change; a missing one is fine, anything else is refused."""
    if not os.path.lexists(path):
        return False
    for one in (path, *path.parents):
        info = one.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError(f"{one} is not a folder that only root can change")
    return True


def replace(want: dict[str, Any]) -> dict[str, Any]:
    """Stop the old one, move it aside whole, and only then remove its containers: cut off, the next run goes on."""
    found = look(want)
    if found["state"] in ("none", "fresh"):
        return {"aside": ""}
    base = Path(want["base"])
    folders = [path for path in map(Path, want["folders"]) if real_folder(path)]
    moment = datetime.now(
        timezone.utc
    )  # noqa: UP017 (a managed host may run Python 3.10)
    aside = base.with_name(f"{base.name}.replaced-{moment:%Y%m%dT%H%M%SZ}")
    has_base = real_folder(base)
    # Paperclip itself gets the time its database needs to close; it goes first, so nothing it waits for is gone.
    others = [name for name in found["containers"] if name not in found["app"]]
    for names, seconds in ((found["app"], "90"), (others, "10")):
        if names:
            run("docker", "stop", "--time", seconds, *names)
    units = [unit for unit in want["units"] if os.path.lexists(UNITS / unit)]
    if units:
        run("systemctl", "disable", "--now", *units)
    if has_base or units or folders:
        aside.mkdir(mode=0o700)
    else:
        # An earlier run was cut off after the move: only the containers are left.
        aside = max(base.parent.glob(f"{base.name}.replaced-*"), default=aside)
    for unit in units:
        (aside / "units").mkdir(mode=0o700, exist_ok=True)
        (UNITS / unit).rename(aside / "units" / unit)
    if units:
        run("systemctl", "daemon-reload")
    for path in folders:
        (aside / "folders").mkdir(mode=0o700, exist_ok=True)
        run(
            "mv",
            "--no-target-directory",
            str(path),
            str(aside / "folders" / str(path).strip("/").replace("/", "_")),
        )
    if has_base:
        base.rename(aside / base.name)
    if found["containers"]:
        run("docker", "rm", *found["containers"])
    return {"aside": str(aside), "volumes": found["volumes"], "more": found["more"]}


if __name__ == "__main__":
    try:
        print(
            json.dumps(
                {"look": look, "replace": replace}[sys.argv[1]](json.load(sys.stdin))
            )
        )
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        sys.exit(f"{error}")
