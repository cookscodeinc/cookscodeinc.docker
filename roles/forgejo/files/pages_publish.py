# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Publish only successful protected-branch static artifacts to local sites."""

import base64
import http.client
import http.cookiejar
import io
import json
import os
import re
import runpy
import shutil
import stat
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

LIMIT = 64 * 1024 * 1024
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
SHA = re.compile(r"[0-9a-f]{40}")

CLIENT = runpy.run_path(str(Path(__file__).with_name("pages_client.py")))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never send authorization to another origin."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def read(
    opener: urllib.request.OpenerDirector, base: str, auth: str, path: str
) -> bytes:
    """Make a bounded authenticated request without following redirects."""
    with opener.open(
        urllib.request.Request(base + path, headers={"Authorization": auth}), timeout=60
    ) as response:
        data = response.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("Response exceeds size limit")
    return bytes(data)


def unpack(data: bytes, destination: Path) -> None:
    """Reject archive traversal, special files, duplicate paths and excess size."""
    with zipfile.ZipFile(io.BytesIO(data)) as outer:
        if outer.namelist() != ["site.zip"] or outer.infolist()[0].file_size > LIMIT:
            raise ValueError("Unexpected artifact contents")
        inner = outer.read("site.zip")
    with zipfile.ZipFile(io.BytesIO(inner)) as archive:
        entries = archive.infolist()
        if len(entries) > 10000 or sum(x.file_size for x in entries) > LIMIT:
            raise ValueError("Site exceeds extraction limits")
        seen = set()
        for entry in entries:
            path = PurePosixPath(entry.filename)
            mode = stat.S_IFMT(entry.external_attr >> 16)
            if (
                path.is_absolute()
                or ".." in path.parts
                or not path.parts
                or "\\" in entry.filename
                or path in seen
                or any(
                    part.startswith(".") and not (i == 0 and part == ".well-known")
                    for i, part in enumerate(path.parts)
                )
                or mode not in (0, stat.S_IFREG, stat.S_IFDIR)
            ):
                raise ValueError("Unsafe site archive path")
            seen.add(path)
            target = destination.joinpath(*path.parts)
            if entry.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)
        if not (destination / "index.html").is_file():
            raise ValueError("Missing site index")


def session(base: str, username: str, password: str) -> urllib.request.OpenerDirector:
    """Authenticate to the web artifact route using a restricted account."""
    jar = http.cookiejar.CookieJar(CLIENT["LocalCookies"](base))
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        NoRedirect(),
        urllib.request.HTTPCookieProcessor(jar),
    )
    with opener.open(base + "/user/login", timeout=30) as response:
        response.read(1024 * 1024)
    csrf = next((cookie.value for cookie in jar if cookie.name == "_csrf"), None)
    fields = {"user_name": username, "password": password}
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Origin": base,
        "Referer": base + "/user/login",
        "Sec-Fetch-Site": "same-origin",
    }
    if csrf:
        fields["_csrf"] = csrf
        headers["X-CSRF-Token"] = csrf
    payload = urllib.parse.urlencode(fields).encode()
    try:
        with opener.open(
            urllib.request.Request(
                base + "/user/login",
                data=payload,
                headers=headers,
            ),
            timeout=30,
        ) as response:
            response.read(1024 * 1024)
    except urllib.error.HTTPError as error:
        if error.code not in (302, 303):
            raise
    return opener


def publish(config: dict[str, Any], password: str) -> list[str]:
    """Refresh configured sites; retain last verified version on failure.

    A site that fails does not stop the others. Returns one line for each that failed.
    """
    base = config["base"].rstrip("/")
    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+", base):
        raise ValueError("Forgejo must be loopback")
    auth = (
        "Basic "
        + base64.b64encode((config["username"] + ":" + password).encode()).decode()
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    web = session(base, config["username"], password)
    state = Path(config["state"])
    aliases = set()
    for site in config["sites"]:
        repo, alias = site["repository"], site["alias"]
        if not REPO.fullmatch(repo) or any(p in (".", "..") for p in repo.split("/")):
            raise ValueError("Invalid repository")
        if (
            not LABEL.fullmatch(alias)
            or alias in aliases
            or site.get("branch", "main") not in ("main", "master", "develop")
        ):
            raise ValueError("Invalid or duplicate site alias")
        aliases.add(alias)
    failed = []
    for site in config["sites"]:
        try:
            publish_site(site, opener, web, base, auth, state)
        except (
            OSError,
            ValueError,
            KeyError,
            zipfile.BadZipFile,
            http.client.HTTPException,
        ) as error:
            failed.append(f"{site['alias']} ({site['repository']}): failed: {error}")
    return failed


def publish_site(  # noqa: PLR0913, PLR0917
    site: dict[str, Any],
    opener: urllib.request.OpenerDirector,
    web: urllib.request.OpenerDirector,
    base: str,
    auth: str,
    state: Path,
) -> None:
    """Publish the site that the branch's current revision built, when it is not published yet."""
    repo, alias = site["repository"], site["alias"]
    root = "/api/v1/repos/" + repo
    branch = site.get("branch", "main")
    head = json.loads(read(opener, base, auth, root + "/branches/" + branch))["commit"][
        "id"
    ]
    if not SHA.fullmatch(head):
        raise ValueError("Invalid branch head")
    run = CLIENT["newest_pages_run"](opener, base + root, auth, branch, head)
    if run is None:
        return
    index = int(run["index_in_repo"])
    # Forgejo 15 artifact handlers resolve the global action run ID,
    # unlike the human-facing run page which resolves its repository index.
    run_id = int(run["id"])
    link = state / alias
    version = state / f"{alias}-{head}-{index}"
    if link.is_symlink() and link.resolve() == version:
        return
    data = read(web, base, "", f"/{repo}/actions/runs/{run_id}/artifacts/pages")
    with tempfile.TemporaryDirectory(dir=state) as scratch:
        stage = Path(scratch) / "site"
        stage.mkdir(mode=0o755)
        unpack(data, stage)
        if (
            json.loads(read(opener, base, auth, root + "/branches/" + branch))[
                "commit"
            ]["id"]
            != head
        ):
            return
        if not version.exists():
            stage.rename(version)
        pending = Path(scratch) / "current"
        pending.symlink_to(version.name)
        os.replace(pending, link)
    for old in state.glob(f"{alias}-*"):
        if old != version and re.fullmatch(
            rf"{re.escape(alias)}-[0-9a-f]{{40}}-[0-9]+", old.name
        ):
            shutil.rmtree(old)


if __name__ == "__main__":
    failures = publish(
        json.loads(Path(sys.argv[1]).read_text()), Path(sys.argv[2]).read_text().strip()
    )
    if failures:
        sys.exit("\n".join(failures))
