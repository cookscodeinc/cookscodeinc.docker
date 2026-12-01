# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exercise local integration tooling without real accounts or external requests."""

import json
import stat
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import patch

import pytest

TOOLS = (
    Path(__file__).resolve().parents[1] / "roles/desktop_commander/files/agent_tools"
)


@pytest.fixture
def modules(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[ModuleType, ModuleType, ModuleType]:
    """Import the portable modules using their normal sibling import layout."""
    monkeypatch.syspath_prepend(str(TOOLS))
    return (
        import_module("agent_connect"),
        import_module("agent_social"),
        import_module("operator_social_publish"),
    )


@pytest.fixture
def cloudflare() -> dict[str, str]:
    return {"account_id": "a" * 32, "api_token": "synthetic-token-123456789"}


@pytest.fixture
def meta() -> dict[str, str]:
    return {
        "account_id": "123456789012",
        "api_token": "synthetic-meta-token-123456789",
        "api_version": "v25.0",
    }


def test_cloudflare_configuration_is_private_verified_and_idempotent(
    modules: tuple[ModuleType, ModuleType, ModuleType],
    tmp_path: Path,
    cloudflare: dict[str, str],
) -> None:
    connect, _, _ = modules
    with patch.object(connect, "verify_cloudflare") as verify:
        assert connect.configure("cloudflare", cloudflare, tmp_path)
        assert not connect.configure("cloudflare", cloudflare, tmp_path)
    assert verify.call_count == 2
    path = tmp_path / ".config/cookscodeinc/cloudflare.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert connect.load("cloudflare", tmp_path) == cloudflare
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_rejected_token_does_not_replace_existing_credentials(
    modules: tuple[ModuleType, ModuleType, ModuleType],
    tmp_path: Path,
    cloudflare: dict[str, str],
) -> None:
    connect, _, _ = modules
    with patch.object(connect, "verify_cloudflare"):
        connect.configure("cloudflare", cloudflare, tmp_path)
    updated = dict(cloudflare, api_token="synthetic-invalid-token-123")
    with patch.object(connect, "verify_cloudflare", side_effect=ValueError("Rejected")):
        with pytest.raises(ValueError):
            connect.configure("cloudflare", updated, tmp_path)
    assert connect.load("cloudflare", tmp_path) == cloudflare


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o400])
def test_unsafe_file_permissions_are_rejected(
    modules: tuple[ModuleType, ModuleType, ModuleType],
    tmp_path: Path,
    cloudflare: dict[str, str],
    mode: int,
) -> None:
    connect, _, _ = modules
    path = connect.directory(tmp_path) / "cloudflare.json"
    path.write_text(json.dumps(cloudflare))
    path.chmod(mode)
    with pytest.raises(ValueError, match="Unsafe credential file"):
        connect.load("cloudflare", tmp_path)


def test_symlink_and_hardlink_credentials_are_rejected(
    modules: tuple[ModuleType, ModuleType, ModuleType],
    tmp_path: Path,
    cloudflare: dict[str, str],
) -> None:
    connect, _, _ = modules
    original = tmp_path / "original"
    original.write_text(json.dumps(cloudflare))
    original.chmod(0o600)
    path = connect.directory(tmp_path) / "cloudflare.json"
    path.symlink_to(original)
    with pytest.raises(OSError):
        connect.load("cloudflare", tmp_path)
    path.unlink()
    path.hardlink_to(original)
    with pytest.raises(ValueError):
        connect.load("cloudflare", tmp_path)


def test_unsafe_directory_is_rejected(
    modules: tuple[ModuleType, ModuleType, ModuleType], tmp_path: Path
) -> None:
    connect, _, _ = modules
    path = tmp_path / ".config"
    path.mkdir()
    path.chmod(0o777)
    with pytest.raises(ValueError, match="Unsafe credential directory"):
        connect.directory(tmp_path)


def test_cli_environment_uses_assigned_account(
    modules: tuple[ModuleType, ModuleType, ModuleType],
    cloudflare: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connect, _, _ = modules
    monkeypatch.setenv("CF_API_KEY", "unrelated-credential")
    monkeypatch.setenv("CF_API_TOKEN", "unrelated-token")
    env = connect.cloudflare_environment(cloudflare)
    assert env["CLOUDFLARE_ACCOUNT_ID"] == cloudflare["account_id"]
    assert env["CLOUDFLARE_API_TOKEN"] == cloudflare["api_token"]
    assert "CF_API_KEY" not in env
    assert "CF_API_TOKEN" not in env
    assert env["CF_SEND_TELEMETRY"] == "0"


def test_token_verification_uses_fixed_account_endpoint(
    modules: tuple[ModuleType, ModuleType, ModuleType], cloudflare: dict[str, str]
) -> None:
    connect, _, _ = modules
    with patch.object(
        connect,
        "request_json",
        return_value={"success": True, "result": {"status": "active"}},
    ) as request:
        connect.verify_cloudflare(cloudflare)
    assert request.call_args.args[0] == (
        "https://api.cloudflare.com/client/v4/accounts/"
        + cloudflare["account_id"]
        + "/tokens/verify"
    )
    assert request.call_args.args[1] == {
        "Authorization": "Bearer " + cloudflare["api_token"]
    }


@pytest.mark.parametrize(
    "response",
    [{}, {"success": False}, {"success": True, "result": {"status": "disabled"}}],
)
def test_inactive_tokens_fail_closed(
    modules: tuple[ModuleType, ModuleType, ModuleType],
    cloudflare: dict[str, str],
    response: dict[str, Any],
) -> None:
    connect, _, _ = modules
    with patch.object(connect, "request_json", return_value=response):
        with pytest.raises(ValueError):
            connect.verify_cloudflare(cloudflare)


def test_registrar_lookup_uses_only_availability_endpoint(
    modules: tuple[ModuleType, ModuleType, ModuleType],
) -> None:
    connect, _, _ = modules
    credential = {"api_key": "a" * 32, "api_secret": "b" * 32}
    with patch.object(
        connect, "request_json", return_value={"result": "available"}
    ) as request:
        assert connect.availability(credential, "Example.COM.") == {
            "result": "available"
        }
    assert (
        request.call_args.args[0]
        == "https://spaceship.dev/api/v1/domains/example.com/available"
    )
    assert request.call_args.args[1] == {
        "X-API-Key": credential["api_key"],
        "X-API-Secret": credential["api_secret"],
    }
    with patch.object(connect, "request_json") as request:
        with pytest.raises(ValueError):
            connect.availability(credential, "example.com/../orders")
        request.assert_not_called()


@pytest.mark.parametrize("platform", ["facebook", "instagram", "linkedin", "x"])
def test_drafts_are_stable_and_reviewable(
    modules: tuple[ModuleType, ModuleType, ModuleType], platform: str
) -> None:
    _, social, _ = modules
    content = {
        "platform": platform,
        "text": "A new release",
        "link": "https://example.com",
    }
    if platform == "instagram":
        content["image_url"] = "https://example.com/image.jpg"
    result = social.prepare(content)
    assert result["publication"] == "operator_review_required"
    assert len(result["sha256"]) == 64
    assert social.prepare(result["draft"]) == result


@pytest.mark.parametrize(
    "draft",
    [
        {"platform": "x", "text": "a" * 281},
        {"platform": "instagram", "text": "No image"},
        {
            "platform": "facebook",
            "text": "hello",
            "link": "https://user:secret@example.com/",
        },
        {
            "platform": "facebook",
            "text": "hello",
            "image_url": "http://example.com/image.jpg",
        },
        {"platform": "facebook", "text": "hello", "publish": True},
    ],
)
def test_invalid_drafts_are_rejected(
    modules: tuple[ModuleType, ModuleType, ModuleType], draft: dict[str, Any]
) -> None:
    _, social, _ = modules
    with pytest.raises(ValueError):
        social.prepare(draft)


def test_facebook_publication_uses_exact_reviewed_content_and_page(
    modules: tuple[ModuleType, ModuleType, ModuleType], meta: dict[str, str]
) -> None:
    _, social, publisher = modules
    artifact = social.prepare({"platform": "facebook", "text": "A release"})
    with patch.object(
        publisher,
        "graph",
        side_effect=[{"id": meta["account_id"]}, {"id": "123456789012_5678"}],
    ) as graph:
        result = publisher.publish(artifact, artifact["sha256"], meta)
    assert result == {"status": "published", "id": "123456789012_5678"}
    assert graph.call_args_list[1].args[1] == meta["account_id"] + "/feed"
    assert graph.call_args_list[1].args[2]["message"] == "A release"


def test_tampered_draft_and_wrong_account_never_publish(
    modules: tuple[ModuleType, ModuleType, ModuleType], meta: dict[str, str]
) -> None:
    _, social, publisher = modules
    artifact = social.prepare({"platform": "facebook", "text": "A release"})
    with patch.object(publisher, "graph") as graph:
        with pytest.raises(ValueError):
            publisher.publish(artifact, "0" * 64, meta)
        graph.assert_not_called()
    with patch.object(publisher, "graph", return_value={"id": "99999"}) as graph:
        with pytest.raises(ValueError):
            publisher.publish(artifact, artifact["sha256"], meta)
        assert graph.call_count == 1


def test_instagram_only_publishes_finished_media(
    modules: tuple[ModuleType, ModuleType, ModuleType], meta: dict[str, str]
) -> None:
    _, social, publisher = modules
    artifact = social.prepare(
        {
            "platform": "instagram",
            "text": "A release",
            "image_url": "https://example.com/image.jpg",
        }
    )
    with patch.object(
        publisher,
        "graph",
        side_effect=[
            {"id": meta["account_id"]},
            {"id": "56789"},
            {"status_code": "IN_PROGRESS"},
        ],
    ) as graph:
        assert publisher.publish(artifact, artifact["sha256"], meta) == {
            "status": "container_not_ready",
            "container_id": "56789",
        }
        assert graph.call_count == 3
    with patch.object(
        publisher,
        "graph",
        side_effect=[
            {"id": meta["account_id"]},
            {"id": "56789"},
            {"status_code": "FINISHED"},
            {"id": "98765"},
        ],
    ) as graph:
        assert publisher.publish(artifact, artifact["sha256"], meta) == {
            "status": "published",
            "id": "98765",
        }
        assert graph.call_args.args[2] == {"creation_id": "56789"}


@pytest.mark.parametrize("platform", ["x", "linkedin"])
def test_draft_only_services_never_call_api(
    modules: tuple[ModuleType, ModuleType, ModuleType],
    meta: dict[str, str],
    platform: str,
) -> None:
    _, social, publisher = modules
    artifact = social.prepare({"platform": platform, "text": "A release"})
    with patch.object(publisher, "graph") as graph:
        with pytest.raises(ValueError, match="draft-only"):
            publisher.publish(artifact, artifact["sha256"], meta)
        graph.assert_not_called()
