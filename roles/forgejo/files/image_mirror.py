# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keep pinned container images in Forgejo's container registry (entry point image_mirror).

Reads one JSON object on stdin:
  {"port": 3300, "admin_username": ..., "admin_password": ...,
   "reader": {"username": ..., "email": ..., "credential": "/etc/.../password", "team": ...},
   "skopeo": "/usr/bin/skopeo", "work_dir": "/var/tmp/...", "timeout": 7200,
   "free_path": "/var/lib/docker", "min_free_gib": 10,
   "mirrors": [{"owner": "org", "name": "image", "tag": "1.0", "source": "registry.example/group/image",
                "digest": "sha256:<64 hex>"}]}

For each image: when the registry already holds <owner>/<name>:<tag> with the pinned digest, nothing changes; a
different digest is an error (a tag is never overwritten). Otherwise the image is copied from its source by digest
with skopeo (every platform, digests preserved, so the stored digest equals the published one) and read back. The
restricted read-only account of the file mirror is kept and given read access to the packages of every owner listed,
and must be able to read each image. Credentials go to skopeo in a 0600 file inside a 0700 folder that is removed
afterwards, never on a command line.
Prints {"changed": bool, "reader_changed": bool, "images": [...]}; never prints a password.
"""

import base64
import hashlib
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

# The reader account, its team and the API client are the file mirror's: one reader for every mirrored package.
FILE_MIRROR = runpy.run_path(str(Path(__file__).with_name("file_mirror.py")))
Api = FILE_MIRROR["Api"]
ApiError = FILE_MIRROR["ApiError"]
require = FILE_MIRROR["require"]
validate_name = FILE_MIRROR["validate_name"]
enroll_reader = FILE_MIRROR["enroll_reader"]
grant_packages = FILE_MIRROR["grant_packages"]

DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
# Registry rules: lower-case path parts, a tag of at most 128 characters.
PART = r"[a-z0-9]+(?:[._-][a-z0-9]+)*"
NAME = re.compile(rf"^{PART}$")
TAG = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
SOURCE = re.compile(rf"^[a-z0-9]+(?:[.-][a-z0-9]+)*(?::[0-9]{{1,5}})?(?:/{PART})+$")
ABSENT = ("manifest unknown", "name unknown", "not found")
PASSED_ENVIRONMENT = ("PATH", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy")


def check_entry(entry: dict[str, Any]) -> dict[str, str]:
    unknown = set(entry) - {"owner", "name", "tag", "source", "digest"}
    require(not unknown, f"Unknown mirror settings {sorted(unknown)}")
    owner = validate_name(entry.get("owner"), "owner")
    name, tag = str(entry.get("name", "")), str(entry.get("tag", ""))
    source, digest = str(entry.get("source", "")), str(entry.get("digest", "")).lower()
    require(NAME.fullmatch(owner.lower()) is not None, f"{owner}: the registry needs a simple owner name")
    require(NAME.fullmatch(name) is not None, f"Invalid image name: {name!r}")
    require(TAG.fullmatch(tag) is not None, f"{name}: invalid tag {tag!r}")
    require(SOURCE.fullmatch(source) is not None, f"{name}:{tag}: source must be registry/path without a tag")
    require(DIGEST.fullmatch(digest) is not None, f"{name}:{tag}: digest must be sha256:<64 hex characters>")
    return {"owner": owner, "name": name, "tag": tag, "source": source, "digest": digest}


def write_authfile(folder: Path, registry: str, username: str, password: str) -> Path:
    """A containers auth file for one registry, readable by the owner only."""
    path = folder / f"auth-{username}.json"
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump({"auths": {registry: {"auth": token}}}, stream)
    return path


class Skopeo:
    """The two skopeo calls the mirror needs, against the local registry."""

    def __init__(self, program: str, registry: str, timeout: int) -> None:
        require(os.path.isabs(program) and os.access(program, os.X_OK), f"skopeo was not found at {program}")
        self.program = program
        self.registry = registry
        self.timeout = timeout
        self.environment = {key: os.environ[key] for key in PASSED_ENVIRONMENT if key in os.environ}

    def run(self, *arguments: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(  # noqa: S603 - a fixed program with checked arguments
            [self.program, *arguments],
            capture_output=True,
            timeout=self.timeout,
            env=self.environment,
            check=False,
        )

    def stored_digest(self, authfile: Path, entry: dict[str, str]) -> str | None:
        """The digest the registry holds for the tag (the hash of its manifest), or None when it holds nothing."""
        result = self.run(
            "inspect",
            "--raw",
            "--authfile",
            str(authfile),
            "--tls-verify=false",
            f"docker://{self.registry}/{entry['owner'].lower()}/{entry['name']}:{entry['tag']}",
        )
        if result.returncode == 0:
            require(bool(result.stdout), f"{entry['name']}:{entry['tag']}: the registry answered an empty manifest")
            return "sha256:" + hashlib.sha256(result.stdout).hexdigest()
        message = result.stderr.decode(errors="replace").strip()
        if any(text in message.lower() for text in ABSENT):
            return None
        raise ApiError(f"{entry['name']}:{entry['tag']}: skopeo inspect failed: {message[-500:]}")

    def preserves_digests(self) -> bool:
        """Whether this skopeo has --preserve-digests (older releases, such as Debian 12's, do not)."""
        result = self.run("copy", "--help")
        return result.returncode == 0 and b"--preserve-digests" in result.stdout

    def copy(self, authfile: Path, entry: dict[str, str]) -> None:
        # Without the option an old skopeo still copies each manifest as it is when nothing has to be converted;
        # either way the caller reads the tag back and stops unless its digest is the pinned one.
        strict = ["--preserve-digests"] if self.preserves_digests() else []
        result = self.run(
            "copy",
            "--all",
            *strict,
            "--dest-authfile",
            str(authfile),
            "--dest-tls-verify=false",
            f"docker://{entry['source']}@{entry['digest']}",
            f"docker://{self.registry}/{entry['owner'].lower()}/{entry['name']}:{entry['tag']}",
        )
        if result.returncode != 0:
            message = result.stderr.decode(errors="replace").strip()
            raise ApiError(f"{entry['name']}:{entry['tag']}: skopeo copy failed: {message[-500:]}")


def require_free_space(path: str, minimum_gib: int) -> None:
    if minimum_gib <= 0:
        return
    require(os.path.isdir(path), f"The folder to check for free space does not exist: {path}")
    free_gib = shutil.disk_usage(path).free / 1024**3
    require(
        free_gib >= minimum_gib,
        f"Only {free_gib:.1f} GiB free on {path}; the image mirror needs {minimum_gib} GiB before it copies",
    )


def mirror(config: dict[str, Any]) -> dict[str, Any]:
    port = int(config["port"])
    admin = Api(port, config["admin_username"], config["admin_password"])
    _, me = admin.json("GET", "/api/v1/user", {200})
    require(me.get("is_admin") is True, "The Forgejo account given is not an administrator")
    entries = [check_entry(entry) for entry in config["mirrors"]]
    keys = [(e["owner"].lower(), e["name"], e["tag"]) for e in entries]
    require(len(keys) == len(set(keys)), "An image tag is listed twice")
    registry = f"127.0.0.1:{port}"
    skopeo = Skopeo(str(config["skopeo"]), registry, int(config.get("timeout", 7200)))
    reader_cfg = config["reader"]
    password, reader_changed = enroll_reader(admin, port, reader_cfg)
    team = validate_name(reader_cfg["team"], "reader team")
    for owner in sorted({entry["owner"] for entry in entries}):
        reader_changed |= grant_packages(admin, owner, team, reader_cfg["username"])
    work_dir = Path(config["work_dir"])
    work_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    results = []
    folder = Path(tempfile.mkdtemp(prefix="image-mirror-auth.", dir=work_dir))
    try:
        admin_auth = write_authfile(folder, registry, config["admin_username"], config["admin_password"])
        reader_auth = write_authfile(folder, registry, reader_cfg["username"], password)
        for entry in entries:
            label = f"{entry['owner']}/{entry['name']}:{entry['tag']}"
            found = skopeo.stored_digest(admin_auth, entry)
            copied = False
            if found is not None:
                require(
                    found == entry["digest"],
                    f"{label}: the registry holds a different image for this tag; never overwritten, use a new tag",
                )
            else:
                require_free_space(str(config.get("free_path", "/")), int(config.get("min_free_gib", 0)))
                skopeo.copy(admin_auth, entry)
                found = skopeo.stored_digest(admin_auth, entry)
                require(
                    found == entry["digest"],
                    f"{label}: the registry did not keep the image with its pinned digest "
                    f"(it holds {found or 'nothing'}); remove that tag in Forgejo before the next run",
                )
                copied = True
            try:
                seen = skopeo.stored_digest(reader_auth, entry)
            except ApiError as error:
                raise ApiError(f"{label}: the reader account cannot read it ({error})") from error
            require(seen == entry["digest"], f"{label}: the reader account cannot read it")
            results.append({**entry, "copied": copied})
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    changed = reader_changed or any(item["copied"] for item in results)
    return {"changed": changed, "reader_changed": reader_changed, "images": results}


def main() -> int:
    try:
        print(json.dumps(mirror(json.load(sys.stdin))))
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        print(json.dumps({"failed": True, "msg": str(error)}))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
