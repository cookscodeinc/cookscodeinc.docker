# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Import the newest release bundles of the listed apps into local signed Flatpak repositories.

For each app, the newest release (not a draft or pre-release) of its repository on the local Forgejo is read with a
restricted read-only account. Each edition's bundle (for example ``app.flatpak`` for the full version and
``app-demo.flatpak`` for the demo) is downloaded over the web route, checked against the ``.sha256`` file published
next to it, imported into that edition's repository and signed with the mirror's key. The repository summary is
then updated and signed, and the ``.flatpakrepo`` and ``.flatpakref`` files clients use are written.

A bundle is imported once per release tag (``imported.json``); a failed check leaves the published repository as it
was. Run as the mirror account: ``flatpak_publish.py CONFIG PASSWORD_FILE``.
"""

import base64
import hashlib
import json
import os
import re
import runpy
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

# Release bundles are far larger than a site artifact.
BUNDLE_LIMIT = 2 * 1024 * 1024 * 1024
APP_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]*(\.[A-Za-z0-9_-]+){2,}")
ASSET = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.flatpak")
TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}")
REMOTE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
EDITIONS = ("full", "demo")

PAGES = runpy.run_path(str(Path(__file__).with_name("pages_publish.py")))


def validate(config: dict[str, Any]) -> None:
    """Refuse anything that could reach beyond the loopback Forgejo or the mirror's own directories."""
    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+", config["base"].rstrip("/")):
        raise ValueError("Forgejo must be loopback")
    if not re.fullmatch(r"https?://[A-Za-z0-9.-]+(:[0-9]+)?/", config["url"]):
        raise ValueError("The mirror URL must be http(s)://host[:port]/")
    names = [config["remotes"][edition] for edition in EDITIONS]
    if len(set(names)) != len(names) or not all(REMOTE.fullmatch(n) for n in names):
        raise ValueError("Invalid or duplicate repository names")
    seen = set()
    for app in config["apps"]:
        if not PAGES["REPO"].fullmatch(app["repository"]) or any(
            part in (".", "..") for part in app["repository"].split("/")
        ):
            raise ValueError("Invalid repository")
        if not APP_ID.fullmatch(app["app_id"]) or app["app_id"] in seen:
            raise ValueError("Invalid or duplicate app ID")
        seen.add(app["app_id"])
        if not ASSET.fullmatch(app["bundle"]):
            raise ValueError("Invalid bundle name")
        if app.get("demo_bundle") and not ASSET.fullmatch(app["demo_bundle"]):
            raise ValueError("Invalid demo bundle name")


def latest_release(opener: Any, base: str, auth: str, repository: str) -> dict[str, Any] | None:
    """The newest published release, or None when the repository has none yet."""
    try:
        data = PAGES["read"](opener, base, auth, f"/api/v1/repos/{repository}/releases/latest")
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise
    release = json.loads(data)
    if release.get("draft") or release.get("prerelease") or not TAG.fullmatch(str(release.get("tag_name", ""))):
        return None
    return release


def download(web: Any, base: str, repository: str, tag: str, name: str, destination: Path) -> None:
    """Stream one release asset over the signed-in web route, bounded, without following other origins."""
    path = f"/{repository}/releases/download/{urllib.parse.quote(tag)}/{urllib.parse.quote(name)}"
    for _ in range(2):
        try:
            response = web.open(urllib.request.Request(base + path), timeout=300)
        except urllib.error.HTTPError as error:
            location = error.headers.get("Location", "") if error.code in (301, 302, 303, 307, 308) else ""
            # Forgejo may answer a release download with a redirect to the attachment on the same origin.
            if location.startswith(base + "/"):
                path = location[len(base) :]
                continue
            if location.startswith("/") and not location.startswith("//"):
                path = location
                continue
            raise
        with response, destination.open("xb") as output:
            total = 0
            while chunk := response.read(1024 * 1024):
                total += len(chunk)
                if total > BUNDLE_LIMIT:
                    raise ValueError("Bundle exceeds size limit")
                output.write(chunk)
        return
    raise ValueError("Too many redirects for a release asset")


def checksum(text: str, name: str) -> str:
    """The SHA-256 from a ``sha256sum`` line for exactly this file name."""
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == name and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            return parts[0]
    raise ValueError(f"No checksum for {name}")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def run(*command: str) -> str:
    """Run a tool; raise with its output on failure."""
    result = subprocess.run(list(command), capture_output=True, text=True, check=False, timeout=1800)
    if result.returncode != 0:
        raise RuntimeError(f"{' '.join(command[:2])} failed: {result.stderr.strip()[-2000:]}")
    return result.stdout


def flatpak(config: dict[str, Any], *args: str) -> str:
    return run(config["flatpak"], *args)


def signing(config: dict[str, Any]) -> list[str]:
    return [f"--gpg-sign={config['key']}", f"--gpg-homedir={config['gpg_home']}"]


def branches(config: dict[str, Any], repo: Path) -> dict[str, str]:
    """app ID -> branch for every app ref in a repository (read from the refs: there may be no summary yet)."""
    found: dict[str, str] = {}
    for line in run(config["ostree"], "refs", f"--repo={repo}").splitlines():
        parts = line.strip().split("/")
        if len(parts) == 4 and parts[0] == "app":
            found[parts[1]] = parts[3]
    return found


def text_files(config: dict[str, Any], public: Path, refs: dict[str, dict[str, str]]) -> None:
    """Write the .flatpakrepo of each repository and a .flatpakref for each app in it (only when changed)."""
    key = base64.b64encode((public / "key.gpg").read_bytes()).decode()
    for edition in EDITIONS:
        name = config["remotes"][edition]
        url = f"{config['url']}{name}/"
        title = config["title"] + (" (demo editions)" if edition == "demo" else "")
        files = {
            f"{name}.flatpakrepo": "\n".join(
                ["[Flatpak Repo]", f"Title={title}", f"Url={url}", f"GPGKey={key}", ""]
            )
        }
        for app in config["apps"]:
            branch = refs[edition].get(app["app_id"])
            if branch is None:
                continue
            files[f"{app['app_id']}{'.demo' if edition == 'demo' else ''}.flatpakref"] = "\n".join(
                [
                    "[Flatpak Ref]",
                    f"Title={app.get('title', app['app_id'])}",
                    f"Name={app['app_id']}",
                    f"Branch={branch}",
                    f"Url={url}",
                    f"SuggestRemoteName={name}",
                    f"RuntimeRepo={config['runtime_repo']}",
                    "IsRuntime=false",
                    f"GPGKey={key}",
                    "",
                ]
            )
        for file_name, content in files.items():
            target = public / file_name
            if target.exists() and target.read_text() == content:
                continue
            with tempfile.NamedTemporaryFile("w", dir=public, delete=False) as stream:
                stream.write(content)
            os.chmod(stream.name, 0o644)
            os.replace(stream.name, target)


def publish(config: dict[str, Any], password: str) -> list[str]:
    """Import new release bundles; return what was imported (app ID, edition, tag)."""
    validate(config)
    base = config["base"].rstrip("/")
    state = Path(config["state"])
    public = state / "public"
    auth = "Basic " + base64.b64encode((config["username"] + ":" + password).encode()).decode()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), PAGES["NoRedirect"]())
    web = None
    record_path = state / "imported.json"
    record: dict[str, dict[str, str]] = json.loads(record_path.read_text()) if record_path.exists() else {}
    imported = []
    updated = set()
    for app in config["apps"]:
        # A repository the account cannot read answers 404 like one without releases: fail loudly instead.
        PAGES["read"](opener, base, auth, f"/api/v1/repos/{app['repository']}")
        release = latest_release(opener, base, auth, app["repository"])
        if release is None:
            continue
        tag = release["tag_name"]
        assets = {asset["name"] for asset in release.get("assets", [])}
        wanted = {"full": app["bundle"], "demo": app.get("demo_bundle")}
        for edition in EDITIONS:
            name = wanted[edition]
            if not name or record.get(app["app_id"], {}).get(edition) == tag:
                continue
            if name not in assets or f"{name}.sha256" not in assets:
                continue
            if web is None:
                web = PAGES["session"](base, config["username"], password)
            repo = public / config["remotes"][edition]
            if not (repo / "config").exists():
                # flatpak build-import-bundle needs an existing archive repository.
                run(config["ostree"], "init", "--mode=archive-z2", f"--repo={repo}")
            with tempfile.TemporaryDirectory(dir=state) as scratch:
                bundle = Path(scratch) / name
                sums = Path(scratch) / f"{name}.sha256"
                download(web, base, app["repository"], tag, name, bundle)
                download(web, base, app["repository"], tag, f"{name}.sha256", sums)
                if sha256(bundle) != checksum(sums.read_text(), name):
                    raise ValueError(f"{app['repository']} {tag} {name}: checksum mismatch")
                flatpak(config, "build-import-bundle", *signing(config), "--no-update-summary", str(repo), str(bundle))
            if app["app_id"] not in branches(config, repo):
                raise ValueError(f"{name} does not contain {app['app_id']}")
            record.setdefault(app["app_id"], {})[edition] = tag
            imported.append(f"{app['app_id']} {edition} {tag}")
            updated.add(edition)
    for edition in updated:
        repo = public / config["remotes"][edition]
        flatpak(
            config,
            "build-update-repo",
            *signing(config),
            f"--title={config['title']}",
            "--generate-static-deltas",
            "--prune",
            "--prune-depth=3",
            str(repo),
        )
    if imported:
        pending = state / "imported.json.new"
        pending.write_text(json.dumps(record, indent=1, sort_keys=True))
        os.replace(pending, record_path)
    refs = {
        edition: branches(config, public / config["remotes"][edition])
        if (public / config["remotes"][edition] / "config").exists()
        else {}
        for edition in EDITIONS
    }
    text_files(config, public, refs)
    return imported


if __name__ == "__main__":
    done = publish(json.loads(Path(sys.argv[1]).read_text()), Path(sys.argv[2]).read_text().strip())
    for line in done:
        print("imported", line)
