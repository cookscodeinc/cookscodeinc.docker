# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Put one built site of another repository (a Forgejo Actions artifact) into a live_site release.

Run by the live_site role (ansible.builtin.script) as root:

  extra_artifact.py --forgejo URL --user NAME --password-file FILE --repository OWNER/REPO --branch BRANCH
                    --artifact NAME --dest DIRECTORY --owner UID:GID

Reads the named artifact (one site.zip inside, like the "pages" artifact) of the newest successful push run of
pages.yml on that branch, with the restricted read-only identity (a web sign-in: Forgejo serves artifacts on its
web routes only). Unpacks it with the same checks as the application preview (no absolute or parent paths, no
links, no hidden names except .well-known, bounded size and count) into a new directory, then replaces DEST with it,
owner-only (directories 0700, files 0600) for UID:GID. With no such run or artifact, DEST is left as it is.
Prints one JSON line: {"changed": bool, "run": id or null, "reason": text}.
"""

import argparse
import base64
import http.cookiejar
import io
import json
import os
import shutil
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

MAX_SITE = 64 * 1024 * 1024
MAX_SITE_FILES = 10000


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class Forgejo:
    def __init__(
        self, base: str, username: str, password: str, repository: str
    ) -> None:
        self.base = base.rstrip("/")
        self.username, self.password, self.repository = username, password, repository
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            NoRedirect(),
            urllib.request.HTTPCookieProcessor(self.jar),
        )

    def api(self, path: str) -> Any:
        token = base64.b64encode(f"{self.username}:{self.password}".encode()).decode()
        request = urllib.request.Request(
            f"{self.base}/api/v1/repos/{self.repository}{path}",
            headers={"Authorization": "Basic " + token},
        )
        with self.opener.open(request, timeout=60) as response:
            return json.loads(response.read(8 * 1024 * 1024))

    def sign_in(self) -> None:
        with self.opener.open(self.base + "/user/login", timeout=30) as response:
            response.read(1024 * 1024)
        csrf = next(
            (cookie.value for cookie in self.jar if cookie.name == "_csrf"), None
        )
        fields = {"user_name": self.username, "password": self.password}
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Origin": self.base,
            "Referer": self.base + "/user/login",
            "Sec-Fetch-Site": "same-origin",
        }
        if csrf:
            fields["_csrf"] = csrf
            headers["X-CSRF-Token"] = csrf
        request = urllib.request.Request(
            self.base + "/user/login",
            data=urllib.parse.urlencode(fields).encode(),
            headers=headers,
        )
        try:
            with self.opener.open(request, timeout=30) as response:
                response.read(1024 * 1024)
        except urllib.error.HTTPError as error:
            if error.code not in (302, 303):
                raise

    def web(self, path: str) -> bytes:
        with self.opener.open(self.base + path, timeout=120) as response:
            data: bytes = response.read(MAX_SITE + 1)
        require(len(data) <= MAX_SITE, "Forgejo artifact too large")
        return data


def newest_pages_run(forgejo: Forgejo, branch: str) -> int | None:
    """The run id of the newest successful push run of pages.yml on the branch, or None."""
    runs = forgejo.api("/actions/runs").get("workflow_runs") or []
    candidates = [
        run
        for run in runs
        if run.get("workflow_id") == "pages.yml"
        and run.get("event") == "push"
        and run.get("prettyref") == branch
        and run.get("status") == "success"
    ]
    if not candidates:
        return None
    return int(max(candidates, key=lambda item: int(item["index_in_repo"]))["id"])


def extract_site(data: bytes, destination: Path) -> None:
    """The artifact holds exactly one site.zip; unpack it into destination (which must not exist)."""
    with zipfile.ZipFile(io.BytesIO(data)) as outer:
        require(
            outer.namelist() == ["site.zip"]
            and outer.infolist()[0].file_size <= MAX_SITE,
            "Unexpected artifact contents",
        )
        inner = outer.read("site.zip")
    destination.mkdir(mode=0o700)
    with zipfile.ZipFile(io.BytesIO(inner)) as archive:
        entries = archive.infolist()
        require(
            len(entries) <= MAX_SITE_FILES
            and sum(x.file_size for x in entries) <= MAX_SITE,
            "Site exceeds extraction limits",
        )
        seen = set()
        for entry in entries:
            path = PurePosixPath(entry.filename)
            mode = stat.S_IFMT(entry.external_attr >> 16)
            require(
                not path.is_absolute()
                and ".." not in path.parts
                and bool(path.parts)
                and "\\" not in entry.filename
                and path not in seen
                and not any(
                    part.startswith(".") and not (i == 0 and part == ".well-known")
                    for i, part in enumerate(path.parts)
                )
                and mode in (0, stat.S_IFREG, stat.S_IFDIR),
                f"Unsafe site archive path {entry.filename!r}",
            )
            seen.add(path)
            target = destination.joinpath(*path.parts)
            if entry.is_dir():
                target.mkdir(mode=0o700, parents=True, exist_ok=True)
                continue
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with archive.open(entry) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output)
            target.chmod(0o600)
    require((destination / "index.html").is_file(), "Missing site index")


def own(root: Path, uid: int, gid: int) -> None:
    """Owner-only for the site account: directories 0700, files 0600."""
    for directory, _, files in os.walk(root):
        os.chown(directory, uid, gid)
        os.chmod(directory, 0o700)
        for name in files:
            path = os.path.join(directory, name)
            os.chown(path, uid, gid)
            os.chmod(path, 0o600)


def replace(dest: Path, data: bytes, uid: int, gid: int) -> None:
    """Unpack beside DEST, then swap it in, so a failed unpack never leaves half a site."""
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fresh = dest.with_name(dest.name + ".new")
    old = dest.with_name(dest.name + ".old")
    for leftover in (fresh, old):
        if leftover.exists():
            shutil.rmtree(leftover)
    extract_site(data, fresh)
    own(fresh, uid, gid)
    if dest.exists():
        dest.rename(old)
    fresh.rename(dest)
    if old.exists():
        shutil.rmtree(old)


def main(argv: list[str] | None = None) -> dict[str, Any]:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for name in (
        "forgejo",
        "user",
        "password-file",
        "repository",
        "branch",
        "artifact",
        "dest",
        "owner",
    ):
        parser.add_argument("--" + name, required=True)
    arguments = parser.parse_args(argv)
    dest = Path(arguments.dest)
    require(
        dest.is_absolute() and ".." not in dest.parts, "DEST must be an absolute path"
    )
    uid, gid = (int(part) for part in arguments.owner.split(":"))
    password = Path(arguments.password_file).read_text(encoding="utf-8").strip()
    forgejo = Forgejo(arguments.forgejo, arguments.user, password, arguments.repository)
    run_id = newest_pages_run(forgejo, arguments.branch)
    if run_id is None:
        return {
            "changed": False,
            "run": None,
            "reason": "no successful pages.yml push run on the branch yet",
        }
    # The run it came from, beside DEST (outside the site): the same run is not fetched again.
    marker = dest.with_name(dest.name + ".run")
    if (
        dest.is_dir()
        and marker.is_file()
        and marker.read_text(encoding="utf-8").strip() == str(run_id)
    ):
        return {"changed": False, "run": run_id, "reason": "already the newest run"}
    forgejo.sign_in()
    try:
        data = forgejo.web(
            f"/{arguments.repository}/actions/runs/{run_id}/artifacts/{arguments.artifact}"
        )
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return {
                "changed": False,
                "run": run_id,
                "reason": "the newest run has no such artifact",
            }
        raise
    replace(dest, data, uid, gid)
    marker.write_text(f"{run_id}\n", encoding="utf-8")
    os.chown(marker, uid, gid)
    os.chmod(marker, 0o600)
    return {"changed": True, "run": run_id, "reason": "unpacked"}


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1:])))
