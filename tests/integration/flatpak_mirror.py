# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The local Flatpak mirror end to end with real Flatpak (run by .forgejo/workflows/flatpak-mirror.yml).

Builds a tiny app with the GNOME SDK in the Flatpak CI image, publishes it as a release on the fake Forgejo
(tests/fixtures/fake_forgejo.py), makes a real signing key, runs the real publisher and server, and then does what
a client does: adds the mirror from its .flatpakrepo (which checks the signed summary), lists, installs and runs
the app. A second publisher run must import nothing.

    HOME=/build python3 tests/integration/flatpak_mirror.py
"""

import base64
import functools
import hashlib
import http.server
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[2]
FILES = ROOT / "roles/forgejo/files"
APP = "com.example.MirrorProbe"
READER = "forgejo-flatpak"
PASSWORD = "synthetic-reader-password"
MANIFEST = {
    "app-id": APP,
    "runtime": "org.gnome.Platform",
    "runtime-version": "50",
    "sdk": "org.gnome.Sdk",
    "command": "probe",
    "modules": [
        {
            "name": "probe",
            "buildsystem": "simple",
            "build-commands": ["install -Dm755 probe.sh /app/bin/probe"],
            "sources": [{"type": "script", "dest-filename": "probe.sh", "commands": ["echo mirror-probe-ok"]}],
        }
    ],
}


def load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(*args: str, cwd: Path | None = None) -> str:
    print("$", " ".join(args), flush=True)
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True, check=False)
    print(result.stdout[-4000:], result.stderr[-4000:], sep="\n", flush=True)
    if result.returncode != 0:
        raise SystemExit(f"failed: {' '.join(args)}")
    return result.stdout


def build_bundle(work: Path) -> bytes:
    (work / "probe.json").write_text(json.dumps(MANIFEST))
    run(
        "flatpak-builder", "--user", "--disable-rofiles-fuse", "--force-clean", "--repo=repo", "build", "probe.json",
        cwd=work,
    )
    run(
        "flatpak", "build-bundle", "--runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo",
        "repo", "probe.flatpak", APP, cwd=work,
    )
    return (work / "probe.flatpak").read_bytes()


def client(*args: str) -> list[str]:
    """A client flatpak command. Flatpak refuses user installations as root, so in the CI job (root) the client
    steps run as the image's user "build", whose installation has the GNOME runtime."""
    if os.geteuid() != 0:
        return ["flatpak", *args]
    return ["runuser", "-u", "build", "--", "env", "HOME=/build", "XDG_CACHE_HOME=/build/.cache", "flatpak", *args]


def asset(content: bytes, name: str) -> dict[str, str]:
    digest = hashlib.sha256(content).hexdigest()
    return {
        name: base64.b64encode(content).decode(),
        name + ".sha256": base64.b64encode(f"{digest}  {name}\n".encode()).decode(),
    }


def main() -> None:
    fake = load("fake_forgejo", ROOT / "tests/fixtures/fake_forgejo.py")
    publisher = load("flatpak_publish", FILES / "flatpak_publish.py")
    key_script = load("flatpak_key", FILES / "flatpak_key.py")
    serve = load("flatpak_serve", FILES / "flatpak_serve.py")
    # Short paths: gpg-agent's socket lives in the key directory.
    work = Path(tempfile.mkdtemp(prefix="fm", dir="/tmp"))
    gnupg = work / "k"
    gnupg.mkdir(mode=0o700)
    state = work / "mirror"
    (state / "public").mkdir(parents=True)
    try:
        content = build_bundle(work)
        forgejo_state = work / "forgejo.json"
        data = fake.new_state(["owner/probe"])
        data["users"][READER] = {"password": PASSWORD, "admin": False, "restricted": True}
        data["repos"]["owner/probe"]["collaborators"].append(READER)
        data["repos"]["owner/probe"]["releases"] = [
            {"tag_name": "v1.0.0", "assets": {**asset(content, "probe.flatpak"), **asset(content, "probe-demo.flatpak")}}
        ]
        fake.save(forgejo_state, data)
        key = key_script.main(gnupg, state / "public", "Mirror probe <probe@example.invalid>")
        print("signing key", key["fingerprint"], flush=True)
        handler = functools.partial(serve.Handler, directory=str(state / "public"))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with fake.FakeForgejo(forgejo_state) as forgejo:
            config = {
                "base": f"http://127.0.0.1:{forgejo.port}/",
                "username": READER,
                "state": str(state),
                "gpg_home": str(gnupg),
                "key": key["fingerprint"],
                "flatpak": shutil.which("flatpak"),
                "ostree": shutil.which("ostree"),
                "url": f"http://127.0.0.1:{port}/",
                "title": "Mirror probe",
                "runtime_repo": "https://dl.flathub.org/repo/flathub.flatpakrepo",
                "remotes": {"full": "probe", "demo": "probe-demo"},
                "apps": [
                    {
                        "repository": "owner/probe",
                        "app_id": APP,
                        "title": "Probe",
                        "bundle": "probe.flatpak",
                        "demo_bundle": "probe-demo.flatpak",
                    }
                ],
            }
            imported = publisher.publish(config, PASSWORD)
            assert imported == [f"{APP} full v1.0.0", f"{APP} demo v1.0.0"], imported
            assert publisher.publish(config, PASSWORD) == [], "a second run must import nothing"
        base = f"http://127.0.0.1:{port}"
        for remote in ("probe", "probe-demo"):
            run(*client("--user", "remote-add", "--if-not-exists", f"mirror-{remote}", f"{base}/{remote}.flatpakrepo"))
            listed = run(*client("--user", "remote-ls", f"mirror-{remote}", "--app", "--columns=application"))
            assert APP in listed.split(), listed
        run(*client("--user", "install", "--noninteractive", "-y", "mirror-probe", APP))
        output = run(*client("run", APP))
        assert "mirror-probe-ok" in output, output
        ref = (state / "public" / f"{APP}.flatpakref").read_text()
        assert f"Url={base}/probe/" in ref and "GPGKey=" in ref, ref
        server.shutdown()
        print("flatpak mirror: import, signed summary, remote-add, install and run all work", flush=True)
    finally:
        subprocess.run(client("--user", "uninstall", "--noninteractive", "-y", APP), check=False)
        for remote in ("mirror-probe", "mirror-probe-demo"):
            subprocess.run(client("--user", "remote-delete", "--force", remote), check=False)
        subprocess.run(["gpgconf", "--homedir", str(gnupg), "--kill", "all"], check=False)
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    if os.geteuid() == 0 and os.environ.get("HOME") != "/build":
        sys.exit("Run with HOME=/build so flatpak finds the image's GNOME SDK")
    main()
