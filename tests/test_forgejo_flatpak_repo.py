# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The local Flatpak mirror: publisher against a fake Forgejo and a fake flatpak, the server, and the key script.

The fake flatpak (written by the fixture below) records each call and keeps a repository's refs in a JSON file, so
these tests cover everything the publisher decides: which releases to import, checksum checks, signing arguments,
summary updates and the files clients read. Real Flatpak behaviour (import, signing, remote-add, install) is proved
by the flatpak-mirror job in .forgejo/workflows/flatpak-mirror.yml on the Flatpak runner.
"""

import base64
import hashlib
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / "roles/forgejo/files"


def load_module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


FAKE = load_module("fake_forgejo", ROOT / "tests/fixtures/fake_forgejo.py")
PUBLISH = load_module("flatpak_publish", FILES / "flatpak_publish.py")
SERVE = load_module("flatpak_serve", FILES / "flatpak_serve.py")
KEY = load_module("flatpak_key", FILES / "flatpak_key.py")

READER = "forgejo-flatpak"
PASSWORD = "synthetic-reader-password"
APP = "com.example.Viewer"
FAKE_FLATPAK = """#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv[1:]
with open(Path(__file__).with_name("calls.log"), "a") as log:
    log.write(json.dumps(args) + "\\n")
command, rest = args[0], [a for a in args[1:] if not a.startswith("--")]
if command == "build-import-bundle":
    repo, bundle = Path(rest[0]), json.loads(Path(rest[1]).read_text())
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "config").write_text("[core]\\nmode=archive-z2\\n")
    refs = json.loads((repo / "refs.json").read_text()) if (repo / "refs.json").exists() else {}
    refs[f"app/{bundle['app_id']}/x86_64/{bundle['branch']}"] = bundle["version"]
    (repo / "refs.json").write_text(json.dumps(refs))
elif command == "refs" and Path(sys.argv[0]).name == "ostree":
    repo = Path(next(a for a in args if a.startswith("--repo=")).split("=", 1)[1])
    refs = json.loads((repo / "refs.json").read_text()) if (repo / "refs.json").exists() else {}
    for ref in sorted(refs):
        print(ref)
elif command == "init" and Path(sys.argv[0]).name == "ostree":
    repo = Path(next(a for a in args if a.startswith("--repo=")).split("=", 1)[1])
    repo.mkdir(parents=True)
    (repo / "config").write_text("[core]\\nmode=archive-z2\\n")
elif command == "build-update-repo":
    (Path(rest[0]) / "summary").write_text("signed")
else:
    sys.exit("fake flatpak: unsupported " + command)
"""


def bundle(app_id: str, version: str, branch: str = "stable") -> bytes:
    return json.dumps({"app_id": app_id, "branch": branch, "version": version}).encode()


def release(tag: str, files: dict[str, bytes], bad_sum: str | None = None) -> dict[str, Any]:
    assets = {}
    for name, content in files.items():
        digest = hashlib.sha256(content).hexdigest() if name != bad_sum else "0" * 64
        assets[name] = base64.b64encode(content).decode()
        assets[name + ".sha256"] = base64.b64encode(f"{digest}  {name}\n".encode()).decode()
    return {"tag_name": tag, "assets": assets}


@pytest.fixture
def forgejo(tmp_path: Path) -> Any:
    state_path = tmp_path / "forgejo.json"
    state = FAKE.new_state(["owner/viewer", "owner/other", "owner/private"])
    state["users"][READER] = {"password": PASSWORD, "admin": False, "restricted": True}
    for name in ("owner/viewer", "owner/other"):
        state["repos"][name]["collaborators"].append(READER)
    state["repos"]["owner/viewer"]["releases"] = [
        release("v0.1.0", {"viewer.flatpak": bundle(APP, "1"), "viewer-demo.flatpak": bundle(APP, "1d")})
    ]
    FAKE.save(state_path, state)
    with FAKE.FakeForgejo(state_path) as server:
        server.state_path = state_path
        yield server


def add_release(forgejo: Any, repo: str, entry: dict[str, Any]) -> None:
    state = FAKE.load(forgejo.state_path)
    state["repos"][repo].setdefault("releases", []).append(entry)
    FAKE.save(forgejo.state_path, state)


@pytest.fixture
def config(forgejo: Any, tmp_path: Path) -> dict[str, Any]:
    tool = tmp_path / "bin" / "flatpak"
    tool.parent.mkdir()
    tool.write_text(FAKE_FLATPAK)
    tool.chmod(0o755)
    (tool.parent / "ostree").symlink_to(tool)
    state = tmp_path / "mirror"
    (state / "public").mkdir(parents=True)
    (state / "public" / "key.gpg").write_bytes(b"synthetic public key")
    return {
        "base": f"http://127.0.0.1:{forgejo.port}/",
        "username": READER,
        "state": str(state),
        "gpg_home": str(state / "gnupg"),
        "key": "ABCDEF0123456789",
        "flatpak": str(tool),
        "ostree": str(tool.parent / "ostree"),
        "url": "http://mirror.example.com:4300/",
        "title": "Example",
        "runtime_repo": "https://dl.flathub.org/repo/flathub.flatpakrepo",
        "remotes": {"full": "example", "demo": "example-demo"},
        "apps": [
            {
                "repository": "owner/viewer",
                "app_id": APP,
                "title": "Viewer",
                "bundle": "viewer.flatpak",
                "demo_bundle": "viewer-demo.flatpak",
            }
        ],
    }


def calls(config: dict[str, Any]) -> list[list[str]]:
    log = Path(config["flatpak"]).with_name("calls.log")
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def test_imports_both_editions_signed_and_writes_client_files(config: dict[str, Any]) -> None:
    done = PUBLISH.publish(config, PASSWORD)
    assert done == [f"{APP} full v0.1.0", f"{APP} demo v0.1.0"]
    public = Path(config["state"]) / "public"
    for args in calls(config):
        if args[0] in ("build-import-bundle", "build-update-repo"):
            assert "--gpg-sign=ABCDEF0123456789" in args
            assert f"--gpg-homedir={config['gpg_home']}" in args
    assert (public / "example" / "summary").read_text() == "signed"
    assert (public / "example-demo" / "summary").read_text() == "signed"
    key = base64.b64encode(b"synthetic public key").decode()
    repo_file = (public / "example.flatpakrepo").read_text()
    assert "Url=http://mirror.example.com:4300/example/" in repo_file
    assert f"GPGKey={key}" in repo_file
    ref = (public / f"{APP}.flatpakref").read_text()
    assert f"Name={APP}" in ref and "Branch=stable" in ref and "SuggestRemoteName=example" in ref
    assert "RuntimeRepo=https://dl.flathub.org/repo/flathub.flatpakrepo" in ref
    demo_ref = (public / f"{APP}.demo.flatpakref").read_text()
    assert "Url=http://mirror.example.com:4300/example-demo/" in demo_ref
    assert json.loads((Path(config["state"]) / "imported.json").read_text()) == {
        APP: {"full": "v0.1.0", "demo": "v0.1.0"}
    }


def test_a_second_run_imports_nothing_until_a_new_release(config: dict[str, Any], forgejo: Any) -> None:
    PUBLISH.publish(config, PASSWORD)
    before = len(calls(config))
    assert PUBLISH.publish(config, PASSWORD) == []
    assert not any(c[0] in ("build-import-bundle", "build-update-repo") for c in calls(config)[before:])
    add_release(forgejo, "owner/viewer", release("v0.2.0", {"viewer.flatpak": bundle(APP, "2")}))
    assert PUBLISH.publish(config, PASSWORD) == [f"{APP} full v0.2.0"]


def test_a_checksum_mismatch_imports_nothing(config: dict[str, Any], forgejo: Any) -> None:
    add_release(
        forgejo, "owner/viewer", release("v0.2.0", {"viewer.flatpak": bundle(APP, "2")}, bad_sum="viewer.flatpak")
    )
    with pytest.raises(ValueError, match="checksum mismatch"):
        PUBLISH.publish(config, PASSWORD)
    assert not any(c[0] == "build-import-bundle" for c in calls(config))
    assert not (Path(config["state"]) / "imported.json").exists()


def test_a_bundle_with_another_app_is_refused(config: dict[str, Any], forgejo: Any) -> None:
    add_release(forgejo, "owner/viewer", release("v0.2.0", {"viewer.flatpak": bundle("com.example.Other", "2")}))
    with pytest.raises(ValueError, match="does not contain"):
        PUBLISH.publish(config, PASSWORD)


def test_repositories_without_releases_or_assets_are_skipped(config: dict[str, Any], forgejo: Any) -> None:
    config["apps"].append(
        {"repository": "owner/other", "app_id": "com.example.Other", "bundle": "other.flatpak"}
    )
    add_release(forgejo, "owner/other", release("v1.0.0", {"unrelated.flatpak": b"x"}))
    done = PUBLISH.publish(config, PASSWORD)
    assert done == [f"{APP} full v0.1.0", f"{APP} demo v0.1.0"]
    assert not (Path(config["state"]) / "public" / "com.example.Other.flatpakref").exists()


def test_a_repository_the_account_cannot_read_fails(config: dict[str, Any], forgejo: Any) -> None:
    add_release(forgejo, "owner/private", release("v1.0.0", {"p.flatpak": bundle("com.example.Private", "1")}))
    config["apps"] = [{"repository": "owner/private", "app_id": "com.example.Private", "bundle": "p.flatpak"}]
    with pytest.raises(urllib.error.HTTPError):
        PUBLISH.publish(config, PASSWORD)


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("base", "http://example.com:3300", "loopback"),
        ("url", "ftp://mirror/", "mirror URL"),
        ("remotes", {"full": "same", "demo": "same"}, "repository names"),
    ],
)
def test_unsafe_settings_are_refused(config: dict[str, Any], key: str, value: Any, message: str) -> None:
    config[key] = value
    with pytest.raises(ValueError, match=message):
        PUBLISH.publish(config, PASSWORD)


@pytest.mark.parametrize(
    ("field", "value"),
    [("app_id", "notreverse"), ("bundle", "../escape.flatpak"), ("repository", "owner/..")],
)
def test_unsafe_apps_are_refused(config: dict[str, Any], field: str, value: str) -> None:
    config["apps"][0][field] = value
    with pytest.raises(ValueError):
        PUBLISH.publish(config, PASSWORD)


def test_checksum_lines_must_name_the_file() -> None:
    digest = "a" * 64
    assert PUBLISH.checksum(f"{digest}  app.flatpak\n", "app.flatpak") == digest
    assert PUBLISH.checksum(f"{digest} *app.flatpak\n", "app.flatpak") == digest
    with pytest.raises(ValueError):
        PUBLISH.checksum(f"{digest}  other.flatpak\n", "app.flatpak")


@pytest.fixture
def server(tmp_path: Path) -> Any:
    public = tmp_path / "public"
    (public / "repo" / "objects").mkdir(parents=True)
    (public / "repo" / "summary").write_text("summary")
    (public / "repo.flatpakrepo").write_text("[Flatpak Repo]\n")
    (tmp_path / "secret").write_text("private")
    os.symlink(tmp_path / "secret", public / "escape")
    handler = SERVE.functools.partial(SERVE.Handler, directory=str(public))
    httpd = SERVE.http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def status(url: str, method: str = "GET") -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method=method), timeout=5) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, b""


def test_server_serves_files_and_nothing_else(server: str) -> None:
    assert status(server + "/repo.flatpakrepo") == (200, b"[Flatpak Repo]\n")
    assert status(server + "/repo/summary") == (200, b"summary")
    assert status(server + "/repo/objects/")[0] == 404
    assert status(server + "/")[0] == 404
    assert status(server + "/escape")[0] == 404
    assert status(server + "/../secret")[0] == 404
    assert status(server + "/repo/summary", "POST")[0] == 405


@pytest.mark.skipif(shutil.which("gpg") is None, reason="gpg is not installed")
def test_the_key_is_made_once_and_its_public_half_exported(tmp_path: Path) -> None:
    # gpg-agent's socket lives in the key directory, and Unix socket paths are limited to about 108 bytes, so use a
    # short directory (the mirror's own, /var/lib/cookscodeinc-forgejo-flatpak/gnupg, is short too).
    home = Path(tempfile.mkdtemp(prefix="fk", dir="/tmp"))
    home.chmod(0o700)
    public = tmp_path / "public"
    public.mkdir()
    try:
        check_key(home, public)
    finally:
        subprocess.run(["gpgconf", "--homedir", str(home), "--kill", "all"], check=False)
        shutil.rmtree(home, ignore_errors=True)


def check_key(home: Path, public: Path) -> None:
    first = KEY.main(home, public, "Test mirror <mirror@example.invalid>")
    assert first["changed"] is True and len(first["fingerprint"]) == 40
    exported = (public / "key.gpg").read_bytes()
    assert exported
    second = KEY.main(home, public, "Test mirror <mirror@example.invalid>")
    assert second == {"changed": False, "fingerprint": first["fingerprint"]}
    listing = subprocess.run(
        ["gpg", "--homedir", str(home), "--with-colons", "--list-secret-keys"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "ed25519" in listing


def test_the_key_directory_must_be_private(tmp_path: Path) -> None:
    home = tmp_path / "gnupg"
    home.mkdir(mode=0o755)
    home.chmod(0o755)
    with pytest.raises(ValueError, match="private directory"):
        KEY.main(home, tmp_path, "Test <t@example.invalid>")


def test_the_sign_in_holds_when_forgejo_marks_its_cookies_secure(forgejo: Any, config: dict[str, Any]) -> None:
    FAKE.save(forgejo.state_path, FAKE.load(forgejo.state_path) | {"secure_cookies": True})
    assert PUBLISH.publish(config, PASSWORD) == [f"{APP} full v0.1.0", f"{APP} demo v0.1.0"]


def test_units_keep_the_publisher_on_loopback_and_the_key_from_the_server() -> None:
    templates = ROOT / "roles/forgejo/templates"
    publish = (templates / "cookscodeinc-forgejo-flatpak-publish.service.j2").read_text()
    serve = (templates / "cookscodeinc-forgejo-flatpak-serve.service.j2").read_text()
    assert "User=forgejo-flatpak" in publish and "IPAddressAllow=localhost\n" in publish
    assert "ProtectSystem=strict" in publish and "ReadWritePaths=/var/lib/cookscodeinc-forgejo-flatpak" in publish
    assert "DynamicUser=true" in serve
    assert "InaccessiblePaths=/etc/cookscodeinc-forgejo-flatpak /var/lib/cookscodeinc-forgejo-flatpak/gnupg" in serve
    assert "IPAddressDeny=any" in serve


def test_role_files_are_listed_and_executable() -> None:
    tasks = (ROOT / "roles/forgejo/tasks/flatpak_repo.yml").read_text()
    for program in ("flatpak_publish.py", "flatpak_serve.py", "flatpak_key.py", "pages_publish.py", "pages_client.py"):
        assert f'"{program}"' in tasks
        assert (FILES / program).is_file()
    assert stat.S_IMODE((FILES / "flatpak_publish.py").stat().st_mode) & 0o444
    assert sys.version_info >= (3, 10)
