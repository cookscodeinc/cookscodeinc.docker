# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keep pinned files in Forgejo's generic package registry (entry point file_mirror).

Reads one JSON object on stdin:
  {"port": 3300, "admin_username": ..., "admin_password": ...,
   "reader": {"username": ..., "email": ..., "credential": "/etc/.../password", "team": ...},
   "work_dir": "/var/tmp/...", "timeout": 7200,
   "mirrors": [{"owner": "org", "package": "name", "version": "1.0", "file": "name.iso", "sha256": "...",
                "url": "https://..." or "source": "/absolute/path"}]}

For each file: when the registry already holds it with the pinned SHA-256, nothing changes; a different SHA-256 is
an error (a version is never overwritten). Otherwise the file comes from "source" (a local file, for downloads a
person has to make by hand) or from "url" (fetched with a plain client), is checked against the pinned SHA-256,
uploaded, and read back. A restricted read-only account (password in a root-only file) is kept and given read
access to the packages of every owner listed, so hosts can download without an administrator login.
Prints {"changed": bool, "reader_changed": bool, "files": [...]}; never prints a password.
"""

import json
import os
import re
import runpy
import secrets
import stat
import sys
import urllib.request
from pathlib import Path
from typing import Any

API = runpy.run_path(str(Path(__file__).with_name("forgejo_api.py")))
Api = API["Api"]
ApiError = API["ApiError"]
require = API["require"]
validate_name = API["validate_name"]
sha256_file = API["sha256_file"]
CHUNK = API["CHUNK"]

SHA256 = re.compile(r"^[0-9a-f]{64}$")
# Owner of the reader credential (root on a real host; the tests point it at their own user).
OWNER_UID = 0


def check_entry(entry: dict[str, Any]) -> dict[str, Any]:
    unknown = set(entry) - {
        "owner",
        "package",
        "version",
        "file",
        "sha256",
        "url",
        "source",
    }
    require(not unknown, f"Unknown mirror settings {sorted(unknown)}")
    clean = {
        key: validate_name(entry.get(key), key)
        for key in ("owner", "package", "version", "file")
    }
    sha = str(entry.get("sha256", "")).lower()
    require(
        SHA256.fullmatch(sha) is not None,
        f"{clean['file']}: sha256 must be 64 hex characters",
    )
    clean["sha256"] = sha
    has_url, has_source = bool(entry.get("url")), bool(entry.get("source"))
    require(
        has_url != has_source, f"{clean['file']}: give exactly one of url and source"
    )
    if has_url:
        require(
            re.match(r"^https?://[^\s/]+/\S*$", entry["url"]) is not None,
            f"{clean['file']}: invalid url",
        )
        clean["url"] = entry["url"]
    else:
        require(
            os.path.isabs(entry["source"]),
            f"{clean['file']}: source must be an absolute path",
        )
        clean["source"] = entry["source"]
    return clean


def write_secret(path: Path, secret: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(secret)
        os.fchown(stream.fileno(), OWNER_UID, -1)
        os.fchmod(stream.fileno(), 0o600)


def enroll_reader(admin: Any, port: int, reader: dict[str, Any]) -> tuple[str, bool]:
    """Create or verify the restricted reader; returns (password, changed)."""
    username = validate_name(reader["username"], "reader username")
    path = Path(reader["credential"])
    require(
        path.is_absolute() and path.parent.is_dir(),
        "The reader credential needs an existing absolute folder",
    )
    status, _ = admin.json("GET", f"/api/v1/users/{username}", {200, 404})
    changed = False
    if path.exists() or path.is_symlink():
        info = path.lstat()
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == OWNER_UID
            and stat.S_IMODE(info.st_mode) == 0o600,
            f"{path} must be a regular file owned by root with mode 0600",
        )
        require(
            status == 200,
            f"{path} exists but the account {username} does not; recover by hand",
        )
        password = path.read_text(encoding="utf-8").strip()
    else:
        require(
            status == 404,
            f"The account {username} exists without {path}; recover by hand",
        )
        password = secrets.token_urlsafe(48)
        admin.json(
            "POST",
            "/api/v1/admin/users",
            {201},
            {
                "username": username,
                "email": reader["email"],
                "password": password,
                "source_id": 0,
                "login_name": username,
                "admin": False,
                "restricted": True,
                "must_change_password": False,
                "visibility": "private",
            },
        )
        write_secret(path, password)
        changed = True
    _, me = Api(port, username, password).json("GET", "/api/v1/user", {200})
    require(
        me.get("login") == username and not me.get("is_admin") and me.get("restricted"),
        "Reader is not restricted",
    )
    return password, changed


def grant_packages(admin: Any, owner: str, team_name: str, username: str) -> bool:
    """Give the reader read access to an organization's packages through one team."""
    status, _ = admin.json("GET", f"/api/v1/orgs/{owner}", {200, 404})
    require(status == 200, f"{owner}: mirrors must belong to an existing organization")
    _, teams = admin.json("GET", f"/api/v1/orgs/{owner}/teams?limit=50", {200})
    team = next((item for item in teams or [] if item.get("name") == team_name), None)
    changed = False
    if team is None:
        _, team = admin.json(
            "POST",
            f"/api/v1/orgs/{owner}/teams",
            {201},
            {
                "name": team_name,
                "description": "Read-only access to mirrored packages (forgejo file_mirror).",
                "permission": "read",
                "units": ["repo.packages"],
                "units_map": {"repo.packages": "read"},
                "includes_all_repositories": False,
                "can_create_org_repo": False,
            },
        )
        changed = True
    require(
        team.get("permission") in ("read", "none")
        or team.get("units_map", {}).get("repo.packages") == "read",
        f"{owner}/{team_name}: the team must be read-only",
    )
    status, _ = admin.json(
        "GET", f"/api/v1/teams/{team['id']}/members/{username}", {200, 404}
    )
    if status == 404:
        admin.json("PUT", f"/api/v1/teams/{team['id']}/members/{username}", {204})
        changed = True
    return changed


def stored(api: Any, entry: dict[str, Any]) -> dict[str, Any] | None:
    path = f"/api/v1/packages/{entry['owner']}/generic/{entry['package']}/{entry['version']}/files"
    status, files = api.json("GET", path, {200, 404})
    if status == 404:
        return None
    return next(
        (item for item in files or [] if item.get("name") == entry["file"]), None
    )


def fetch(entry: dict[str, Any], work_dir: Path, timeout: int) -> Path:
    """Download a URL into work_dir and check it; a plain client, as bot checks refuse browser-like ones."""
    work_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    part = work_dir / f"{entry['sha256']}.part"
    part.unlink(missing_ok=True)
    request = urllib.request.Request(
        entry["url"], headers={"User-Agent": "cookscodeinc-file-mirror"}
    )
    with (
        urllib.request.urlopen(request, timeout=timeout) as response,
        part.open("wb") as stream,
    ):
        for block in iter(lambda: response.read(CHUNK), b""):
            stream.write(block)
    if sha256_file(part) != entry["sha256"]:
        part.unlink(missing_ok=True)
        raise ApiError(
            f"{entry['file']}: the download from {entry['url']} does not match the pinned sha256"
        )
    return part


def local_source(entry: dict[str, Any]) -> Path:
    path = Path(entry["source"])
    require(
        path.is_file() and not path.is_symlink(),
        f"{entry['file']}: {path} is missing or not a regular file",
    )
    require(
        sha256_file(path) == entry["sha256"],
        f"{entry['file']}: {path} does not match the pinned sha256",
    )
    return path


def mirror(config: dict[str, Any]) -> dict[str, Any]:
    port = int(config["port"])
    admin = Api(port, config["admin_username"], config["admin_password"])
    _, me = admin.json("GET", "/api/v1/user", {200})
    require(
        me.get("is_admin") is True, "The Forgejo account given is not an administrator"
    )
    entries = [check_entry(entry) for entry in config["mirrors"]]
    keys = [(e["owner"], e["package"], e["version"], e["file"]) for e in entries]
    require(len(keys) == len(set(keys)), "A file is listed twice")
    reader_cfg = config["reader"]
    password, reader_changed = enroll_reader(admin, port, reader_cfg)
    team = validate_name(reader_cfg["team"], "reader team")
    for owner in sorted({entry["owner"] for entry in entries}):
        reader_changed |= grant_packages(admin, owner, team, reader_cfg["username"])
    reader = Api(port, reader_cfg["username"], password)
    timeout = int(config.get("timeout", 7200))
    work_dir = Path(config["work_dir"])
    results = []
    for entry in entries:
        found = stored(admin, entry)
        uploaded = False
        if found is not None:
            require(
                str(found.get("sha256", "")).lower() == entry["sha256"],
                f"{entry['file']}: the registry holds a different file for this version; never overwritten, "
                "use a new version",
            )
        else:
            source = (
                local_source(entry)
                if "source" in entry
                else fetch(entry, work_dir, timeout)
            )
            try:
                path = f"/api/packages/{entry['owner']}/generic/{entry['package']}/{entry['version']}/{entry['file']}"
                status = admin.upload(path, source, timeout)
                require(status == 201, f"{entry['file']}: upload answered {status}")
            finally:
                if "url" in entry:
                    source.unlink(missing_ok=True)
            found = stored(admin, entry)
            require(
                found is not None
                and str(found.get("sha256", "")).lower() == entry["sha256"],
                f"{entry['file']}: the registry did not keep the uploaded file intact",
            )
            uploaded = True
        require(
            stored(reader, entry) is not None,
            f"{entry['file']}: the reader account cannot see it",
        )
        results.append(
            {
                "owner": entry["owner"],
                "package": entry["package"],
                "version": entry["version"],
                "file": entry["file"],
                "sha256": entry["sha256"],
                "uploaded": uploaded,
            }
        )
    changed = reader_changed or any(item["uploaded"] for item in results)
    return {"changed": changed, "reader_changed": reader_changed, "files": results}


def main() -> int:
    try:
        print(json.dumps(mirror(json.load(sys.stdin))))
    except (ValueError, KeyError, OSError) as error:
        print(json.dumps({"failed": True, "msg": str(error)}))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
