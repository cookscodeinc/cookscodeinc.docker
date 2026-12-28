# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Promote an already staged container in an isolated preview guest.

deploy                          the application's settings as JSON on standard input
remove ALIAS
write-secret ALIAS PATH         the value of the secret file PATH of the container, on standard input
look-for-secret ALIAS PATH      only when it was written
relay ALIAS                     (the systemd unit)
"""

import fcntl
import hashlib
import http.client
import json
import os
import re
import stat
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
# A secret file of the application, mounted read only at this path in the container.
SECRET = re.compile(r"(/[a-z0-9][a-z0-9_-]{0,62}){1,4}")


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


def atomic(path: Path, data: str, mode: int = 0o600, owner: int | None = None) -> None:
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            os.fchmod(stream.fileno(), mode)
            if owner is not None:
                os.fchown(stream.fileno(), owner, owner)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def state_path(alias: str) -> Path:
    return ROOT / (alias_name(alias) + ".json")


def secrets_folder(name: str) -> Path:
    return ROOT / (name + ".secrets")


def secret_source(name: str, path: str) -> Path:
    """Where the guest keeps the file that the container sees at `path`: /run/app/password is run.app.password."""
    return secrets_folder(name) / path[1:].replace("/", ".")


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
        or any(
            mount["Type"] != "bind"
            or mount["RW"]
            or Path(mount["Source"])
            != secret_source(network_name, mount["Destination"])
            for mount in info["Mounts"]
        )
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


def validate_secrets(config: dict[str, Any]) -> None:
    """Secret files: root's folder, and in it one read-only file of the container's user for each path."""
    paths = config.get("secrets", [])
    if (
        not isinstance(paths, list)
        or len(paths) > 4
        or not all(isinstance(path, str) and SECRET.fullmatch(path) for path in paths)
        or len(set(paths)) != len(paths)
    ):
        raise ValueError("Invalid secret file paths")
    if not paths:
        return
    name = alias_name(config["alias"])
    folder = secrets_folder(name)
    meta = folder.lstat() if folder.is_dir() else None
    if meta is None or (meta.st_uid, stat.S_IMODE(meta.st_mode)) != (
        os.geteuid(),
        0o700,
    ):
        raise ValueError("The folder of the secret files must be root's, mode 0700")
    for path in paths:
        source = secret_source(name, path)
        meta = source.lstat() if source.is_file() else None
        if (
            meta is None
            or not stat.S_ISREG(meta.st_mode)
            or not meta.st_size
            or (meta.st_uid, stat.S_IMODE(meta.st_mode)) != (65534, 0o400)
        ):
            raise ValueError(
                f"The secret file for {path} is missing, empty or not 65534's, mode 0400"
            )


def written(name: str, path: str) -> int | None:
    """When the secret file was written, or None when there is none."""
    source = secret_source(name, path)
    return source.stat().st_mtime_ns if source.is_file() else None


def write_secret(alias: str, path: str, value: str) -> bool:
    """Write one secret file, for the container's user (65534) in a folder that only root can open."""
    if not SECRET.fullmatch(path) or not value:
        raise ValueError("A secret file needs a plain path and a value")
    name = alias_name(alias)
    folder = secrets_folder(name)
    folder.mkdir(mode=0o700, exist_ok=True)
    source = secret_source(name, path)
    if written(name, path) is not None and source.read_text() == value:
        return False
    atomic(source, value, 0o400, 65534)
    return True


def identity(config: dict[str, Any]) -> str:
    """What tells one container from another. A secret file counts by its time of writing, never by its value."""
    known: dict[str, Any] = dict(config)
    if config.get("secrets"):
        name = alias_name(config["alias"])
        known["secrets"] = [[path, written(name, path)] for path in config["secrets"]]
    return hashlib.sha256(json.dumps(known, sort_keys=True).encode()).hexdigest()[:16]


def forget_secrets(name: str, keep: list[str]) -> None:
    """Remove the secret files that no setting names any more, and the folder with the last one."""
    folder = secrets_folder(name)
    if not folder.is_dir():
        return
    kept = {secret_source(name, path) for path in keep}
    for path in folder.iterdir():
        if path not in kept:
            path.unlink()
    if not kept:
        folder.rmdir()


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
    validate_secrets(config)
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
            *[
                argument
                for path in config.get("secrets", [])
                for argument in (
                    "--mount",
                    f"type=bind,source={secret_source(name, path)},target={path},readonly",
                )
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
    candidate = name + "-" + identity(config)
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
    forget_secrets(name, config.get("secrets", []))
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
    forget_secrets(name, [])
    path.unlink()
    run("systemctl", "daemon-reload")
    return True


def main() -> None:
    mode = sys.argv[1]
    if mode == "relay":
        relay(sys.argv[2])
        return
    if mode in ("write-secret", "look-for-secret"):
        # The value comes on standard input: it is on no command line and in no message.
        alias, path = sys.argv[2:4]
        new = mode == "write-secret" and write_secret(alias, path, sys.stdin.read())
        when = written(alias_name(alias), path)
        print(json.dumps({"changed": new, "written": when}))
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
