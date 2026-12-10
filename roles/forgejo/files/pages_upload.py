# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Upload a static site using the local Forgejo legacy artifact protocol."""

import base64
import hashlib
import json
import os
import sys
import tempfile
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

LIMIT = 64 * 1024 * 1024


def upload(root: Path) -> None:
    """Upload one bounded archive with the required per-chunk checksum."""
    runtime = os.environ["ACTIONS_RUNTIME_URL"].rstrip("/")
    token = os.environ["ACTIONS_RUNTIME_TOKEN"]
    run = int(os.environ["GITHUB_RUN_ID"])
    base = f"{runtime}/_apis/pipelines/workflows/{run}/artifacts"
    origin = urllib.parse.urlsplit(runtime)

    def request(
        method: str,
        url: str,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        return urllib.request.urlopen(
            urllib.request.Request(
                url,
                data=data,
                method=method,
                headers={"Authorization": "Bearer " + token, **(headers or {})},
            ),
            timeout=60,
        )

    if not (root / "index.html").is_file():
        raise ValueError("Missing site index")
    with tempfile.TemporaryFile() as archive:
        total = 0
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as output:
            for path in sorted(root.rglob("*")):
                if path.is_symlink():
                    raise ValueError("Site contains a symbolic link")
                if path.is_file():
                    total += path.stat().st_size
                    if total > LIMIT:
                        raise ValueError("Site exceeds size limit")
                    output.write(path, path.relative_to(root).as_posix())
        archive.seek(0)
        data = archive.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("Archive exceeds size limit")
    with request(
        "POST",
        base + "?api-version=6.0-preview",
        json.dumps({"Type": "actions_storage", "Name": "pages"}).encode(),
        {"Content-Type": "application/json"},
    ) as response:
        target = urllib.parse.urlsplit(json.load(response)["fileContainerResourceUrl"])
    if not target.path.startswith(urllib.parse.urlsplit(base).path + "/"):
        raise ValueError("Unexpected artifact upload path")
    url = urllib.parse.urlunsplit(
        (origin.scheme, origin.netloc, target.path, "itemPath=pages/site.zip", "")
    )
    checksum = base64.b64encode(
        hashlib.md5(data, usedforsecurity=False).digest()
    ).decode()
    with request(
        "PUT",
        url,
        data,
        {
            "Content-Type": "application/octet-stream",
            "Content-Range": f"bytes 0-{len(data)-1}/{len(data)}",
            "x-actions-results-md5": checksum,
        },
    ):
        pass
    with request(
        "PATCH",
        base + "?artifactName=pages&api-version=6.0-preview",
        json.dumps({"Size": len(data)}).encode(),
        {"Content-Type": "application/json"},
    ):
        pass


if __name__ == "__main__":
    upload(Path(sys.argv[1]))
