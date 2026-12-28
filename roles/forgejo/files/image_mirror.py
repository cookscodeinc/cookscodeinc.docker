# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keep pinned container images in Forgejo's container registry (entry point image_mirror).

Reads one JSON object on stdin:
  {"port": 3300, "admin_username": ..., "admin_password": ...,
   "reader": {"username": ..., "email": ..., "credential": "/etc/.../password", "team": ...},
   "skopeo": "/usr/bin/skopeo", "work_dir": "/var/tmp/...", "timeout": 7200,
   "free_path": "/var/lib/docker", "min_free_gib": 10,
   "mirrors": [{"owner": "org", "name": "image", "tag": "1.0", "source": "registry.example/group/image",
                "digest": "sha256:<64 hex>"},
               {"owner": "org", "name": "tool", "tag": "1.0-0123456",
                "build": {"repository": "org/tool-image", "commit": "<40 hex>"}}]}

For each image: when the registry already holds <owner>/<name>:<tag> with the pinned digest, nothing changes; a
different digest is an error (a tag is never overwritten). Otherwise the image is copied from its source by digest
with skopeo (every platform, digests preserved, so the stored digest equals the published one) and read back. The
restricted read-only account of the file mirror is kept and given read access to the packages of every owner listed,
and must be able to read each image.
An entry with build instead of source is made here when the registry lacks its tag: the repository on this Forgejo is
fetched at that commit, `make build ENGINE=docker PYTHON=<python> IMAGE=<local name> VERSION=<tag>` runs in it, and the result is copied.
With files in build (entries as in forgejo_file_mirrors) it also gets FILES=<folder with them>, from this Forgejo's file mirror.
Its tag holds the first seven characters of the commit, so another commit always is another tag. Credentials go to skopeo in a 0600 file inside a 0700 folder that is removed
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
import urllib.request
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
check_file = FILE_MIRROR["check_entry"]

DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
# Registry rules: lower-case path parts, a tag of at most 128 characters.
PART = r"[a-z0-9]+(?:[._-][a-z0-9]+)*"
NAME = re.compile(rf"^{PART}$")
TAG = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
SOURCE = re.compile(rf"^[a-z0-9]+(?:[.-][a-z0-9]+)*(?::[0-9]{{1,5}})?(?:/{PART})+$")
COMMIT = re.compile(r"^[0-9a-f]{40}$")
PYTHON = re.compile(r"^[A-Za-z0-9/._-]+$")
ABSENT = ("manifest unknown", "name unknown", "not found")
PASSED_ENVIRONMENT = ("PATH", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy")


def check_build(label: str, tag: str, build: Any) -> dict[str, Any]:
    """The repository and the commit an image is made from, and the mirrored files its build gets."""
    known = {"repository", "commit", "python", "files"}
    require(
        isinstance(build, dict) and {"repository", "commit"} <= set(build) <= known,
        f"{label}: build needs repository and commit",
    )
    repository, commit = str(build["repository"]), str(build["commit"])
    parts = repository.split("/")
    require(len(parts) == 2, f"{label}: the repository is written OWNER/NAME")
    for part in parts:
        validate_name(part, f"{label}: repository")
    require(COMMIT.fullmatch(commit) is not None, f"{label}: commit must be a whole commit of 40 characters")
    require(commit[:7] in tag, f"{label}: the tag must hold the first seven characters of the commit, {commit[:7]}")
    python = str(build.get("python", "python3"))
    require(PYTHON.fullmatch(python) is not None, f"{label}: python is the name or the path of a program")
    files = {"files": [check_file(file) for file in build["files"]]} if build.get("files") else {}
    return {"repository": repository, "commit": commit, "python": python} | files


def check_entry(entry: dict[str, Any]) -> dict[str, Any]:
    known = {"owner", "name", "tag"} | ({"build"} if "build" in entry else {"source", "digest"})
    unknown = set(entry) - known
    require(not unknown, f"Unknown mirror settings {sorted(unknown)}")
    owner = validate_name(entry.get("owner"), "owner")
    name, tag = str(entry.get("name", "")), str(entry.get("tag", ""))
    source, digest = str(entry.get("source", "")), str(entry.get("digest", "")).lower()
    require(NAME.fullmatch(owner.lower()) is not None, f"{owner}: the registry needs a simple owner name")
    require(NAME.fullmatch(name) is not None, f"Invalid image name: {name!r}")
    require(TAG.fullmatch(tag) is not None, f"{name}: invalid tag {tag!r}")
    if "build" in entry:
        build = check_build(f"{name}:{tag}", tag, entry["build"])
        return {"owner": owner, "name": name, "tag": tag, "build": build}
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
            [self.program, *arguments], capture_output=True, timeout=self.timeout, env=self.environment, check=False
        )

    def stored_digest(self, authfile: Path, entry: dict[str, Any]) -> str | None:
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

    def copy_archive(self, authfile: Path, entry: dict[str, Any], archive: Path) -> None:
        """Put an image that was built here into the registry."""
        result = self.run(
            "copy",
            "--dest-authfile",
            str(authfile),
            "--dest-tls-verify=false",
            f"docker-archive:{archive}",
            f"docker://{self.registry}/{entry['owner'].lower()}/{entry['name']}:{entry['tag']}",
        )
        if result.returncode != 0:
            message = result.stderr.decode(errors="replace").strip()
            raise ApiError(f"{entry['name']}:{entry['tag']}: skopeo copy failed: {message[-500:]}")

    def copy(self, authfile: Path, entry: dict[str, Any]) -> None:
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


def last_words(said: str) -> str:
    """Of a long output what somebody needs to repair it without asking again: the lines with an error, and the end."""
    lines = said.strip().splitlines()
    end = "\n".join(lines)[-6000:]
    errors = [
        line.strip()[:300] for line in lines if re.search(r"error|not found|no matching|denied", line, re.IGNORECASE)
    ]
    errors = [line for line in dict.fromkeys(errors) if line not in end][:20]
    return "\n".join([*errors, "[...]", end]) if errors else end


def require_build_tools(label: str, python: str) -> None:
    """What `make build` needs on this host, named before anything is fetched."""
    missing = [name for name in ("git", "make", "docker", python) if shutil.which(name) is None]
    require(not missing, f"{label} cannot be built here, not installed: {', '.join(missing)}")
    checks = {"docker does not answer": ["docker", "version"]}
    checks[f"{python} makes no virtual environment (its venv package)"] = [python, "-c", "import ensurepip, venv"]
    for what, command in checks.items():
        result = subprocess.run(command, capture_output=True, timeout=60, check=False)  # noqa: S603 - fixed programs
        said = (result.stdout + result.stderr).decode(errors="replace").strip()
        require(result.returncode == 0, f"{label} cannot be built here, {what}: {said[-500:]}")


def mirrored_files(origin: str, token: str, files: list[dict[str, Any]], folder: Path) -> None:
    """The files of a build from this Forgejo's file mirror, checked, so the build needs no sign-in and no other site."""
    folder.mkdir()
    for file in files:
        path = f"api/packages/{file['owner']}/generic/{file['package']}/{file['version']}/{file['file']}"
        request = urllib.request.Request(origin + path, headers={"Authorization": f"Basic {token}"})  # noqa: S310
        try:
            with urllib.request.urlopen(request, timeout=600) as answer:  # noqa: S310 - this host's own Forgejo
                data = answer.read()
        except OSError as error:
            raise ApiError(f"{file['file']}: not in the file mirror (tag forgejo_file_mirror): {error}") from error
        require(hashlib.sha256(data).hexdigest() == file["sha256"], f"{file['file']}: the mirror holds another file")
        (folder / file["file"]).write_bytes(data)


def build_image(config: dict[str, Any], entry: dict[str, Any], folder: Path) -> Path:
    """Make the image from its repository at its commit; the archive of the result, inside folder."""
    label = f"{entry['name']}:{entry['tag']}"
    made = f"image-mirror-build/{entry['name']}"
    code, archive = folder / "code", folder / "image.tar"
    timeout = int(config.get("timeout", 7200))
    environment = {key: os.environ[key] for key in PASSED_ENVIRONMENT if key in os.environ}
    environment |= {"HOME": str(folder), "TMPDIR": str(folder), "GIT_TERMINAL_PROMPT": "0"}
    # The sign-in is in git's environment for the one fetch, never on a command line and never in the build.
    token = base64.b64encode(f"{config['admin_username']}:{config['admin_password']}".encode()).decode()
    origin = f"http://127.0.0.1:{int(config['port'])}/"
    signed_in = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"http.{origin}.extraHeader",
        "GIT_CONFIG_VALUE_0": f"Authorization: Basic {token}",
    }

    def step(what: str, arguments: list[str], more: dict[str, str] | None = None) -> None:
        result = subprocess.run(  # noqa: S603 - fixed programs with checked arguments
            arguments, capture_output=True, timeout=timeout, env=environment | (more or {}), check=False
        )
        if result.returncode != 0:
            raise ApiError(
                f"{label}: {what} failed: {last_words((result.stdout + result.stderr).decode(errors='replace'))}"
            )

    build = entry["build"]
    require_build_tools(label, build["python"])
    step("git init", ["git", "init", "-q", str(code)])
    fetch = [
        "git",
        "-C",
        str(code),
        "fetch",
        "-q",
        "--depth",
        "1",
        f"{origin}{build['repository']}.git",
        build["commit"],
    ]
    step("fetching the commit", fetch, signed_in)
    if "files" in build:
        mirrored_files(origin, token, build["files"], folder / "files")
    step("git checkout", ["git", "-C", str(code), "checkout", "-q", "FETCH_HEAD"])
    step(
        "make build",
        [
            "make",
            "-C",
            str(code),
            "build",
            "ENGINE=docker",
            f"PYTHON={build['python']}",
            f"IMAGE={made}",
            f"VERSION={entry['tag']}",
            *([f"FILES={folder / 'files'}"] if "files" in build else []),
        ],
    )
    try:
        step("saving the image", ["docker", "save", "-o", str(archive), f"{made}:{entry['tag']}"])
    finally:
        step("removing the local name", ["docker", "image", "rm", f"{made}:{entry['tag']}"])
    return archive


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
            if found is not None and "build" in entry:
                pass  # The tag names the commit, and a tag is never overwritten.
            elif found is not None:
                require(
                    found == entry["digest"],
                    f"{label}: the registry holds a different image for this tag; never overwritten, use a new tag",
                )
            else:
                require_free_space(str(config.get("free_path", "/")), int(config.get("min_free_gib", 0)))
                if "build" in entry:
                    place = Path(tempfile.mkdtemp(prefix="image-mirror-build.", dir=work_dir))
                    try:
                        skopeo.copy_archive(admin_auth, entry, build_image(config, entry, place))
                    finally:
                        shutil.rmtree(place, ignore_errors=True)
                else:
                    skopeo.copy(admin_auth, entry)
                found = skopeo.stored_digest(admin_auth, entry)
                require(
                    found is not None and found == entry.get("digest", found),
                    f"{label}: the registry did not keep the image with its pinned digest "
                    f"(it holds {found or 'nothing'}); remove that tag in Forgejo before the next run",
                )
                copied = True
            try:
                seen = skopeo.stored_digest(reader_auth, entry)
            except ApiError as error:
                raise ApiError(f"{label}: the reader account cannot read it ({error})") from error
            require(seen == found, f"{label}: the reader account cannot read it")
            results.append({**entry, "digest": found, "copied": copied})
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
