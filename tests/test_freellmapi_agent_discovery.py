# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline verification of the read-only gateway boundary."""

import json
import os
import sys
from email.message import Message
from importlib import import_module
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib import error

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "roles/freellmapi/files"))
try:
    discovery = import_module("agent_discovery")
finally:
    sys.path.pop(0)

KEY = "sk-cp-" + "a" * 32


def test_private_key(tmp_path: Path) -> None:
    key = tmp_path / "key"
    key.write_text(KEY + "\n")
    key.chmod(0o600)
    assert discovery.read_token(key) == KEY
    key.chmod(0o644)
    with pytest.raises(ValueError):
        discovery.read_token(key)


def test_symlink_and_hardlink(tmp_path: Path) -> None:
    key = tmp_path / "key"
    key.write_text(KEY)
    key.chmod(0o600)
    link = tmp_path / "link"
    link.symlink_to(key)
    with pytest.raises(ValueError):
        discovery.read_token(link)
    os.link(key, tmp_path / "hard")
    with pytest.raises(ValueError):
        discovery.read_token(key)


@pytest.mark.parametrize("key", ["unified-key", "sk-cp-abc", KEY + "\n\n", "x" * 513])
def test_invalid_key(tmp_path: Path, key: str) -> None:
    file = tmp_path / "key"
    file.write_text(key)
    file.chmod(0o600)
    with pytest.raises(ValueError):
        discovery.read_token(file)


def test_ready_inventory() -> None:
    rows = [
        {"id": name, "execution_status": status}
        for name, status in [
            ("cloud/model", "ready"),
            ("auto", "ready"),
            ("Auto:fast", "ready"),
            ("fusion:panel", "ready"),
            ("local/model", "exhausted"),
            ("bad\nname", "ready"),
        ]
    ]
    assert discovery.clean_inventory({"data": rows}) == ["cloud/model"]


def test_duplicate_model() -> None:
    row = {"id": "cloud/model", "execution_status": "ready"}
    with pytest.raises(ValueError):
        discovery.clean_inventory({"data": [row, row]})


@pytest.mark.parametrize(
    "raw", [b"x" * (2 * 1024 * 1024 + 1), b'{"data":[],"data":[]}']
)
def test_bounded_and_unambiguous_response(raw: bytes) -> None:
    with patch.object(discovery.request, "build_opener") as build:
        response = MagicMock()
        response.__enter__.return_value.status = 200
        response.__enter__.return_value.read.return_value = raw
        build.return_value.open.return_value = response
        with pytest.raises(ValueError):
            discovery.inventory(KEY)


def test_get_only_no_proxy() -> None:
    with patch.object(discovery.request, "build_opener") as build:
        response = MagicMock()
        response.__enter__.return_value.status = 200
        response.__enter__.return_value.read.return_value = json.dumps(
            {"data": []}
        ).encode()
        build.return_value.open.return_value = response
        assert discovery.inventory(KEY) == []
        proxy, redirect = build.call_args.args
        assert proxy.proxies == {}
        assert isinstance(redirect, discovery.NoRedirect)
        req = build.return_value.open.call_args.args[0]
        assert req.get_method() == "GET"
        assert req.full_url == discovery.URL
        assert req.get_header("Authorization") == "Bearer " + KEY
        assert build.return_value.open.call_count == 1


def test_no_retry_on_auth_failure() -> None:
    with patch.object(discovery.request, "build_opener") as build:
        build.return_value.open.side_effect = error.HTTPError(
            discovery.URL, 401, "denied", Message(), None
        )
        with pytest.raises(error.HTTPError):
            discovery.inventory(KEY)
        assert build.return_value.open.call_count == 1


def test_redirect_denied() -> None:
    with pytest.raises(ValueError):
        discovery.NoRedirect().redirect_request(
            None, None, 302, "", {}, "http://example.invalid"
        )


def test_standalone_discovery_is_opt_in() -> None:
    play = yaml.safe_load(
        (ROOT / "playbooks/freellmapi_agent_discovery.yml").read_text()
    )[0]
    assert play["hosts"] == "localhost"
    assert play["become"] is False
    assert play["gather_facts"] is False
    block = play["tasks"][0]
    assert block["when"] == [
        "freellmapi_agent_discovery_approved | default(false) | bool",
        "not ansible_check_mode",
    ]
    assert block["block"][0]["no_log"] is True
    assert block["block"][0]["changed_when"] is False
