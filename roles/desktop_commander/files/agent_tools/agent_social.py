#!/usr/bin/env python3
"""Prepare reviewable company announcements without contacting social providers."""

# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later

import hashlib
import json
import sys
from typing import Any
from urllib.parse import urlsplit

PLATFORMS = {"facebook": 5000, "instagram": 2200, "linkedin": 3000, "x": 280}
LIMIT = 32768


def public_link(value: Any) -> bool:
    """Require an HTTPS URL without credentials or control characters."""
    if not isinstance(value, str) or len(value) > 2048:
        return False
    if any(ord(char) < 33 or ord(char) == 127 for char in value):
        return False
    try:
        url = urlsplit(value)
        return bool(
            url.scheme == "https"
            and url.hostname
            and "." in url.hostname
            and not url.username
            and not url.password
            and not url.fragment
            and url.port in (None, 443)
        )
    except ValueError:
        return False


def prepare(value: Any) -> dict[str, Any]:
    """Validate a platform-specific draft without silently truncating content."""
    if not isinstance(value, dict) or not {"platform", "text"} <= set(value):
        raise ValueError("Missing draft fields")
    if set(value) - {"platform", "text", "link", "image_url"}:
        raise ValueError("Unknown draft fields")
    platform = value["platform"]
    if not isinstance(platform, str) or platform not in PLATFORMS:
        raise ValueError("Unsupported platform")
    body = value["text"]
    if not isinstance(body, str) or not body.strip():
        raise ValueError("Missing draft text")
    if any((ord(c) < 32 and c not in "\n\t") or ord(c) == 127 for c in body):
        raise ValueError("Invalid draft text")
    if "link" in value and not public_link(value["link"]):
        raise ValueError("Invalid link")
    if "image_url" in value and not public_link(value["image_url"]):
        raise ValueError("Invalid image URL")
    if platform == "instagram" and "image_url" not in value:
        raise ValueError("Instagram image posts require an image URL")
    # Count URL text conservatively; X uses a more complex weighted counter.
    if "link" in value:
        body += "\n\n" + value["link"]
    length = (
        sum(2 if ord(c) > 0x10FF else 1 for c in body) if platform == "x" else len(body)
    )
    if length > PLATFORMS[platform]:
        raise ValueError("Draft exceeds configured platform limit")
    result = {"platform": platform, "text": body}
    if "image_url" in value:
        result["image_url"] = value["image_url"]
    canonical = json.dumps(
        result, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return {
        "status": "draft",
        "publication": "operator_review_required",
        "sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "draft": result,
    }


def main(args: list[str]) -> int:
    """Produce JSON on stdout; publishing is deliberately not a CLI operation."""
    if args != ["draft"]:
        print("Usage: agent-social draft < draft.json", file=sys.stderr)
        return 2
    try:
        raw = sys.stdin.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError("Input exceeds limit")
        result = prepare(json.loads(raw))
        print(json.dumps(result, ensure_ascii=False))
    except (ValueError, TypeError):
        print(
            "Invalid social draft; review platform, text and media requirements.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
