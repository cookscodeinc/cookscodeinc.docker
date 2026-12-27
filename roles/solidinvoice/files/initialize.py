# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Guard the supported CLI installer; never expose the password in argv."""

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

IMAGE = (
    "docker.io/solidinvoice/solidinvoice@sha256:"
    "403430b6a731b337d980c69db98ce55b57ff7c3eae04cb6d26498df3e17562b9"
)
PROJECT = "cookscodeinc-solidinvoice"
MARKER = b"cookscodeinc.docker.solidinvoice:initialize:v1\n"
COMPLETE = b"cookscodeinc.docker.solidinvoice:initialized:v1\n"
INSTALL_KEYS = (
    "SOLIDINVOICE_DATABASE_URL",
    "SOLIDINVOICE_LOCALE",
    "SOLIDINVOICE_ENABLE_TELEMETRY",
    "SOLIDINVOICE_APP_SECRET",
    "SOLIDINVOICE_APPLICATION_URL",
    "SOLIDINVOICE_INSTALLED",
)
DOCKER = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]


class RefusedError(ValueError):
    """A check of this role that failed; the text is fixed and holds no secret."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RefusedError(message)


def require_all(checks: dict[str, bool], message: str) -> None:
    """Name each part that differs instead of one sentence for all of them."""
    failed = [name for name, passed in checks.items() if not passed]
    require(not failed, f"{message}: {', '.join(failed)}")


def regular(path: Path, owner: int, *, exact_mode: int | None = None) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    require_all(
        {
            "not a plain file": stat.S_ISREG(info.st_mode),
            "owner": info.st_uid == owner,
            "linked more than once": info.st_nlink == 1,
            "empty": info.st_size > 0,
            "writable by others": not info.st_mode & 0o022,
            "mode": exact_mode is None or stat.S_IMODE(info.st_mode) == exact_mode,
        },
        f"Unexpected initialization file {path}",
    )
    return True


def directory(path: Path, owner: int) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    require_all(
        {
            "not a directory": stat.S_ISDIR(info.st_mode),
            "owner": info.st_uid == owner,
            "writable by others": not info.st_mode & 0o022,
        },
        f"Unexpected initialization directory {path}",
    )
    return True


def secret_path(data: Path, name: str) -> Path:
    # Upstream Symfony SodiumVault's case-sensitive filename convention.
    suffix = hashlib.md5(name.encode(), usedforsecurity=False).hexdigest()[:6]
    return data / f"solidinvoice.{name}.{suffix}.php"


def verify_base(base: Path, owner: int) -> None:
    require(
        re.fullmatch(r"/(?:[A-Za-z0-9_-]+/)*solidinvoice", str(base)) is not None,
        "Unexpected deployment path",
    )
    for ancestor in base.parents:
        require(directory(ancestor, owner), "Unsafe deployment ancestor")
    require(directory(base, owner), "Missing owned deployment")
    ownership = base / ".cookscodeinc-solidinvoice"
    require(regular(ownership, owner, exact_mode=0o600), "Missing ownership marker")
    require(
        ownership.read_bytes() == b"cookscodeinc.docker.solidinvoice:v1\n",
        "Unexpected ownership marker",
    )


def installation_state(
    base: Path, owner: int = 0, data_owner: int = 1000, *, finishing: bool = False
) -> str:
    verify_base(base, owner)
    data = base / "data"
    require(directory(data, data_owner), "Missing persistent directory")
    attempt = base / ".cookscodeinc-solidinvoice-initialization"
    attempted = regular(attempt, owner, exact_mode=0o600)
    if attempted:
        value = attempt.read_bytes()
        require(
            value == COMPLETE or (finishing and value == MARKER),
            "Partial initialization; review before retry",
        )
    vault_files = [
        data / "solidinvoice.list.php",
        data / "solidinvoice.decrypt.private.php",
        data / "solidinvoice.encrypt.public.php",
        *(secret_path(data, key) for key in INSTALL_KEYS),
    ]
    # The pinned release's BuildIdLoader can initialize the vault during
    # ordinary application startup, before the installation wizard runs.
    build_id = secret_path(data, "SOLIDINVOICE_BUILD_ID")
    bootstrap_files = set(vault_files[:3]) | {build_id}
    bootstrap_present = [regular(path, data_owner) for path in bootstrap_files]
    secrets = [regular(path, data_owner) for path in vault_files]
    present_vault_files = set(data.glob("solidinvoice.*.php"))
    bootstrap_only = all(bootstrap_present) and present_vault_files == bootstrap_files
    if bootstrap_only:
        index = data / "solidinvoice.list.php"
        require(index.stat().st_size <= 4096, "Unexpected bootstrap vault index")
        # Parse the narrow generated PHP data format as text; never execute it.
        require(
            re.fullmatch(
                r"<\?php\s+return\s*\[\s*['\"]SOLIDINVOICE_BUILD_ID['\"]"
                r"\s*=>\s*null\s*,?\s*\]\s*;\s*",
                index.read_text(),
            )
            is not None,
            "Unexpected bootstrap vault index",
        )
    db_dir = data / "db"
    db = db_dir / "solidinvoice.db"
    db_present = directory(db_dir, data_owner) and regular(db, data_owner)
    if all(secrets) and all(bootstrap_present) and db_present:
        with db.open("rb") as stream:
            require(stream.read(16) == b"SQLite format 3\x00", "Invalid SQLite header")
        return "installed"
    # Never retry a partially initialized database or secret vault automatically.
    require(
        not attempted
        and (not present_vault_files or bootstrap_only)
        and not db_present,
        "Partial initialization; review before retry",
    )
    if db_dir.exists():
        require(not any(db_dir.iterdir()), "Unexpected database directory contents")
    return "fresh"


def command(args: list[str], *, stdin: str | None = None, timeout: int = 30) -> str:
    result = subprocess.run(
        DOCKER + args,
        env={"PATH": "/usr/bin:/bin", "HOME": "/root", "LANG": "C.UTF-8"},
        input=stdin,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    # The first two words only: later arguments can hold account names.
    require(
        result.returncode == 0, f"Docker command failed: docker {' '.join(args[:2])}"
    )
    return result.stdout


def declared_address(base: Path) -> str | None:
    """The address by name the role wrote into its compose file; the application answers only that and loopback."""
    compose = base / "compose.yml"
    if not compose.is_file():
        return None
    found = re.search(
        r'^ +SOLIDINVOICE_APPLICATION_URL: "(https://[A-Za-z0-9.-]+)"$',
        compose.read_text(),
        re.MULTILINE,
    )
    return found[1] if found else None


def runtime_id(base: Path) -> str:
    ids = command(
        [
            "ps",
            "--all",
            "--no-trunc",
            "--filter",
            f"label=com.docker.compose.project={PROJECT}",
            "--filter",
            "label=com.docker.compose.service=solidinvoice",
            "--format",
            "{{.ID}}",
        ]
    ).splitlines()
    require(
        len(ids) == 1 and re.fullmatch(r"[a-f0-9]{64}", ids[0]) is not None,
        "Expected exactly one application container",
    )
    item = json.loads(command(["inspect", ids[0]]))[0]
    config, host = item["Config"], item["HostConfig"]
    image = json.loads(command(["image", "inspect", IMAGE]))[0]
    require(
        item["Image"] == image["Id"]
        and any(
            d in (IMAGE, IMAGE.removeprefix("docker.io/")) for d in image["RepoDigests"]
        ),
        "Unexpected immutable image identity",
    )
    labels = config["Labels"]
    require_all(
        {
            "container id": item["Id"] == ids[0],
            "not running": item["State"]["Running"] is True,
            "image": config["Image"] in (IMAGE, IMAGE.removeprefix("docker.io/")),
            "user": config["User"] == "1000:1000",
            "project label": labels.get("com.docker.compose.project") == PROJECT,
            "service label": labels.get("com.docker.compose.service") == "solidinvoice",
            "folder label": labels.get("com.docker.compose.project.working_dir")
            == str(base),
            "one-off container": labels.get("com.docker.compose.oneoff", "").lower()
            == "false",
            "writable root filesystem": host["ReadonlyRootfs"] is True,
            "privileged": host["Privileged"] is False,
            "dropped capabilities": set(host["CapDrop"] or []) == {"ALL"},
            "added capabilities": not host["CapAdd"],
            "security options": host["SecurityOpt"]
            in [["no-new-privileges:true"], ["no-new-privileges"]],
            "published ports": not host["PortBindings"],
            "networks": set(item["NetworkSettings"]["Networks"])
            == {PROJECT + "_invoice"},
        },
        "Unexpected application runtime identity",
    )
    mounts = [
        m
        for m in item["Mounts"]
        if not (m["Type"] == "tmpfs" and m["Destination"] == "/tmp")
    ]
    require(
        len(mounts) == 1
        and mounts[0]["Type"] == "bind"
        and mounts[0]["Source"] == str(base / "data")
        and mounts[0]["Destination"] == "/etc/solidinvoice"
        and mounts[0]["RW"] is True,
        "Unexpected application mounts",
    )
    env = dict(value.split("=", 1) for value in config["Env"])
    expected = {
        "HOME": "/etc/solidinvoice",
        "SOLIDINVOICE_CONFIG_DIR": "/etc/solidinvoice",
        "SOLIDINVOICE_ENV": "prod",
        "SOLIDINVOICE_DEBUG": "0",
        "SOLIDINVOICE_APPLICATION_URL": declared_address(base),
    }
    # Names only: a value could be a secret.
    require_all(
        {k: env.get(k) == v for k, v in expected.items()}
        | {k: k not in env for k in INSTALL_KEYS if k not in expected},
        "Unexpected application environment",
    )
    network = json.loads(command(["network", "inspect", PROJECT + "_invoice"]))[0]
    require_all(
        {
            "not internal": network["Internal"] is True,
            "driver": network["Driver"] == "bridge",
            "project label": network["Labels"].get("com.docker.compose.project")
            == PROJECT,
        },
        "Application network is not isolated",
    )
    return ids[0]


def initialize(base: Path, port: int, credentials: dict[str, Any]) -> str:
    state = installation_state(base)
    container = runtime_id(base)
    if state == "installed":
        return "already-installed"
    email, password = credentials.get("email"), credentials.get("password")
    require(
        isinstance(email, str)
        and re.fullmatch(
            r"[A-Za-z0-9_.+-]{1,64}@[A-Za-z0-9.-]{1,189}\.[A-Za-z]{2,24}", email
        )
        is not None,
        "Administrator email required",
    )
    require(
        isinstance(password, str)
        and re.fullmatch(r"[!-~]{24,128}", password) is not None,
        "Use a 24-128 character printable non-whitespace password",
    )
    require(type(port) is int and 1024 <= port <= 65535, "Invalid loopback port")
    # Exclusive persistent attempt marker: no automatic retry after a failed or
    # interrupted installer. It is intentionally retained with persistent data.
    attempt = base / ".cookscodeinc-solidinvoice-initialization"
    fd = os.open(attempt, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(MARKER)
        stream.flush()
        os.fsync(stream.fileno())
    output = command(
        [
            "exec",
            "-i",
            "--user",
            "1000:1000",
            container,
            "/usr/local/bin/solidinvoice",
            "console",
            "solidinvoice:install",
            "--database-driver=pdo_sqlite",
            "--database-name=/etc/solidinvoice/db/solidinvoice.db",
            "--locale=en",
            f"--application-url=http://localhost:{port}",
            f"--admin-email={email}",
            "--disable-telemetry",
            "--no-ansi",
        ],
        stdin=str(password) + "\n",
        timeout=180,
    )
    # The upstream Go wrapper discards the embedded PHP command return code.
    require(
        "Application installed successfully!" in output,
        "Installer success receipt missing; review before retry",
    )
    require(
        installation_state(base, finishing=True) == "installed",
        "Persistent installation evidence missing",
    )
    # Recheck the exact application identity and reload its persisted settings.
    # Keep the attempt incomplete if the restart fails.
    require(runtime_id(base) == container, "Application identity changed")
    command(["restart", container], timeout=90)
    # Atomically record success only after the positive installer receipt and
    # all persistent state checks. An interrupted write remains fail-closed.
    temp = base / ".cookscodeinc-solidinvoice-initialization.complete"
    fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(COMPLETE)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, attempt)
    return "initialized"


if __name__ == "__main__":
    try:
        if len(sys.argv) == 3 and sys.argv[2] == "--probe":
            base = Path(sys.argv[1])
            runtime_id(base)
            result = installation_state(base)
        else:
            result = initialize(
                Path(sys.argv[1]), int(sys.argv[2]), json.load(sys.stdin)
            )
        print(result)
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        IndexError,
        subprocess.SubprocessError,
    ) as exc:
        # Never emit subprocess output, credentials, or filesystem contents.
        why = str(exc) if isinstance(exc, RefusedError) else type(exc).__name__
        sys.exit(f"SolidInvoice initialization stopped safely: {why}.")
