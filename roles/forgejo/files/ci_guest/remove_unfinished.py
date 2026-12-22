# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Remove the network, guard and disk directory of a CI guest whose creation did not finish.

Arguments: libvirt URI, guest name, network UUID, bridge, guard table, image storage, the guest's public key.
Everything is checked before anything is removed: the guest must not exist, a network of its name must have the UUID
chosen for it, no other network may use the bridge or its guard, and a disk directory must hold the guest's own key (or
no first-boot file yet and only the disk the role had started to write). Prints {"removed": [...]}.
"""

import json
import shutil
import stat
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
OWNER = 0
DISK = "disk.qcow2"
FIRST_BOOT = "user-data.yml"
FILES = {DISK, FIRST_BOOT, "network-config.yml"}


def run(*argv: str) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, check=False, env={"PATH": PATH, "LC_ALL": "C"})


def must(*argv: str) -> str:
    done = run(*argv)
    if done.returncode != 0:
        sys.exit(f"{' '.join(argv)}: {done.stderr.strip()}")
    return done.stdout


def names(*argv: str) -> list[str]:
    return [line.strip() for line in must(*argv).splitlines() if line.strip()]


def check_directory(directory: Path, key: str) -> bool:
    """True when the directory exists and is this guest's own unfinished one."""
    if not directory.exists() and not directory.is_symlink():
        return False
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != OWNER:
        sys.exit(f"{directory} is not a directory this role made; nothing was removed")
    found = {entry.name for entry in directory.iterdir()}
    if found - FILES:
        sys.exit(f"{directory} holds other files ({', '.join(sorted(found - FILES))}); nothing was removed")
    if FIRST_BOOT in found:
        if key not in (directory / FIRST_BOOT).read_text(encoding="utf-8"):
            sys.exit(f"{directory} was made for a guest with another key; nothing was removed")
    elif found - {DISK}:
        sys.exit(f"{directory} has no {FIRST_BOOT}; nothing was removed")
    return True


def main(arguments: list[str]) -> None:
    uri, guest, uuid, bridge, table, storage, key = arguments
    virsh = ("virsh", "-c", uri)
    if guest in names(*virsh, "list", "--all", "--name"):
        sys.exit(f"{guest} exists; nothing was removed")
    networks = names(*virsh, "net-list", "--all", "--name")
    for network in networks:
        root = ET.fromstring(must(*virsh, "net-dumpxml", network))
        element = root.find("bridge")
        if network == guest:
            if root.findtext("uuid") != uuid:
                sys.exit(f"the network {guest} has another UUID; nothing was removed")
        elif element is not None and element.get("name") == bridge:
            sys.exit(f"the network {network} uses {bridge}; nothing was removed")
    if guest not in networks and run("ip", "link", "show", "dev", bridge).returncode == 0:
        sys.exit(f"{bridge} belongs to something else; nothing was removed")
    directory = Path(storage) / guest
    unfinished = check_directory(directory, key)

    removed = []
    if guest in networks:
        if guest in names(*virsh, "net-list", "--name"):
            must(*virsh, "net-destroy", uuid)
        # The role makes a temporary network, which is gone once it stops; a saved one is taken out too.
        if guest in names(*virsh, "net-list", "--all", "--name"):
            must(*virsh, "net-undefine", uuid)
        removed.append(f"network {guest}")
    if run("nft", "list", "table", "inet", table).returncode == 0:
        must("nft", "delete", "table", "inet", table)
        removed.append(f"guard {table}")
    if unfinished:
        shutil.rmtree(directory)
        removed.append(str(directory))
    print(json.dumps({"removed": removed}))


if __name__ == "__main__":
    main(sys.argv[1:])
