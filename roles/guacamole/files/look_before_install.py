# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""What else on this host would stop Guacamole, or be harmed by it? Reads only; changes nothing.

One argument, JSON (vars/main.yml guacamole_install_question). Prints a list of sentences, one for each obstacle.

A look that a working installation could fail by chance is made only where nothing is installed yet (other
installations, memory, a directory that does not answer) or an image is missing (the registry, the disk).
"""

import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import urllib.parse


def run(*argv):
    """What a command printed, or None when it is not there or did not succeed."""
    try:
        done = subprocess.run(
            argv, capture_output=True, check=False, text=True, timeout=60
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def lines(*argv):
    return [line for line in (run(*argv) or "").splitlines() if line]


def missing_images(ask):
    return [
        image
        for image in ask["images"]
        if run("docker", "image", "inspect", image) is None
    ]


def containers(ask):
    """Another Guacamole in Docker, before the role starts its own beside it."""
    if ask["installed"] or not ask["refuse_others"]:
        return
    layout = '{{.Names}}\t{{.Image}}\t{{.Label "com.docker.compose.project"}}'
    for line in lines("docker", "container", "ls", "--all", "--format", layout):
        name, image, project = [*line.split("\t"), "", ""][:3]
        if project != ask["project"] and "guac" in f"{name} {image}".lower():
            yield (
                f"Another Guacamole is in Docker: the container {name}. The role would start a second one beside it; "
                "remove it, or set guacamole_preflight_refuse_other_installations to false."
            )


def volumes(ask):
    """Databases that are there already: somebody else's, or the role's own without its folder."""
    if ask["installed"]:
        return
    ours = f"{ask['project']}_database"
    # While containers of the project exist, this run is the way back to a folder that was deleted by hand.
    label = f"label=com.docker.compose.project={ask['project']}"
    recovering = bool(
        lines("docker", "container", "ls", "--all", "--quiet", "--filter", label)
    )
    for volume in lines("docker", "volume", "ls", "--quiet"):
        if volume == ours:
            if recovering:
                continue
            yield (
                f"The database volume {ours} is here but {ask['base']} is not the role's: the database keeps its old "
                "password, so Guacamole could not log in to it. Bring the folder back, or remove the volume."
            )
        elif ask["refuse_others"] and "guac" in volume.lower():
            yield (
                f"An older Guacamole volume is here: {volume}. The role does not read it. Remove it, or set "
                "guacamole_preflight_refuse_other_installations to false and it stays as it is."
            )


def directory(ask):
    """The directory's certificate is signed by the CA that the settings name."""
    wanted, timeout = ask["directory"], ask["directory_timeout"]
    if not wanted or not timeout:
        return
    try:
        context = ssl.create_default_context(cafile=wanted["ca"])
    except (OSError, ssl.SSLError):
        return  # unusable_certificates.py says what is wrong with the file
    context.check_hostname = False  # Guacamole 1.6.0 checks the signature, not the name
    host, port = wanted["host"], wanted["port"]
    try:
        with (
            socket.create_connection((host, port), timeout=timeout) as plain,
            context.wrap_socket(plain),
        ):
            return
    except ssl.SSLError as error:
        yield (
            f"The directory at {host}:{port} did not pass with the CA {wanted['ca']} "
            f"(guacamole_ldap_ca_certificate_file): {error.reason}. Every directory login would fail."
        )
    except OSError as error:
        if not ask[
            "installed"
        ]:  # an installed stack is not held up by a directory that is away for a moment
            yield f"The directory at {host}:{port} (guacamole_ldap) cannot be reached: {error}."


def registry_of(image):
    """(host, port) of the registry an image comes from, read as Docker reads the name."""
    first, slash, _ = image.partition("/")
    if slash and ("." in first or ":" in first or first == "localhost"):
        where = urllib.parse.urlsplit(f"//{first}")
        return where.hostname, where.port or 443
    return "registry-1.docker.io", 443


def registries(ask):
    timeout = ask["registry_timeout"]
    if not timeout:
        return
    for host, port in sorted({registry_of(image) for image in missing_images(ask)}):
        try:
            socket.create_connection((host, port), timeout=timeout).close()
        except OSError as error:
            yield f"An image is not here yet and its registry {host}:{port} cannot be reached: {error}."


def disk(ask):
    needed = ask["disk_mb"]
    if not needed or not missing_images(ask):
        return
    where = (run("docker", "info", "--format", "{{.DockerRootDir}}") or "").strip()
    if not os.path.isdir(where):
        where = "/var/lib/docker" if os.path.isdir("/var/lib/docker") else "/"
    free = shutil.disk_usage(where).free // 1024**2
    if free < needed:
        yield (
            f"Only {free} MiB are free under {where}; the images and the database need {needed} MiB "
            "(guacamole_preflight_min_free_disk_mb)."
        )


def memory(ask):
    needed = ask["memory_mb"]
    if ask["installed"] or not needed:
        return
    with open("/proc/meminfo", encoding="ascii") as handle:
        available = (
            next(
                int(line.split()[1])
                for line in handle
                if line.startswith("MemAvailable:")
            )
            // 1024
        )
    if available < needed:
        yield (
            f"Only {available} MiB of memory are available; Guacamole needs {needed} MiB "
            "(guacamole_preflight_min_free_memory_mb)."
        )


def main():
    ask = json.loads(sys.argv[1])
    found = []
    for look in (containers, volumes, directory, registries, disk, memory):
        try:
            found.extend(look(ask))
        except (
            Exception
        ) as error:  # one look that breaks must not hide what the others find
            found.append(
                f"The look at '{look.__name__}' failed: {type(error).__name__}: {error}."
            )
    print(json.dumps(found))


main()
