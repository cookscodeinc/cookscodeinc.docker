# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exercise the controller and Cubicle status boundary without real workers."""

import json
import runpy
import sys
from importlib import import_module
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "roles/paperclip/files"))
try:
    service = import_module("paperclip_controller.service")
    publisher = import_module("paperclip_controller.office_status")
finally:
    sys.path.pop(0)
CUBICLE = runpy.run_path(str(ROOT / "roles/cubicle/files/status_server.py"))
REGISTRY = {"private-agent": "private-project"}
ALIASES = {"private-agent": "probe-controller"}
DISPLAY = {
    "company": "Example office",
    "agents": {"probe-controller": {"name": "Controller probe", "role": "operations"}},
}
REQUEST = {"agentId": "private-agent", "runId": "private-run", "fixture": "synthetic"}


def test_committed_probe_is_sanitized_and_replay_does_not_refresh(
    tmp_path: Path,
) -> None:
    status = tmp_path / "status"
    status.mkdir(mode=0o755)
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    output = publisher.OfficeStatus(status, ALIASES)
    controller = service.Controller(state, REGISTRY, "a" * 64, output)
    try:
        with patch.object(publisher.time, "time", return_value=100):
            assert controller.probe(REQUEST)[0] == 200
        target = status / "observations.json"
        data = target.read_text()
        assert json.loads(data) == {
            "probe-controller": {"state": "succeeded", "observed_at": 100}
        }
        assert "private" not in data
        assert target.stat().st_mode & 0o777 == 0o644
        assert (
            CUBICLE["build_feed"](DISPLAY, json.loads(data), 100)["agents"][0]["status"]
            == "idle"
        )
        assert (
            CUBICLE["build_feed"](DISPLAY, json.loads(data), 131)["agents"][0]["status"]
            == "paused"
        )
        with patch.object(publisher.time, "time", return_value=140):
            assert controller.probe(REQUEST)[0] == 200
        assert target.read_text() == data
    finally:
        controller.close()
    reopened = service.Controller(
        state, REGISTRY, "a" * 64, publisher.OfficeStatus(status, ALIASES)
    )
    try:
        assert json.loads(target.read_text()) == {}
    finally:
        reopened.close()


@pytest.mark.parametrize(
    "aliases",
    [
        {"private-agent": "engineer"},
        {"private-agent": "probe-<script>"},
        {"private-agent": "probe-one", "other": "probe-one"},
    ],
)
def test_only_explicit_unique_probe_aliases(
    tmp_path: Path, aliases: dict[str, str]
) -> None:
    with pytest.raises(ValueError):
        publisher.OfficeStatus(tmp_path, aliases)


def test_unsafe_destination_preserved(tmp_path: Path) -> None:
    original = tmp_path / "unrelated"
    original.write_text("preserve")
    (tmp_path / "observations.json").symlink_to(original)
    with pytest.raises(ValueError, match="Unsafe"):
        publisher.OfficeStatus(tmp_path, ALIASES).open()
    assert original.read_text() == "preserve"


def test_unmapped_registry_is_rejected(tmp_path: Path) -> None:
    status = tmp_path / "status"
    status.mkdir()
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    output = publisher.OfficeStatus(status, {"unknown": "probe-unknown"})
    with pytest.raises(ValueError, match="registry"):
        service.Controller(state, REGISTRY, "a" * 64, output)


def test_second_publisher_cannot_clear_active_status(tmp_path: Path) -> None:
    status = tmp_path / "status"
    status.mkdir()
    first = publisher.OfficeStatus(status, ALIASES)
    second = publisher.OfficeStatus(status, ALIASES)
    first.open()
    try:
        contract = import_module("paperclip_controller.controller_run_contract")
        run = contract.Run(
            "private-run", "private-agent", "private-project", "digest", 100
        )
        first.publish(run)
        before = (status / "observations.json").read_bytes()
        with pytest.raises(BlockingIOError):
            second.open()
        assert (status / "observations.json").read_bytes() == before
    finally:
        first.close()
    second.open()
    try:
        assert json.loads((status / "observations.json").read_text()) == {}
    finally:
        second.close()
