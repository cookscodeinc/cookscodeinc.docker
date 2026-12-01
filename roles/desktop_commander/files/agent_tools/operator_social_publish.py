#!/usr/bin/env python3
"""Publish one explicitly reviewed Meta draft from an isolated operator environment."""

# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later

import hmac
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from agent_connect import NoRedirect, load, validate
from agent_social import LIMIT, prepare

HOST = "https://graph.facebook.com"


def graph(
    credentials: dict[str, str],
    route: str,
    data: dict[str, str] | None = None,
    query: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Use the official fixed API host, bearer authentication and bounded replies."""
    url = HOST + "/" + credentials["api_version"] + "/" + route
    if query:
        url += "?" + urlencode(query)
    request = Request(
        url,
        headers={
            "Authorization": "Bearer " + credentials["api_token"],
            "Content-Type": "application/x-www-form-urlencoded",
        },
        data=urlencode(data).encode("utf-8") if data is not None else None,
        method="POST" if data is not None else "GET",
    )
    try:
        with build_opener(NoRedirect()).open(request, timeout=20) as response:
            raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError("Oversized provider response")
        result = json.loads(raw)
        if not isinstance(result, dict) or "error" in result:
            raise ValueError("Provider rejected operation")
        return result
    except (URLError, OSError, ValueError) as error:
        raise ValueError(
            "Provider request failed; reconcile before retrying"
        ) from error


def identifier(value: Any) -> str:
    """Validate the provider's returned object identifier before reusing it."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+(?:_[0-9]+)?", value):
        raise ValueError("Unexpected provider object identifier")
    return value


def publish(
    artifact: Any, approved_digest: str, credentials: dict[str, str]
) -> dict[str, str]:
    """Validate the exact approved content and publish to the assigned account only."""
    if not isinstance(artifact, dict) or set(artifact) != {
        "status",
        "publication",
        "sha256",
        "draft",
    }:
        raise ValueError("Invalid review artifact")
    reviewed = prepare(artifact["draft"])
    if reviewed != artifact or not hmac.compare_digest(
        reviewed["sha256"], approved_digest
    ):
        raise ValueError("Draft differs from approved content")
    draft = reviewed["draft"]
    platform = draft["platform"]
    if platform not in {"facebook", "instagram"}:
        raise ValueError("Platform is draft-only")
    checked = validate(platform, credentials)
    account = checked["account_id"]
    if platform == "facebook":
        # A Page access token identifies the Page, not a personal profile.
        identity = graph(checked, "me", query={"fields": "id"})
        if identity.get("id") != account:
            raise ValueError("Facebook Page identity mismatch")
        if "image_url" in draft:
            result = graph(
                checked,
                account + "/photos",
                {
                    "url": draft["image_url"],
                    "caption": draft["text"],
                    "published": "true",
                },
            )
        else:
            result = graph(
                checked,
                account + "/feed",
                {"message": draft["text"], "published": "true"},
            )
        return {"status": "published", "id": identifier(result.get("id"))}
    # Instagram professional account connected to a Facebook Page.
    identity = graph(checked, account, query={"fields": "id"})
    if identity.get("id") != account:
        raise ValueError("Instagram account identity mismatch")
    created = graph(
        checked,
        account + "/media",
        {"image_url": draft["image_url"], "caption": draft["text"]},
    )
    container = identifier(created.get("id"))
    state = graph(checked, container, query={"fields": "status_code"})
    if state.get("status_code") != "FINISHED":
        return {"status": "container_not_ready", "container_id": container}
    result = graph(checked, account + "/media_publish", {"creation_id": container})
    return {"status": "published", "id": identifier(result.get("id"))}


def main(args: list[str]) -> int:
    """Require the exact reviewed digest; never accept tokens on the command line."""
    if (
        len(args) != 2
        or args[0] != "publish"
        or not re.fullmatch(r"[a-f0-9]{64}", args[1])
    ):
        print(
            "Usage: operator_social_publish.py publish APPROVED_SHA256", file=sys.stderr
        )
        return 2
    try:
        raw = sys.stdin.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError("Review artifact exceeds limit")
        artifact = json.loads(raw)
        if not isinstance(artifact, dict) or not isinstance(
            artifact.get("draft"), dict
        ):
            raise ValueError("Invalid review artifact")
        platform = artifact["draft"].get("platform")
        if platform not in ("facebook", "instagram"):
            raise ValueError("Platform is draft-only")
        result = publish(artifact, args[1], load(platform, Path.home()))
        print(json.dumps(result))
        return 0 if result["status"] == "published" else 1
    except (ValueError, OSError, TypeError, KeyError):
        print(
            "Publication not confirmed. Reconcile with the provider before retrying.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
