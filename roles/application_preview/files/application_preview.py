# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Promote an already staged container in an isolated preview guest."""

import fcntl
import hashlib
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, cast

ROOT = Path("/etc/cookscodeinc-application-preview")
UNITS = Path("/etc/systemd/system")
PROGRAM = "/opt/cookscodeinc-application-preview/application_preview.py"
LABEL = "inc.cookscode.preview"
# A writable private scratch directory inside the read-only container (emptied on every start).
TMPFS = re.compile(r"/[a-z0-9][a-z0-9_/-]{0,62}")
TMPFS_OPTIONS = "rw,noexec,nosuid,nodev,size=16m,uid=65534,gid=65534,mode=0700"


def run(*argv: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, check=check, capture_output=True, text=True, timeout=60)


def docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return run("docker", *args, check=check)


def inspect(kind: str, name: str) -> dict[str, Any] | None:
    result = docker(kind, "inspect", name, check=False)
    if result.returncode:
        return None
    return cast(dict[str, Any], json.loads(result.stdout)[0])


def alias_name(alias: str) -> str:
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", alias):
        raise ValueError("Invalid preview label")
    return "cookscodeinc-preview-" + alias


def atomic(path: Path, data: str, mode: int = 0o600) -> None:
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def state_path(alias: str) -> Path:
    return ROOT / (alias_name(alias) + ".json")


def network(name: str) -> dict[str, Any] | None:
    info = inspect("network", name)
    if info is not None and (not info["Internal"] or info["Labels"].get(LABEL) != name):
        raise ValueError("Refusing unexpected network")
    return info


def container(name: str, network_name: str) -> dict[str, Any] | None:
    info = inspect("container", name)
    if info is None:
        return None
    if info["Config"]["Labels"].get(LABEL) != network_name:
        raise ValueError("Refusing unexpected container")
    host = info["HostConfig"]
    if (
        host["Privileged"]
        or not host["ReadonlyRootfs"]
        or host.get("Binds")
        or host.get("PortBindings")
        or info["Mounts"]
        or info["Config"]["User"] != "65534:65534"
        or host["CapDrop"] != ["ALL"]
        or not any(
            opt.startswith("no-new-privileges") for opt in host["SecurityOpt"] or []
        )
        or host["Memory"] != 268435456
        or host["PidsLimit"] != 64
        or host["NanoCpus"] != 1000000000
        or set(info["NetworkSettings"]["Networks"]) != {network_name}
    ):
        raise ValueError("Unsafe preview container configuration")
    return info


def address(name: str, network_name: str) -> str:
    info = container(name, network_name)
    if not info or not info["State"]["Running"]:
        raise ValueError("Preview is not running")
    ip = info["NetworkSettings"]["Networks"][network_name]["IPAddress"]
    if not re.fullmatch(r"[0-9.]+", ip):
        raise ValueError("Invalid internal address")
    return str(ip)


def health(ip: str, port: int, config: dict[str, Any]) -> None:
    for _ in range(20):
        conn = http.client.HTTPConnection(ip, port, timeout=2)
        try:
            conn.request(
                "GET", config["path"], headers={"Host": f"127.0.0.1:{config['port']}"}
            )
            if conn.getresponse().status == config["status"]:
                return
        except OSError:
            pass
        finally:
            conn.close()
        time.sleep(1)
    raise ValueError("Preview HTTP acceptance failed")


def unit_files(name: str, config: dict[str, Any]) -> dict[Path, str]:
    return {
        UNITS
        / (name + ".socket"): (
            "[Unit]\nDescription=Isolated application preview socket\n"
            "[Socket]\nListenStream=127.0.0.1:"
            + str(config["relay_port"])
            + "\n[Install]\nWantedBy=sockets.target\n"
        ),
        UNITS
        / (name + ".service"): (
            "[Unit]\nDescription=Relay isolated application preview\n"
            "After=docker.service\nRequires=docker.service\n"
            "[Service]\nExecStart=/usr/bin/python3 -I "
            + PROGRAM
            + " relay "
            + config["alias"]
            + "\n"
            "NoNewPrivileges=true\nProtectSystem=strict\nProtectHome=true\n"
            "PrivateTmp=true\nRestrictAddressFamilies=AF_INET AF_UNIX\n"
        ),
    }


def validate_config(config: dict[str, Any]) -> None:
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", config["image"]):
        raise ValueError("Expected immutable local image ID")
    if not re.fullmatch(r"[0-9a-f]{40}", config["revision"]):
        raise ValueError("Expected exact source revision")
    for key in ("port", "relay_port"):
        if not isinstance(config[key], int) or not 1024 <= config[key] <= 65535:
            raise ValueError("Invalid port")
    if (
        not re.fullmatch(r"/[^\r\n]*", config["path"])
        or not 200 <= config["status"] <= 499
        or not isinstance(config["args"], list)
        or not all(isinstance(arg, str) for arg in config["args"])
    ):
        raise ValueError("Invalid probe or command")
    tmpfs = config.get("tmpfs", [])
    if (
        not isinstance(tmpfs, list)
        or len(tmpfs) > 4
        or not all(isinstance(path, str) and TMPFS.fullmatch(path) for path in tmpfs)
    ):
        raise ValueError("Invalid tmpfs paths")
    docker("info")
    image = inspect("image", config["image"])
    if image is None or image["Id"] != config["image"]:
        raise ValueError("Exact staged image unavailable")


def launch(config: dict[str, Any], candidate: str, name: str) -> bool:
    current = container(candidate, name)
    if current is None:
        docker(
            "run",
            "--detach",
            "--pull",
            "never",
            "--name",
            candidate,
            "--label",
            f"{LABEL}={name}",
            "--network",
            name,
            "--read-only",
            *[
                argument
                for path in config.get("tmpfs", [])
                for argument in ("--tmpfs", f"{path}:{TMPFS_OPTIONS}")
            ],
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--user",
            "65534:65534",
            "--memory",
            "256m",
            "--pids-limit",
            "64",
            "--cpus",
            "1",
            "--restart",
            "unless-stopped",
            "--init",
            config["image"],
            *config["args"],
        )
        return True
    elif not current["State"]["Running"]:
        docker("start", candidate)
    return False


def promote(
    config: dict[str, Any],
    previous: dict[str, Any] | None,
    next_state: dict[str, Any],
    created: bool,
) -> bool:
    name = alias_name(config["alias"])
    path = state_path(config["alias"])
    units = unit_files(name, config)
    changed = previous != next_state or created
    for unit, contents in units.items():
        if not unit.exists():
            atomic(unit, contents, 0o644)
            changed = True
    run("systemctl", "daemon-reload")
    if previous != next_state:
        atomic(path, json.dumps(next_state))
    run("systemctl", "enable", "--now", name + ".socket")
    if (
        changed
        and run("systemctl", "is-active", name + ".service", check=False).returncode
        == 0
    ):
        run("systemctl", "restart", name + ".service")
    health("127.0.0.1", config["relay_port"], config)
    return changed


def rollback(
    name: str, path: Path, previous: dict[str, Any] | None, units: dict[Path, str]
) -> None:
    if previous:
        atomic(path, json.dumps(previous))
        run("systemctl", "restart", name + ".service", check=False)
    else:
        run("systemctl", "disable", "--now", name + ".socket", check=False)
        run("systemctl", "stop", name + ".service", check=False)
        path.unlink(missing_ok=True)
        for unit in units:
            unit.unlink(missing_ok=True)
        run("systemctl", "daemon-reload", check=False)


def deploy(config: dict[str, Any]) -> bool:
    validate_config(config)
    name = alias_name(config["alias"])
    path = state_path(config["alias"])
    previous = json.loads(path.read_text()) if path.exists() else None
    if previous and previous["relay_port"] != config["relay_port"]:
        raise ValueError("Remove before changing relay port")
    units = unit_files(name, config)
    for unit, contents in units.items():
        if unit.exists() and unit.read_text() != contents:
            raise ValueError("Refusing unexpected systemd unit")
        if unit.exists() and previous is None:
            raise ValueError("Refusing unowned systemd unit")
    digest = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
    candidate = name + "-" + digest[:16]
    next_state = dict(config, container=candidate)
    existing_network = network(name)
    if existing_network is None:
        docker("network", "create", "--internal", "--label", f"{LABEL}={name}", name)
    created = False
    promoted = False
    try:
        created = launch(config, candidate, name)
        candidate_info = container(candidate, name)
        if candidate_info is None or candidate_info["Image"] != config["image"]:
            raise ValueError("Unexpected candidate image")
        health(address(candidate, name), config["port"], config)
        promoted = True
        changed = promote(config, previous, next_state, created)
    except BaseException:
        if promoted:
            rollback(name, path, previous, units)
        if created and (not previous or previous["container"] != candidate):
            docker("rm", "-f", candidate, check=False)
        if existing_network is None:
            docker("network", "rm", name, check=False)
        raise
    if previous and previous["container"] != candidate:
        if container(previous["container"], name):
            docker("stop", previous["container"])
    return changed


def relay(alias: str) -> None:
    config = json.loads(state_path(alias).read_text())
    ip = address(config["container"], alias_name(alias))
    # Docker inspection is complete; the proxy itself needs no root privilege.
    os.setgroups([])
    os.setgid(65534)
    os.setuid(65534)
    proxy = "/lib/systemd/systemd-socket-proxyd"
    os.execv(proxy, [proxy, f"{ip}:{config['port']}"])


def remove(alias: str) -> bool:
    name = alias_name(alias)
    path = state_path(alias)
    if not path.exists():
        return False
    config = json.loads(path.read_text())
    units = unit_files(name, config)
    for unit, contents in units.items():
        if unit.exists() and unit.read_text() != contents:
            raise ValueError("Refusing unexpected systemd unit")
    network(name)
    names = docker(
        "ps", "-a", "--filter", f"label={LABEL}={name}", "--format", "{{.Names}}"
    ).stdout.splitlines()
    for item in names:
        if not re.fullmatch(re.escape(name) + r"-[0-9a-f]{16}", item):
            raise ValueError("Refusing unexpected container name")
        container(item, name)
    run("systemctl", "disable", "--now", name + ".socket")
    run("systemctl", "stop", name + ".service", check=False)
    for item in names:
        docker("rm", "-f", item)
    if network(name):
        docker("network", "rm", name)
    for unit in units:
        unit.unlink(missing_ok=True)
    path.unlink()
    run("systemctl", "daemon-reload")
    return True


def main() -> None:
    mode = sys.argv[1]
    if mode == "relay":
        relay(sys.argv[2])
        return
    config = json.load(sys.stdin) if mode == "deploy" else {"alias": sys.argv[2]}
    alias = config["alias"]
    with (ROOT / (alias_name(alias) + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if mode == "deploy":
            changed = deploy(config)
        elif mode == "remove":
            changed = remove(alias)
        else:
            raise ValueError("Unexpected operation")
    print(json.dumps({"changed": changed}))


if __name__ == "__main__":
    main()
