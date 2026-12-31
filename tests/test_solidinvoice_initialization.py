# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline initialization contract; no real Docker or credential access."""

import json
import os
import runpy
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

ROLE = Path(__file__).resolve().parents[1] / "roles/solidinvoice"
MODULE = runpy.run_path(str(ROLE / "files/initialize.py"))
STATE = MODULE["installation_state"]
INITIALIZE = MODULE["initialize"]
SECRET_PATH = MODULE["secret_path"]
KEYS = MODULE["INSTALL_KEYS"]
MARKER = MODULE["MARKER"]
GLOBALS = INITIALIZE.__globals__
PASSWORD = "synthetic-" + "a" * 32


@pytest.fixture
def base(tmp_path: Path) -> Path:
    root = tmp_path / "solidinvoice"
    root.mkdir(mode=0o700)
    (root / "data").mkdir(mode=0o700)
    return root


def bootstrap(base: Path) -> None:
    data = base / "data"
    (data / "solidinvoice.list.php").write_text(
        "<?php\n\nreturn [\n    'SOLIDINVOICE_BUILD_ID' => null,\n];\n"
    )
    for name in ("decrypt.private", "encrypt.public"):
        (data / f"solidinvoice.{name}.php").write_bytes(b"synthetic vault key")
    SECRET_PATH(data, "SOLIDINVOICE_BUILD_ID").write_bytes(b"synthetic build id")


def installed(base: Path) -> None:
    bootstrap(base)
    data = base / "data"
    for name in ("list", "decrypt.private", "encrypt.public"):
        (data / f"solidinvoice.{name}.php").write_bytes(b"synthetic vault file")
    for key in KEYS:
        SECRET_PATH(data, key).write_bytes(b"synthetic vault file")
    (data / "db").mkdir(exist_ok=True)
    (data / "db/solidinvoice.db").write_bytes(b"SQLite format 3\x00fixture")


def local_state(base: Path, *, finishing: bool = False) -> str:
    with patch.dict(GLOBALS, {"verify_base": lambda *_: None}):
        return str(STATE(base, os.getuid(), os.getuid(), finishing=finishing))


def test_fresh(base: Path) -> None:
    assert local_state(base) == "fresh"


def test_complete(base: Path) -> None:
    installed(base)
    assert local_state(base) == "installed"


@pytest.mark.parametrize(
    "kind", ["secret", "database", "empty-database", "attempt", "symlink", "vault-key"]
)
def test_partial_rejected(base: Path, kind: str) -> None:
    data = base / "data"
    if kind == "vault-key":
        (data / "solidinvoice.decrypt.private.php").write_bytes(b"partial")
    elif kind == "secret":
        SECRET_PATH(data, KEYS[0]).write_bytes(b"partial")
    elif kind in ("database", "empty-database"):
        (data / "db").mkdir()
        (data / "db/solidinvoice.db").write_bytes(b"x" if kind == "database" else b"")
    elif kind == "attempt":
        marker = base / ".cookscodeinc-solidinvoice-initialization"
        marker.write_bytes(MARKER)
        marker.chmod(0o600)
    else:
        SECRET_PATH(data, KEYS[0]).symlink_to("/dev/null")
    with pytest.raises(ValueError):
        local_state(base)


def test_invalid_database_rejected(base: Path) -> None:
    installed(base)
    (base / "data/db/solidinvoice.db").write_bytes(b"not SQLite")
    with pytest.raises(ValueError):
        local_state(base)


def test_existing_does_not_reset_credentials(base: Path) -> None:
    installed(base)
    with patch.dict(
        GLOBALS, {"installation_state": local_state, "runtime_id": lambda _: "a" * 64}
    ):
        assert INITIALIZE(base, 8765, {}) == "already-installed"


def test_stdin_only_and_success_evidence(base: Path) -> None:
    def fake_command(args: list[str], *, stdin: str | None = None, timeout: int) -> str:
        if args == ["restart", "a" * 64]:
            assert stdin is None and timeout == 90
            return "a" * 64
        assert PASSWORD not in " ".join(args)
        assert not any(a.startswith("--admin-password") for a in args)
        assert "--disable-telemetry" in args
        assert "--no-interaction" not in args
        assert stdin == PASSWORD + "\n"
        assert timeout == 180
        installed(base)
        return "Application installed successfully!"

    with patch.dict(
        GLOBALS,
        {
            "installation_state": local_state,
            "runtime_id": lambda _: "a" * 64,
            "command": fake_command,
        },
    ):
        assert (
            INITIALIZE(
                base, 8765, {"email": "admin@example.invalid", "password": PASSWORD}
            )
            == "initialized"
        )
    assert local_state(base) == "installed"


def test_missing_receipt_stops_and_prevents_retry(base: Path) -> None:
    with patch.dict(
        GLOBALS,
        {
            "installation_state": local_state,
            "runtime_id": lambda _: "a" * 64,
            "command": lambda *a, **k: "",
        },
    ):
        with pytest.raises(ValueError, match="receipt"):
            INITIALIZE(
                base, 8765, {"email": "admin@example.invalid", "password": PASSWORD}
            )
        with pytest.raises(ValueError, match="Partial"):
            INITIALIZE(
                base, 8765, {"email": "admin@example.invalid", "password": PASSWORD}
            )


@pytest.mark.parametrize("password", ["short", "a" * 30 + "\n", " " * 32])
def test_invalid_password_does_not_start_attempt(base: Path, password: str) -> None:
    with patch.dict(
        GLOBALS, {"installation_state": local_state, "runtime_id": lambda _: "a" * 64}
    ):
        with pytest.raises(ValueError):
            INITIALIZE(
                base, 8765, {"email": "admin@example.invalid", "password": password}
            )
    assert local_state(base) == "fresh"


def test_role_opt_in_secret_handling() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
    assert defaults["solidinvoice_initialize"] is False
    assert defaults["solidinvoice_admin_password"] == ""
    tasks = yaml.safe_load((ROLE / "tasks/configure/02_initialize.yml").read_text())
    assert tasks[0]["no_log"] is True
    command = tasks[0]["ansible.builtin.command"]
    assert "solidinvoice_admin_password" in command["stdin"]
    assert "solidinvoice_admin_password" not in str(command["argv"])
    restart = tasks[1]["community.docker.docker_compose_v2"]
    assert restart["state"] == "restarted" and restart["services"] == ["solidinvoice"]
    assert tasks[1]["when"] == "solidinvoice_initialization is changed"
    assert tasks[2]["ansible.builtin.uri"]["status_code"] == 200


def test_attempt_with_complete_looking_files_is_not_automatically_accepted(
    base: Path,
) -> None:
    installed(base)
    marker = base / ".cookscodeinc-solidinvoice-initialization"
    marker.write_bytes(MARKER)
    marker.chmod(0o600)
    with pytest.raises(ValueError, match="Partial"):
        local_state(base)


def test_normal_first_boot_is_fresh(base: Path) -> None:
    bootstrap(base)
    assert local_state(base) == "fresh"


@pytest.mark.parametrize(
    "kind", ["extra-secret", "missing-key", "extra-index", "attempt", "database"]
)
def test_bootstrap_does_not_allow_partial_installation(base: Path, kind: str) -> None:
    bootstrap(base)
    data = base / "data"
    if kind == "extra-secret":
        SECRET_PATH(data, KEYS[0]).write_bytes(b"partial")
    elif kind == "missing-key":
        (data / "solidinvoice.decrypt.private.php").unlink()
    elif kind == "extra-index":
        (data / "solidinvoice.list.php").write_text(
            "<?php return ['SOLIDINVOICE_BUILD_ID' => null, 'OTHER' => null];"
        )
    elif kind == "attempt":
        marker = base / ".cookscodeinc-solidinvoice-initialization"
        marker.write_bytes(MARKER)
        marker.chmod(0o600)
    elif kind == "database":
        (data / "db").mkdir()
        (data / "db/solidinvoice.db").write_bytes(b"SQLite format 3\x00fixture")
    with pytest.raises(ValueError):
        local_state(base)


def app_command(base: Path, env: dict[str, str]) -> Callable[..., str]:
    """Docker's answers for one reviewed application container with the given environment."""
    identity, image = "a" * 64, MODULE["IMAGE"]
    item = {
        "Id": identity,
        "Image": "sha256:image",
        "Config": {
            "Image": image,
            "User": "1000:1000",
            "Env": [f"{key}={value}" for key, value in env.items()],
            "Labels": {
                "com.docker.compose.project": MODULE["PROJECT"],
                "com.docker.compose.service": "solidinvoice",
                "com.docker.compose.project.working_dir": str(base),
                "com.docker.compose.oneoff": "False",
            },
        },
        "State": {"Running": True},
        "HostConfig": {
            "ReadonlyRootfs": True,
            "Privileged": False,
            "CapDrop": ["ALL"],
            "CapAdd": None,
            "SecurityOpt": ["no-new-privileges:true"],
            "PortBindings": {},
        },
        "NetworkSettings": {"Networks": {MODULE["PROJECT"] + "_invoice": {}}},
        "Mounts": [
            {
                "Type": "bind",
                "Source": str(base / "data"),
                "Destination": "/etc/solidinvoice",
                "RW": True,
            }
        ],
    }
    network = {
        "Internal": True,
        "Driver": "bridge",
        "Labels": {"com.docker.compose.project": MODULE["PROJECT"]},
    }

    def command(argv: list[str]) -> str:
        if argv[0] == "ps":
            return identity + "\n"
        if argv[0] == "inspect":
            return json.dumps([item])
        if argv[0] == "image":
            return json.dumps([{"Id": "sha256:image", "RepoDigests": [image]}])
        return json.dumps([network])

    return command


@pytest.mark.parametrize(
    ("written", "running", "accepted"),
    [
        (None, None, True),
        ("https://invoice.example.com", "https://invoice.example.com", True),
        (None, "https://invoice.example.com", False),
        ("https://invoice.example.com", "https://other.example.com", False),
        ("https://invoice.example.com", None, False),
    ],
)
def test_application_address_is_the_one_in_the_compose_file(
    tmp_path: Path, written: str | None, running: str | None, accepted: bool
) -> None:
    if written:
        line = f'      SOLIDINVOICE_APPLICATION_URL: "{written}"\n'
        (tmp_path / "compose.yml").write_text("    environment:\n" + line)
    env = {
        "HOME": "/etc/solidinvoice",
        "SOLIDINVOICE_CONFIG_DIR": "/etc/solidinvoice",
        "SOLIDINVOICE_ENV": "prod",
        "SOLIDINVOICE_DEBUG": "0",
    }
    if running:
        env["SOLIDINVOICE_APPLICATION_URL"] = running
    check = MODULE["runtime_id"]
    with patch.dict(check.__globals__, {"command": app_command(tmp_path, env)}):
        if accepted:
            assert check(tmp_path) == "a" * 64
        else:
            with pytest.raises(ValueError, match="application environment"):
                check(tmp_path)
