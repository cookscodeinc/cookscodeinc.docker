# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exercise data-only relay safety and the exact renderer contract."""

import json
import os
import runpy
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

ROLE = Path(__file__).resolve().parents[1] / "roles/cubicle"
M = runpy.run_path(str(ROLE / "files/status_relay.py"))
RENDERER = runpy.run_path(str(ROLE / "files/status_server.py"))
REGISTRY = {
    "company": "Example office",
    "agents": {
        "engineer": {"name": "Engineer", "role": "engineering"},
        "reviewer": {"name": "Reviewer", "role": "security"},
    },
}


def write(path: Path, raw: bytes, mode: int = 0o600) -> None:
    path.write_bytes(raw)
    path.chmod(mode)


@pytest.fixture
def paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Path, Path]]:
    source, destination = tmp_path / "source", tmp_path / "destination"
    source.mkdir(mode=0o700)
    destination.mkdir(mode=0o755)
    destination.chmod(0o755)
    write(destination / "registry.json", json.dumps(REGISTRY).encode(), 0o644)
    # Simulate the root-owned hierarchy in an unprivileged fixture; preserve
    # the production final-directory, file, link, and mode checks.
    original = M["directory"]

    def fixture_directory(
        path: Path, uid: int, mode: int, *, trusted_parents: bool
    ) -> int:
        assert path in {source, destination}
        assert trusted_parents == (path == destination)
        return int(original(path, uid, mode, trusted_parents=False))

    monkeypatch.setitem(M["relay"].__globals__, "directory", fixture_directory)
    yield source, destination


def sample(state: str = "running", stamp: int = 100) -> bytes:
    return json.dumps({"engineer": {"state": state, "observed_at": stamp}}).encode()


def relay(paths: tuple[Path, Path], now: int = 100, *, clear: bool = False) -> Any:
    return M["relay"](
        M["RelayPaths"](*paths, os.getuid(), os.getuid()), now, clear=clear
    )


def test_fresh_stale_and_clear(paths: tuple[Path, Path]) -> None:
    source, destination = paths
    write(source / "observations.json", sample())
    assert relay(paths) == 1
    out = destination / "observations.json"
    assert out.stat().st_mode & 0o777 == 0o644
    feed = RENDERER["build_feed"](REGISTRY, json.loads(out.read_text()), 100)
    assert [a["status"] for a in feed["agents"]] == ["running", "paused"]
    before = out.stat()
    assert relay(paths, 130) == 1
    assert out.stat().st_ino == before.st_ino
    assert out.stat().st_mtime_ns == before.st_mtime_ns
    assert json.loads(out.read_text())["engineer"]["observed_at"] == 100
    assert relay(paths, 131) == 0
    assert json.loads(out.read_text()) == {}
    assert relay(paths, 100, clear=True) == 0


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b"[]",
        b"x" * 65537,
        b'{"unknown":{"state":"running","observed_at":100}}',
        b'{"engineer":{"state":"running","observed_at":100,"secret":"fixture"}}',
        b'{"engineer":{"state":"running","observed_at":true}}',
        b'{"engineer":{"state":"running","observed_at":101}}',
        b'{"engineer":{"state":"invented","observed_at":100}}',
        b'{"engineer":{},"engineer":{}}',
    ],
)
def test_invalid_source_clears(paths: tuple[Path, Path], raw: bytes) -> None:
    source, destination = paths
    write(source / "observations.json", sample())
    assert relay(paths) == 1
    write(source / "observations.json", raw)
    assert relay(paths) == 0
    assert json.loads((destination / "observations.json").read_text()) == {}


def test_source_size_boundary(paths: tuple[Path, Path]) -> None:
    source, destination = paths
    observations = source / "observations.json"
    limit = M["MAX_BYTES"]
    raw = sample().ljust(limit, b" ")
    assert len(raw) == limit
    assert json.loads(raw) == json.loads(raw + b" ")

    write(observations, raw)
    assert relay(paths) == 1

    write(observations, raw + b" ")
    assert relay(paths) == 0
    assert json.loads((destination / "observations.json").read_text()) == {}


def test_links_modes_and_fifo(paths: tuple[Path, Path]) -> None:
    source, destination = paths
    file = source / "observations.json"
    assert relay(paths) == 0
    write(file, sample(), 0o644)
    assert relay(paths) == 0
    file.unlink()
    file.symlink_to(destination / "registry.json")
    assert relay(paths) == 0
    file.unlink()
    os.mkfifo(file, 0o600)
    assert relay(paths) == 0
    file.unlink()
    write(file, sample())
    os.link(file, source / "other")
    assert relay(paths) == 0


def test_unsafe_destination(paths: tuple[Path, Path]) -> None:
    source, destination = paths
    write(source / "observations.json", sample())
    original = destination / "registry.json"
    before = original.read_bytes()
    (destination / "observations.json").symlink_to(original)
    with pytest.raises(ValueError, match="Unsafe observation destination"):
        relay(paths)
    assert original.read_bytes() == before


def test_registry_permissions(paths: tuple[Path, Path]) -> None:
    source, destination = paths
    write(source / "observations.json", sample())
    (destination / "registry.json").chmod(0o666)
    with pytest.raises(ValueError, match="Unsafe input file"):
        relay(paths)


def test_unsafe_ancestor(tmp_path: Path) -> None:
    # The fixture is deliberately under a shared/non-owned ancestor.
    with pytest.raises(ValueError, match="Unsafe destination ancestor"):
        M["directory"](tmp_path, os.getuid(), 0o700, trusted_parents=True)


def test_wrong_owner_or_symlink(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        M["directory"](tmp_path, os.getuid() + 1, 0o700, trusted_parents=False)
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(OSError):
        M["directory"](alias, os.getuid(), 0o700, trusted_parents=False)


def test_units_have_no_execution_path_for_source() -> None:
    service = (ROLE / "templates/status-relay.service.j2").read_text()
    assert "ExecStart=/usr/bin/python3 -I -B {{ cubicle_file.status_relay }}" in service
    assert "ProtectSystem=strict" in service
    assert "ProtectHome=read-only" in service
    assert "ReadWritePaths={{ cubicle_directory.status }}" in service
    assert "PrivateNetwork=yes" in service
    assert "NoNewPrivileges=yes" in service
    assert "CapabilityBoundingSet=CAP_DAC_READ_SEARCH" in service
    assert "/bin/sh" not in service and "/bin/bash" not in service
    timer = (ROLE / "templates/status-relay.timer.j2").read_text()
    assert "OnUnitActiveSec=5s" in timer
    assert "Unit=cookscodeinc-cubicle-status-relay.service" in timer


def test_relay_rejects_source_replaced_during_open(
    paths: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    source, destination = paths
    original = source / "observations.json"
    replacement = source / "replacement.json"
    write(original, sample())
    assert relay(paths) == 1
    write(replacement, sample())
    assert original.stat().st_ino != replacement.stat().st_ino
    source_identity = source.stat()
    real_open = os.open
    replaced = False

    def replace_then_open(
        path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None
    ) -> int:
        nonlocal replaced
        if not replaced and path == original.name and dir_fd is not None:
            directory_info = os.fstat(dir_fd)
            if (directory_info.st_dev, directory_info.st_ino) == (
                source_identity.st_dev,
                source_identity.st_ino,
            ):
                os.replace(replacement, original)
                replaced = True
        return real_open(path, flags, mode, dir_fd=dir_fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", replace_then_open)
        assert relay(paths) == 0
    assert replaced
    assert json.loads((destination / "observations.json").read_text()) == {}


def test_status_relay_follows_the_role_layout() -> None:
    """Owner review of #88 (2026-12-17): the status relay uses the configure directory like the normal pattern. The
    entry point only dispatches: checks in tasks/preflight/, install in tasks/configure/, stop in tasks/state/.
    """
    entry = yaml.safe_load(
        (ROLE / "tasks/status_relay.yml").read_text(encoding="utf-8")
    )
    assert [step["ansible.builtin.include_tasks"] for step in entry] == [
        "preflight/04_status_relay.yml",
        "configure/02_status_relay.yml",
        "state/stop_status_relay.yml",
    ]
    assert "when" not in entry[0]
    assert not (ROLE / "tasks/configure/status_relay.yml").exists()
    main = yaml.safe_load((ROLE / "tasks/main.yml").read_text(encoding="utf-8"))
    assert main[0]["ansible.builtin.include_tasks"] == "preflight/main.yml"
    assert not any("ansible.builtin.assert" in step for step in main)
