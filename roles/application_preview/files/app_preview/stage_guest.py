# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build and promote application revisions inside the isolated preview guest.

Runs as root through one exact sudo rule, as the forced command of the host staging key.
Input on stdin: one JSON header line, then (for "deploy") exactly "size" bytes of the
Forgejo source archive (tar.gz) of that revision, then "site_size" bytes of the built site
(the Forgejo "pages" artifact) for an application that needs one, then each of "extras" in order
(built sites from other repositories, each unpacked into its configured path of the build context).
Output: one JSON result line.

  {"action": "deploy", "alias": "<alias>", "revision": "<40 hex>", "size": N, "site_size": M,
   "extras": [{"path": "<relative path>", "size": K}]}
  {"action": "rollback", "alias": "<alias>"}   switch back to the previous revision and hold it
  {"action": "status", "alias": "<alias>"}

stage.json lists the applications under "apps". A request without "alias" means the first
one (an older host program, or an older one-application stage.json). Each application keeps
its own history in /var/lib/cookscodeinc-app-preview/<alias>/; the single history.json of the
one-application layout moves into the first application's directory.

The build never uses the network: the only base image is the digest-verified offline copy,
and the source Dockerfile must still name exactly that pinned base. An application that keeps its
data outside its own image can name it ("data"):

  {"path": "/data", "source": "example-data", "samples": [{"path": "list.json", "content": "[]"}]}

The folder "source" of the source archive goes to "path" in the container, read only, as a layer of
its own. A revision without that folder gets the samples there instead.

"secret_files" lists paths in the container, for example ["/run/app/password"]. Their contents are
not known here: they are files on the guest that the manager below mounts read only.

Promotion goes through cookscodeinc.docker.application_preview, which probes the candidate
before switching and keeps the previous container for rollback.
"""

import fcntl
import hashlib
import io
import json
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

CONFIG = Path("/etc/cookscodeinc-app-preview/stage.json")
STATE = Path("/var/lib/cookscodeinc-app-preview")
MANAGER = "/opt/cookscodeinc-application-preview/application_preview.py"
# An application's data may travel in the source archive.
MAX_ARCHIVE = 1024 * 1024 * 1024
MAX_SITE = 64 * 1024 * 1024
MAX_SITE_FILES = 10000
MAX_FILES = 5000
KEEP_REVISIONS = 3
REVISION = re.compile(r"[0-9a-f]{40}")
ALIAS = re.compile(r"[a-z][a-z0-9-]{0,30}")
TMPFS = re.compile(r"/[a-z0-9][a-z0-9_/-]{0,62}")
# Where an extra artifact goes inside the build context: relative, no dot-segments, never _site.
EXTRA_PATH = re.compile(
    r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}(/[A-Za-z0-9_][A-Za-z0-9_-]{0,63}){0,3}"
)
MAX_EXTRAS = 10
# An absolute path in the container, and the path of a sample below the data folder.
CONTAINER_PATH = re.compile(r"(/[a-z0-9][a-z0-9_-]{0,62}){1,4}")
SAMPLE_PATH = re.compile(
    r"[A-Za-z0-9_][A-Za-z0-9._-]{0,63}(/[A-Za-z0-9_][A-Za-z0-9._-]{0,63}){0,4}"
)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def run(*argv: str, stdin: str | None = None, timeout: int = 900) -> str:
    result = subprocess.run(
        argv, input=stdin, capture_output=True, text=True, timeout=timeout, check=False
    )
    if result.returncode:
        tail = (result.stderr or result.stdout).strip().splitlines()[-5:]
        raise ValueError(
            f"{argv[0]} {argv[1] if len(argv) > 1 else ''} failed: " + " | ".join(tail)
        )
    return result.stdout


def valid_data(data: Any) -> bool:
    """No data at all, or a path in the container with a source folder, samples or both."""
    if data == {}:
        return True
    if not isinstance(data, dict) or not set(data) <= {"path", "source", "samples"}:
        return False
    source, samples = data.get("source", ""), data.get("samples", [])
    return (
        isinstance(data.get("path"), str)
        and CONTAINER_PATH.fullmatch(data["path"]) is not None
        and isinstance(source, str)
        and (source == "" or EXTRA_PATH.fullmatch(source) is not None)
        and isinstance(samples, list)
        and bool(source or samples)
        and all(
            isinstance(sample, dict)
            and set(sample) == {"path", "content"}
            and isinstance(sample["path"], str)
            and SAMPLE_PATH.fullmatch(sample["path"]) is not None
            and isinstance(sample["content"], str)
            for sample in samples
        )
        and len({sample["path"] for sample in samples}) == len(samples)
    )


def applications(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Every application, each merged with the shared settings (the base image)."""
    shared = {key: value for key, value in config.items() if key != "apps"}
    apps = [dict(shared, **app) for app in config["apps"]]
    aliases = [app.get("alias") for app in apps]
    require(
        len(apps) > 0
        and all(isinstance(alias, str) and ALIAS.fullmatch(alias) for alias in aliases)
        and len(set(aliases)) == len(aliases),
        "Every application needs its own valid alias",
    )
    for app in apps:
        app.setdefault("dockerfile", "docker/Dockerfile")
        require(valid_data(app.get("data") or {}), "Invalid data settings")
        secrets = app.get("secret_files", [])
        require(
            isinstance(secrets, list)
            and all(
                isinstance(p, str) and CONTAINER_PATH.fullmatch(p) for p in secrets
            ),
            "Invalid secret file paths",
        )
        require(app.get("site_artifact", "") in ("", "pages"), "Unknown site artifact")
        paths = app.setdefault("extra_paths", [])
        require(
            isinstance(paths, list)
            and len(paths) <= MAX_EXTRAS
            and len(set(paths)) == len(paths)
            and all(
                isinstance(path, str)
                and EXTRA_PATH.fullmatch(path)
                and path.split("/")[0] != "_site"
                for path in paths
            ),
            "Invalid extra artifact paths",
        )
        tmpfs = app.get("tmpfs", [])
        require(
            isinstance(tmpfs, list)
            and all(isinstance(p, str) and TMPFS.fullmatch(p) for p in tmpfs),
            "Invalid tmpfs paths",
        )
    return apps


def application(config: dict[str, Any], alias: Any) -> dict[str, Any]:
    apps = applications(config)
    if alias is None:
        return apps[0]
    for app in apps:
        if app["alias"] == alias:
            return app
    raise ValueError(f"No application {alias!r}")


def state_dir(alias: str) -> Path:
    require(ALIAS.fullmatch(alias) is not None, "Invalid alias")
    return STATE / alias


def migrate(first: str) -> None:
    """Move the one-application history into the first application's directory (never deleted)."""
    old = STATE / "history.json"
    directory = state_dir(first)
    directory.mkdir(mode=0o700, exist_ok=True)
    if old.exists() and not (directory / "history.json").exists():
        old.replace(directory / "history.json")


def read_history(alias: str) -> dict[str, Any]:
    path = state_dir(alias) / "history.json"
    if not path.exists():
        return {"current": None, "deployments": [], "held": []}
    history: dict[str, Any] = json.loads(path.read_text())
    return history


def write_history(alias: str, history: dict[str, Any]) -> None:
    directory = state_dir(alias)
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / "history.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(history, indent=1))
    tmp.replace(path)


def extract(data: bytes, destination: Path) -> Path:
    """Extract a Forgejo archive safely; return its single top-level directory."""
    roots = set()
    count = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        members = []
        for member in archive:
            if member.type in (tarfile.XGLTYPE, tarfile.XHDTYPE):
                continue
            count += 1
            require(count <= MAX_FILES, "Archive has too many entries")
            parts = Path(member.name).parts
            require(
                bool(parts)
                and not member.name.startswith("/")
                and ".." not in parts
                and "." not in parts[1:],
                f"Unsafe archive path {member.name!r}",
            )
            require(
                member.isfile() or member.isdir(),
                f"Links and special files are not staged: {member.name!r}",
            )
            roots.add(parts[0])
            members.append(member)
        require(len(roots) == 1, "Expected one top-level source directory")
        for member in members:
            target = destination / member.name
            if member.isdir():
                target.mkdir(mode=0o755, parents=True, exist_ok=True)
                continue
            target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            source = archive.extractfile(member)
            if source is None:
                raise ValueError(f"Unreadable archive member {member.name!r}")
            with target.open("xb") as output:
                output.write(source.read())
            target.chmod(0o755 if member.mode & 0o111 else 0o644)
    return destination / roots.pop()


def extract_site(data: bytes, destination: Path) -> None:
    """Extract the pages artifact (site.zip inside a zip) with the static publisher's checks."""
    with zipfile.ZipFile(io.BytesIO(data)) as outer:
        require(
            outer.namelist() == ["site.zip"]
            and outer.infolist()[0].file_size <= MAX_SITE,
            "Unexpected pages artifact contents",
        )
        inner = outer.read("site.zip")
    destination.mkdir(mode=0o755)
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
                target.mkdir(mode=0o755, parents=True, exist_ok=True)
                continue
            target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            with archive.open(entry) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output)
            target.chmod(0o644)
    require((destination / "index.html").is_file(), "Missing site index")


def offline_dockerfile(source: Path, config: dict[str, Any]) -> str:
    """Return the source Dockerfile with its pinned base replaced by the verified local copy."""
    lines = (source / config["dockerfile"]).read_text(encoding="utf-8").splitlines()
    bases = [
        index
        for index, line in enumerate(lines)
        if line.strip().upper().startswith("FROM ")
    ]
    require(
        len(bases) == 1
        and lines[bases[0]].split() == ["FROM", config["base_reference"]],
        f"The Dockerfile must build FROM exactly {config['base_reference']} (the verified offline base)",
    )
    lines[bases[0]] = "FROM " + config["base_tag"]
    return "\n".join(lines) + "\n"


def image_id(reference: str) -> str:
    value = run("docker", "image", "inspect", "--format", "{{.Id}}", reference).strip()
    require(
        re.fullmatch(r"sha256:[0-9a-f]{64}", value) is not None,
        "Unexpected image identity",
    )
    return value


def verify_base(config: dict[str, Any]) -> None:
    layers = json.loads(
        run(
            "docker",
            "image",
            "inspect",
            "--format",
            "{{json .RootFS.Layers}}",
            config["base_tag"],
        )
    )
    require(
        layers == config["base_layers"],
        "The offline base image does not match its verified layers",
    )


def stage_data(source: Path, preview: Path, data: dict[str, Any]) -> None:
    """The revision's own data folder, or the samples when it has none."""
    folder = source / data["source"] if data.get("source") else None
    if folder is not None and folder.is_dir():
        shutil.copytree(folder, preview / "data")
        return
    (preview / "data").mkdir()
    for sample in data.get("samples", []):
        target = preview / "data" / sample["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(sample["content"], encoding="utf-8")


def preview_layer(app: str, revision: str, data: dict[str, Any]) -> str:
    """The label of the revision over the application's image, and its data when it has any."""
    label = f"LABEL inc.cookscode.preview.revision={revision}\n"
    if not data:
        return f"FROM {app}\n{label}"
    path = data["path"]
    return (
        f"FROM {app}\n"
        "USER 0:0\n"
        f"COPY --chown=65534:65534 data {path}\n"
        f"RUN find {path} -type d -exec chmod 0500 {{}} + "
        f"&& find {path} -type f -exec chmod 0400 {{}} +\n"
        f"USER 65534:65534\n{label}"
    )


def build(
    revision: str,
    data: bytes,
    site: bytes,
    config: dict[str, Any],
    extras: list[tuple[str, bytes]] | None = None,
) -> str:
    verify_base(config)
    with tempfile.TemporaryDirectory(prefix="build-", dir=STATE) as scratch:
        root = Path(scratch)
        source = extract(data, root / "src")
        if config.get("site_artifact") == "pages":
            require(
                bool(site), "This application needs its built site (pages artifact)"
            )
            require(
                not (source / "_site").exists(),
                "The source already has a _site directory",
            )
            extract_site(site, source / "_site")
        else:
            require(not site, "This application takes no built site")
        for path, blob in extras or []:
            require(path in config["extra_paths"], f"No extra artifact path {path!r}")
            target = source.joinpath(*path.split("/"))
            require(not target.exists(), f"The source already has {path}")
            target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            extract_site(blob, target)
        dockerfile = root / "Dockerfile.offline"
        dockerfile.write_text(offline_dockerfile(source, config))
        app = f"{config['image']}:{revision}"
        run(
            "docker",
            "build",
            "--network",
            "none",
            "--pull=false",
            "-q",
            "-f",
            str(dockerfile),
            "-t",
            app,
            str(source),
        )
        preview = root / "preview"
        preview.mkdir()
        data_settings = config.get("data") or {}
        if data_settings:
            stage_data(source, preview, data_settings)
        (preview / "Dockerfile").write_text(preview_layer(app, revision, data_settings))
        tag = f"{config['image']}-preview:{revision}"
        run(
            "docker",
            "build",
            "--network",
            "none",
            "--pull=false",
            "-q",
            "-t",
            tag,
            str(preview),
        )
        return image_id(tag)


def manager_request(
    revision: str, image: str, config: dict[str, Any]
) -> dict[str, Any]:
    request = {
        "alias": config["alias"],
        "image": image,
        "revision": revision,
        "port": config["port"],
        "relay_port": config["relay_port"],
        "path": config["health_path"],
        "status": config["health_status"],
        "args": config["args"],
    }
    # Only when set, so an application without it keeps the same container identity.
    if config.get("tmpfs"):
        request["tmpfs"] = config["tmpfs"]
    if config.get("secret_files"):
        request["secrets"] = config["secret_files"]
    return request


def promote(revision: str, image: str, config: dict[str, Any]) -> bool:
    result = run(
        "/usr/bin/python3",
        "-I",
        MANAGER,
        "deploy",
        stdin=json.dumps(manager_request(revision, image, config)),
        timeout=300,
    )
    return bool(json.loads(result.strip().splitlines()[-1])["changed"])


def prune(history: dict[str, Any], config: dict[str, Any]) -> None:
    keep = []
    for entry in reversed(history["deployments"]):
        if entry["revision"] not in keep:
            keep.append(entry["revision"])
    keep = keep[:KEEP_REVISIONS]
    images = {
        entry["image"] for entry in history["deployments"] if entry["revision"] in keep
    }
    label = "inc.cookscode.preview=cookscodeinc-preview-" + config["alias"]
    stopped = run(
        "docker",
        "ps",
        "-a",
        "--filter",
        "label=" + label,
        "--filter",
        "status=exited",
        "--format",
        "{{.ID}}",
    )
    for container in stopped.split():
        used = run(
            "docker", "container", "inspect", "--format", "{{.Image}}", container
        ).strip()
        if used not in images:
            subprocess.run(
                ["docker", "container", "rm", container],
                capture_output=True,
                check=False,
            )
    listed = run("docker", "image", "ls", "--format", "{{.Repository}}:{{.Tag}}")
    for reference in listed.splitlines():
        repository, _, tag = reference.rpartition(":")
        if repository in (
            config["image"],
            config["image"] + "-preview",
        ) and REVISION.fullmatch(tag):
            if tag not in keep:
                subprocess.run(
                    ["docker", "image", "rm", reference],
                    capture_output=True,
                    check=False,
                )


def read_extras(header: dict[str, Any], stream: Any) -> list[tuple[str, bytes]]:
    """Read each extra artifact named in the header, in order, after the source and site."""
    listed = header.get("extras", [])
    require(isinstance(listed, list) and len(listed) <= MAX_EXTRAS, "Unexpected extras")
    found = []
    for item in listed:
        require(
            isinstance(item, dict)
            and isinstance(item.get("path"), str)
            and isinstance(item.get("size"), int)
            and 0 < item["size"] <= MAX_SITE,
            "Unexpected extra artifact",
        )
        blob = stream.read(item["size"])
        require(len(blob) == item["size"], "Extra artifact length mismatch")
        found.append((item["path"], blob))
    return found


def read_payload(header: dict[str, Any], stream: Any) -> tuple[bytes, bytes]:
    size, site_size = header.get("size"), header.get("site_size", 0)
    require(
        isinstance(size, int) and 0 < size <= MAX_ARCHIVE, "Unexpected archive size"
    )
    require(
        isinstance(site_size, int) and 0 <= site_size <= MAX_SITE,
        "Unexpected site size",
    )
    data = stream.read(size)
    require(len(data) == size, "Archive length mismatch")
    site = stream.read(site_size) if site_size else b""
    require(len(site) == site_size, "Site length mismatch")
    if not header.get("extras"):
        require(not stream.read(1), "Site length mismatch")
    return data, site


def deploy(
    header: dict[str, Any], stream: Any, config: dict[str, Any]
) -> dict[str, Any]:
    revision = header.get("revision", "")
    require(
        REVISION.fullmatch(revision) is not None,
        "Expected an exact 40-character revision",
    )
    data, site = read_payload(header, stream)
    extras = read_extras(header, stream)
    require(not stream.read(1), "Payload length mismatch")
    alias = config["alias"]
    history = read_history(alias)
    image = build(revision, data, site, config, extras)
    changed = promote(revision, image, config)
    history["current"] = revision
    history["held"] = []
    entry = {
        "revision": revision,
        "image": image,
        "archive_sha256": hashlib.sha256(data).hexdigest(),
        "at": int(time.time()),
    }
    if site:
        entry["site_sha256"] = hashlib.sha256(site).hexdigest()
    if extras:
        entry["extras_sha256"] = {
            path: hashlib.sha256(blob).hexdigest() for path, blob in extras
        }
    history["deployments"].append(entry)
    history["deployments"] = history["deployments"][-20:]
    write_history(alias, history)
    prune(history, config)
    return {
        "action": "deploy",
        "alias": alias,
        "revision": revision,
        "image": image,
        "changed": changed,
    }


def rollback(config: dict[str, Any]) -> dict[str, Any]:
    alias = config["alias"]
    history = read_history(alias)
    current = history["current"]
    previous = [
        entry for entry in history["deployments"] if entry["revision"] != current
    ]
    require(
        current is not None and bool(previous), "No earlier revision to roll back to"
    )
    target = previous[-1]
    require(
        image_id(f"{config['image']}-preview:{target['revision']}") == target["image"],
        "The earlier preview image is no longer available",
    )
    changed = promote(target["revision"], target["image"], config)
    history["held"] = sorted(set(history["held"]) | {current})
    history["current"] = target["revision"]
    history["deployments"].append(
        dict(target, at=int(time.time()), rollback_from=current)
    )
    history["deployments"] = history["deployments"][-20:]
    write_history(alias, history)
    return {
        "action": "rollback",
        "alias": alias,
        "revision": target["revision"],
        "from": current,
        "changed": changed,
    }


def status(config: dict[str, Any]) -> dict[str, Any]:
    history = read_history(config["alias"])
    last = history["deployments"][-1] if history["deployments"] else {}
    return {
        "action": "status",
        "alias": config["alias"],
        "revision": history["current"],
        "image": last.get("image"),
        "held": history["held"],
    }


def main() -> None:
    config = json.loads(CONFIG.read_text())
    header = json.loads(sys.stdin.buffer.readline(4096))
    require(isinstance(header, dict), "Expected a JSON request header")
    with (STATE / "stage.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        migrate(applications(config)[0]["alias"])
        app = application(config, header.get("alias"))
        action = header.get("action")
        if action == "deploy":
            result = deploy(header, sys.stdin.buffer, app)
        elif action == "rollback":
            result = rollback(app)
        elif action == "status":
            result = status(app)
        else:
            raise ValueError("Unexpected action")
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except (
        OSError,
        ValueError,
        KeyError,
        json.JSONDecodeError,
        tarfile.TarError,
        zipfile.BadZipFile,
        subprocess.SubprocessError,
    ) as error:
        print(json.dumps({"error": str(error)}))
        sys.exit(1)
