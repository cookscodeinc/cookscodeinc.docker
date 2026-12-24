# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Test the packaged gateway pilot with no real HTTP or provider credentials."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "roles/freellmapi/files"))
try:
    pilot = import_module("agent_acceptance")
finally:
    sys.path.pop(0)

TOKEN = "sk-cp-" + "a" * 32
ROUTE = "example/fixture"
MODEL = "example:fixture"
CONFIG = "a" * 64


def review() -> Any:
    return pilot.Review(MODEL, ROUTE, True, True, True)


def response_fixture() -> Mock:
    factory = Mock()
    response = factory.return_value.getresponse.return_value
    response.status = 200
    response.getheaders.return_value = [
        ("Content-Type", "application/json; charset=utf-8"),
        ("X-Routed-Via", ROUTE),
        ("X-FreeLLM-Cache", "OFF"),
    ]
    response.read.return_value = json.dumps(
        {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": '{"answer":714}'},
                }
            ]
        }
    ).encode()
    return factory


def manifest_data() -> dict[str, Any]:
    return {
        "schema": 1,
        "model": MODEL,
        "route": ROUTE,
        "reviewed_at": 990,
        "expires_at": 1030,
        "provider_policy_sha256": "b" * 64,
        "gateway_configuration_sha256": CONFIG,
        "all_reachable_routes_free_only": True,
        "provider_data_use_approved": True,
        "synthetic_request_approved": True,
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("model", "auto:fast"),
        ("model", "fixture"),
        ("model", "other:fixture"),
        ("model", "custom:fixture"),
        ("all_reachable_routes_free_only", False),
        ("provider_data_use_approved", False),
        ("synthetic_request_approved", "true"),
        ("expires_at", 1000),
        ("reviewed_at", 1001),
        ("expires_at", 5000),
        ("gateway_configuration_sha256", "c" * 64),
        ("schema", True),
        ("prompt", "arbitrary prompt"),
    ],
)
def test_review_rejects_untrusted_fields(field: str, value: Any) -> None:
    data = manifest_data()
    data[field] = value
    with pytest.raises(ValueError):
        pilot.parse_manifest(json.dumps(data).encode(), 1000, CONFIG)


def test_valid_review() -> None:
    record = pilot.parse_manifest(json.dumps(manifest_data()).encode(), 1000, CONFIG)
    assert record.review == review()
    assert record.expires_at == 1030


def test_private_files_and_budget(tmp_path: Path) -> None:
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    file = directory / "review"
    file.write_text("{}")
    file.chmod(0o600)
    assert pilot.read_private(file) == b"{}"
    key = directory / "key"
    key.write_text(TOKEN + "\n")
    key.chmod(0o600)
    assert pilot.read_token(key) == TOKEN
    for path, reader in ((key, pilot.read_token), (file, pilot.read_private)):
        path.chmod(0o644)
        with pytest.raises(ValueError):
            reader(path)
        path.chmod(0o600)
        link = directory / (path.name + ".link")
        link.symlink_to(path)
        with pytest.raises(ValueError):
            reader(link)
    ledger = pilot.PilotLedger(directory / "runs.sqlite3")
    assert (directory / "runs.sqlite3").stat().st_mode & 0o777 == 0o600
    ledger.reserve("interrupted")
    restarted = pilot.PilotLedger(directory / "runs.sqlite3")
    with pytest.raises(ValueError):
        restarted.reserve("interrupted")
    restarted.reserve("second")
    with pytest.raises(ValueError):
        restarted.reserve("third")


def test_concurrent_budget_and_transport(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    ledger = pilot.PilotLedger(tmp_path / "runs.sqlite3")

    def reserve(index: int) -> bool:
        try:
            ledger.reserve("run" + str(index))
        except ValueError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(reserve, range(16))) == 2

    factory = response_fixture()
    transport = pilot.build_transport(review(), TOKEN, factory)

    def send(index: int) -> bool:
        try:
            pilot.acceptance(review(), transport)
        except ValueError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(send, range(16))) == 1
    factory.assert_called_once()


def test_exact_request_and_verified_result(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    ledger = pilot.PilotLedger(tmp_path / "runs.sqlite3")
    factory = response_fixture()
    transport = pilot.build_transport(review(), TOKEN, factory)
    result = pilot.dispatch(ledger, "one", review(), transport)
    assert result["verified"] is True
    assert result["worker_authorized"] is False
    assert result["billing_guarantee"] is False
    factory.assert_called_once_with("freellmapi", 3001, 20)
    method, path, body, headers = factory.return_value.request.call_args.args
    assert (method, path) == ("POST", "/v1/chat/completions")
    assert json.loads(body) == pilot.request_body(review())
    assert json.loads(body)["max_tokens"] == 128
    assert headers["Authorization"] == "Bearer " + TOKEN
    factory.return_value.close.assert_called_once()
    with pytest.raises(ValueError):
        pilot.dispatch(ledger, "one", review(), transport)
    factory.assert_called_once()


@pytest.mark.parametrize("status", [302, 401, 429, 500])
def test_error_no_retry(status: int) -> None:
    factory = response_fixture()
    response = factory.return_value.getresponse.return_value
    response.status = status
    transport = pilot.build_transport(review(), TOKEN, factory)
    for _ in range(2):
        with pytest.raises(ValueError):
            pilot.acceptance(review(), transport)
    factory.assert_called_once()
    response.read.assert_not_called()
    factory.return_value.close.assert_called_once()


@pytest.mark.parametrize(
    "header,value",
    [
        ("x-routed-via", "other/fixture"),
        ("x-fallback-attempts", "1"),
        ("x-fallback-trail", "other/fixture"),
        ("content-encoding", "gzip"),
        ("content-length", str(16385)),
    ],
)
def test_invalid_headers(header: str, value: str) -> None:
    factory = response_fixture()
    response = factory.return_value.getresponse.return_value
    response.getheaders.return_value.append((header, value))
    with pytest.raises(ValueError):
        pilot.acceptance(review(), pilot.build_transport(review(), TOKEN, factory))
    factory.return_value.close.assert_called_once()


@pytest.mark.parametrize(
    "content",
    ['{"answer":715}', '{"answer":714,"answer":714}', "code", '{"answer":714.0}'],
)
def test_invalid_answers(content: str) -> None:
    factory = response_fixture()
    response = factory.return_value.getresponse.return_value
    data = json.loads(response.read.return_value)
    data["choices"][0]["message"]["content"] = content
    response.read.return_value = json.dumps(data).encode()
    with pytest.raises(ValueError):
        pilot.acceptance(review(), pilot.build_transport(review(), TOKEN, factory))


def test_timeout_consumes_budget(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    ledger = pilot.PilotLedger(tmp_path / "runs.sqlite3")
    factory = response_fixture()
    factory.return_value.getresponse.side_effect = TimeoutError
    transport = pilot.build_transport(review(), TOKEN, factory)
    with pytest.raises(TimeoutError):
        pilot.dispatch(ledger, "one", review(), transport)
    with pytest.raises(ValueError):
        pilot.dispatch(
            ledger, "one", review(), pilot.build_transport(review(), TOKEN, factory)
        )
    factory.assert_called_once()


def test_approval_gate_no_io() -> None:
    with (
        patch.object(
            sys,
            "argv",
            [
                "fixture",
                "--run-id",
                "one",
                "--configuration-sha256",
                CONFIG,
                "--controller-account",
                "agent",
            ],
        ),
        patch.object(pilot, "read_private") as read,
        patch.object(pilot, "live_connection") as connect,
    ):
        assert pilot.main() == 1
        read.assert_not_called()
        connect.assert_not_called()


def test_packaged_playbook_opt_in() -> None:
    play = yaml.safe_load(
        (ROOT / "playbooks/freellmapi_agent_acceptance.yml").read_text()
    )[0]
    assert play["hosts"] == "localhost"
    assert play["become"] is False
    assert play["gather_facts"] is False
    assert play["tasks"][0]["when"] == [
        "freellmapi_agent_acceptance_approved | default(false) | bool",
        "not ansible_check_mode",
    ]
    assert play["tasks"][0]["block"][1]["no_log"] is True


def test_install_review_is_idempotent_and_preserves_ledger(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    raw = json.dumps(manifest_data()).encode()
    ledger = pilot.PilotLedger(tmp_path / "freellmapi-pilot.sqlite3")
    ledger.reserve("already-reserved")
    with patch.object(pilot, "live_connection") as connect:
        first = pilot.install_review(tmp_path, raw, 1000, CONFIG)
        second = pilot.install_review(tmp_path, raw, 1000, CONFIG)
        assert first["changed"] is True
        assert second["changed"] is False
        assert first["review_sha256"] == second["review_sha256"]
        assert first["inference_performed"] is False
        connect.assert_not_called()
    assert (tmp_path / "freellmapi-pilot-review.json").stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError):
        ledger.reserve("already-reserved")
    with pytest.raises(ValueError):
        pilot.install_review(tmp_path, raw, 1030, CONFIG)
    assert (tmp_path / "freellmapi-pilot-review.json").read_bytes() == raw


def test_review_rejects_unsafe_existing_file(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    other = tmp_path / "other"
    other.write_bytes(b"unchanged")
    (tmp_path / "freellmapi-pilot-review.json").symlink_to(other)
    with pytest.raises(ValueError):
        pilot.install_review(
            tmp_path, json.dumps(manifest_data()).encode(), 1000, CONFIG
        )
    assert other.read_bytes() == b"unchanged"


def test_review_playbook_opt_in() -> None:
    play = yaml.safe_load((ROOT / "playbooks/freellmapi_agent_review.yml").read_text())[
        0
    ]
    assert play["hosts"] == "localhost"
    assert play["become"] is False
    assert play["gather_facts"] is False
    assert play["tasks"][0]["when"] == [
        "freellmapi_agent_review_approved | default(false) | bool",
        "not ansible_check_mode",
    ]
    command = play["tasks"][0]["block"][1]
    assert command["no_log"] is True
    assert "--install-reviewed-manifest" in command["ansible.builtin.command"]["argv"]
    assert "--controller-account" in command["ansible.builtin.command"]["argv"]


@pytest.mark.parametrize(
    "status, category",
    [
        (429, "rate_limit"),
        (401, "authentication"),
        (403, "authentication"),
        (502, "upstream_unavailable"),
        (302, "http_rejected"),
    ],
)
def test_bounded_http_diagnostics(status: int, category: str) -> None:
    factory = response_fixture()
    response = factory.return_value.getresponse.return_value
    response.status = status
    transport = pilot.build_transport(review(), TOKEN, factory)
    with pytest.raises(pilot.ResponseRejectedError) as error:
        pilot.acceptance(review(), transport)
    assert str(error.value) == category
    response.read.assert_not_called()
    with pytest.raises(ValueError):
        pilot.acceptance(review(), transport)
    factory.assert_called_once()


@pytest.mark.parametrize(
    "header, value, category",
    [
        ("X-Routed-Via", "unapproved/fixture", "header_duplicate"),
        ("X-Fallback-Attempts", "1", "fallback"),
        ("Content-Encoding", "gzip", "encoding"),
        ("Content-Length", "1", "response_size"),
    ],
)
def test_bounded_header_diagnostics(header: str, value: str, category: str) -> None:
    factory = response_fixture()
    factory.return_value.getresponse.return_value.getheaders.return_value.append(
        (header, value)
    )
    with pytest.raises(pilot.ResponseRejectedError, match="^" + category + "$"):
        pilot.acceptance(review(), pilot.build_transport(review(), TOKEN, factory))


@pytest.mark.parametrize(
    "usage", [None, {}, {"completion_tokens": True}, {"completion_tokens": 129}]
)
def test_invalid_reported_usage(usage: Any) -> None:
    factory = response_fixture()
    response = factory.return_value.getresponse.return_value
    data = json.loads(response.read.return_value)
    data["usage"] = usage
    response.read.return_value = json.dumps(data).encode()
    with pytest.raises(pilot.ResponseRejectedError, match=r"^usage$"):
        pilot.acceptance(review(), pilot.build_transport(review(), TOKEN, factory))


def test_diagnostic_never_contains_generated_text(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    ledger = pilot.PilotLedger(tmp_path / "runs.sqlite3")
    factory = response_fixture()
    response = factory.return_value.getresponse.return_value
    data = json.loads(response.read.return_value)
    data["choices"][0]["message"]["content"] = "private fixture text"
    response.read.return_value = json.dumps(data).encode()
    with pytest.raises(pilot.ResponseRejectedError) as error:
        pilot.dispatch(
            ledger, "one", review(), pilot.build_transport(review(), TOKEN, factory)
        )
    assert str(error.value) == "invalid_evidence"
    assert error.value.__suppress_context__
    with pytest.raises(ValueError):
        ledger.reserve("one")
    assert b"private fixture text" not in (tmp_path / "runs.sqlite3").read_bytes()
