# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The forgejo role's image_mirror helper against the stand-in Forgejo and a stand-in skopeo.

The stand-in skopeo keeps a registry in a JSON file and asks the stand-in Forgejo whether the account in its auth
file may read the owner's packages, so the real code paths run: an image copied by digest and read back, a repeat
that changes nothing, a tag that is never overwritten, a copy that arrives with another digest refused, a reader
that reads only through its team, and credentials that never appear on a command line or in the output.
"""

import hashlib
import http.server
import importlib.util
import json
import os
import stat
import threading
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / "roles/forgejo/files"


def load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


STAND = load(ROOT / "tests/test_forgejo_file_mirror.py", "stand_in_forgejo")
IMAGES = load(FILES / "image_mirror.py", "image_mirror")
ADMIN = STAND.ADMIN
MANIFEST = b'{"schemaVersion": 2, "manifests": [{"platform": {"architecture": "amd64"}}]}'
PINNED = "sha256:" + hashlib.sha256(MANIFEST).hexdigest()
SOURCE = "registry.example/group/tool"

FAKE_SKOPEO = r'''#!/usr/bin/env python3
"""Stand-in skopeo: inspect --raw and copy against a registry kept in a JSON file."""
import base64, json, os, sys, urllib.request

state_path = os.environ["PATH"].split(":")[0] + "/registry.json"
state = json.load(open(state_path))
state["calls"].append(sys.argv[1:])
json.dump(state, open(state_path, "w"))
args = sys.argv[1:]

def value(flag):
    return args[args.index(flag) + 1]

def account(flag):
    auth = json.load(open(value(flag)))["auths"]
    (registry, entry), = auth.items()
    assert oct(os.stat(value(flag)).st_mode & 0o777) == "0o600", "auth file is not 0600"
    return registry, base64.b64decode(entry["auth"]).decode().split(":", 1)

def may_read(registry, owner, user, password):
    request = urllib.request.Request(f"http://{registry}/registry-read/{owner}")
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    request.add_header("Authorization", "Basic " + token)
    try:
        return urllib.request.urlopen(request, timeout=10).status == 200
    except Exception:
        return False

if args[0] == "inspect":
    assert "--raw" in args and "--tls-verify=false" in args
    registry, (user, password) = account("--authfile")
    ref = args[-1].removeprefix("docker://")
    assert ref.startswith(registry + "/")
    owner = ref.split("/")[1]
    if not may_read(registry, owner, user, password):
        sys.exit("unauthorized: authentication required")
    if ref not in state["registry"]:
        sys.exit("reading manifest: manifest unknown")
    sys.stdout.write(state["registry"][ref])
elif args[:2] == ["copy", "--help"]:
    print("      --preserve-digests   fail if the digests cannot be kept" if state.get("strict", True) else "")
elif args[0] == "copy" and args[-2].startswith("docker-archive:"):
    assert "--dest-tls-verify=false" in args
    account("--dest-authfile")
    state["registry"][args[-1].removeprefix("docker://")] = open(args[-2].removeprefix("docker-archive:")).read()
    state["copies"] += 1
    json.dump(state, open(state_path, "w"))
elif args[0] == "copy":
    assert "--all" in args and "--dest-tls-verify=false" in args
    assert ("--preserve-digests" in args) == state.get("strict", True)
    registry, (user, password) = account("--dest-authfile")
    source, dest = args[-2].removeprefix("docker://"), args[-1].removeprefix("docker://")
    if source not in state["sources"]:
        sys.exit("reading manifest: manifest unknown")
    state["registry"][dest] = state["sources"][source]
    state["copies"] += 1
    json.dump(state, open(state_path, "w"))
else:
    sys.exit("unexpected skopeo command")
'''


class RegistryStand(STAND.Stand):
    """The stand-in Forgejo plus one route that says whether an account may read an owner's packages."""

    def do_GET(self) -> None:
        if self.path == "/api/packages/example/generic/part/1.0/part.tar.gz" and self.user() == ADMIN[0]:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"a part")
            return None
        if self.path.startswith("/registry-read/"):
            who = self.user()
            owner = self.path.rsplit("/", 1)[1]
            return self.reply(200 if who is not None and self.can_read(who, owner) else 403)
        return super().do_GET()


@pytest.fixture
def setup(tmp_path: Path) -> Any:
    state = {
        "users": {ADMIN[0]: {"password": ADMIN[1], "admin": True, "restricted": False}},
        "orgs": {"example": {"info": {"username": "example", "visibility": "private"}, "teams": []}},
        "packages": {},
        "downloads": {},
        "next_team": 0,
        "patches": 0,
        "uploads": 0,
    }
    handler = type("Handler", (RegistryStand,), {"state": state})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    tools = tmp_path / "tools"
    tools.mkdir()
    skopeo = tools / "skopeo"
    skopeo.write_text(FAKE_SKOPEO, encoding="utf-8")
    skopeo.chmod(0o755)
    registry = tools / "registry.json"
    registry.write_text(
        json.dumps({"registry": {}, "sources": {f"{SOURCE}@{PINNED}": MANIFEST.decode()}, "copies": 0, "calls": []}),
        encoding="utf-8",
    )
    IMAGES.enroll_reader.__globals__["OWNER_UID"] = os.getuid()
    old_path = os.environ["PATH"]
    os.environ["PATH"] = f"{tools}:{old_path}"

    def config(mirrors: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
        return {
            "port": port,
            "admin_username": ADMIN[0],
            "admin_password": ADMIN[1],
            "reader": {
                "username": "mirror-reader",
                "email": "r@localhost.invalid",
                "credential": str(tmp_path / "password"),
                "team": "mirror-readers",
            },
            "skopeo": str(skopeo),
            "work_dir": str(tmp_path / "work"),
            "timeout": 30,
            "mirrors": mirrors,
            **extra,
        }

    try:
        yield port, state, registry, config
    finally:
        os.environ["PATH"] = old_path
        server.shutdown()
        server.server_close()


def entry(**changes: str) -> dict[str, str]:
    return {"owner": "example", "name": "tool", "tag": "1.0", "source": SOURCE, "digest": PINNED} | changes


def stored(registry: Path) -> dict[str, Any]:
    return json.loads(registry.read_text(encoding="utf-8"))


def test_an_image_is_copied_by_digest_read_back_and_left_alone(setup: Any, tmp_path: Path) -> None:
    port, state, registry, config = setup
    first = IMAGES.mirror(config([entry()]))
    assert first["changed"] and first["reader_changed"]
    assert first["images"] == [entry() | {"copied": True}]
    assert first["images"][0]["digest"] == PINNED
    ref = f"127.0.0.1:{port}/example/tool:1.0"
    assert stored(registry)["registry"] == {ref: MANIFEST.decode()}
    again = IMAGES.mirror(config([entry()]))
    assert again["changed"] is False and again["images"][0]["copied"] is False
    assert stored(registry)["copies"] == 1
    # The auth files are gone, and the work folder holds nothing else.
    assert list((tmp_path / "work").iterdir()) == []


def test_an_older_skopeo_without_preserve_digests_still_copies_and_is_read_back(setup: Any) -> None:
    port, state, registry, config = setup
    registry.write_text(json.dumps(stored(registry) | {"strict": False}), encoding="utf-8")
    result = IMAGES.mirror(config([entry()]))
    assert result["images"] == [entry() | {"copied": True}]
    assert stored(registry)["registry"] == {f"127.0.0.1:{port}/example/tool:1.0": MANIFEST.decode()}


def test_the_reader_is_the_file_mirrors_restricted_account(setup: Any, tmp_path: Path) -> None:
    _, state, _, config = setup
    IMAGES.mirror(config([entry()]))
    reader = state["users"]["mirror-reader"]
    assert reader["restricted"] and not reader["admin"]
    credential = tmp_path / "password"
    assert stat.S_IMODE(credential.stat().st_mode) == 0o600
    (team,) = state["orgs"]["example"]["teams"]
    assert team["units_map"] == {"repo.packages": "read"} and team["members"] == ["mirror-reader"]


def test_a_reader_that_cannot_read_the_image_stops_the_run(setup: Any) -> None:
    _, state, _, config = setup
    IMAGES.mirror(config([entry()]))
    state["orgs"]["example"]["teams"][0]["members"].clear()
    original = IMAGES.grant_packages
    IMAGES.grant_packages = lambda *args: False
    try:
        with pytest.raises(ValueError, match="the reader account cannot read it"):
            IMAGES.mirror(config([entry()]))
    finally:
        IMAGES.grant_packages = original


def test_a_stored_tag_is_never_overwritten(setup: Any) -> None:
    port, _, registry, config = setup
    data = stored(registry)
    data["registry"][f"127.0.0.1:{port}/example/tool:1.0"] = '{"other": true}'
    registry.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="never overwritten"):
        IMAGES.mirror(config([entry()]))
    assert stored(registry)["copies"] == 0


def test_a_copy_that_arrives_with_another_digest_is_refused(setup: Any) -> None:
    _, _, registry, config = setup
    data = stored(registry)
    data["sources"][f"{SOURCE}@{PINNED}"] = '{"tampered": true}'
    registry.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="did not keep the image with its pinned digest"):
        IMAGES.mirror(config([entry()]))


def test_a_missing_source_and_a_full_disk_copy_nothing(setup: Any, tmp_path: Path) -> None:
    _, _, registry, config = setup
    with pytest.raises(ValueError, match="skopeo copy failed"):
        IMAGES.mirror(config([entry(digest="sha256:" + "0" * 64)]))
    with pytest.raises(ValueError, match="GiB free"):
        IMAGES.mirror(config([entry()], free_path=str(tmp_path), min_free_gib=10**9))
    assert stored(registry)["copies"] == 0


COMMIT = "0123456" + "a" * 33
BUILT = {"owner": "example", "name": "tool", "tag": "1.0-0123456"}
BUILT |= {"build": {"repository": "example/tool-image", "commit": COMMIT, "python": "python3.12"}}


def builders(tools: Path, broken: str = "") -> Path:
    """Small git, make and docker that note how they were called and what they had in their environment."""
    notes = tools / "notes"
    for name in ("git", "make", "docker", "python3.12"):
        text = f"""#!/usr/bin/env python3
import json, os, sys
if {name!r} != {broken!r} and sys.argv[1] in ("version", "-c"):
    sys.exit()
with open({str(notes)!r}, "a") as file:
    file.write(json.dumps([{name!r}, sys.argv[1:], dict(os.environ)]) + "\\n")
if {name!r} == {broken!r}:
    sys.exit("no luck")
if sys.argv[-1].startswith("FILES="):
    with open({str(notes)!r}, "a") as file:
        file.write(json.dumps(["ls", os.listdir(sys.argv[-1][6:]), {{}}]) + "\\n")
if sys.argv[1:3] == ["init", "-q"]:
    os.mkdir(sys.argv[3])
if sys.argv[1] == "save":
    open(sys.argv[3], "w").write("made here")
"""
        (tools / name).write_text(text, encoding="utf-8")
        (tools / name).chmod(0o755)
    return notes


def test_an_image_is_built_once_from_its_commit(setup: Any, tmp_path: Path) -> None:
    port, _, registry, config = setup
    notes = builders(registry.parent)
    digest = "sha256:" + hashlib.sha256(b"made here").hexdigest()
    first = IMAGES.mirror(config([BUILT]))
    assert first["images"] == [BUILT | {"digest": digest, "copied": True}]
    assert stored(registry)["registry"] == {f"127.0.0.1:{port}/example/tool:1.0-0123456": "made here"}
    calls = [json.loads(line) for line in notes.read_text(encoding="utf-8").splitlines()]
    assert [(name, words[0]) for name, words, _ in calls][-3:] == [
        ("make", "-C"),
        ("docker", "save"),
        ("docker", "image"),
    ]
    assert f"http://127.0.0.1:{port}/example/tool-image.git" in calls[1][1] and calls[1][1][-1] == COMMIT
    assert calls[3][1][2:] == [
        "build",
        "ENGINE=docker",
        "PYTHON=python3.12",
        "IMAGE=image-mirror-build/tool",
        "VERSION=1.0-0123456",
    ]
    # Only the fetch is signed in: no command line and no build sees the administrator.
    signed = [bool(environment.get("GIT_CONFIG_VALUE_0")) for _, _, environment in calls]
    assert signed == [False, True, False, False, False, False]
    assert ADMIN[1] not in json.dumps([words for _, words, _ in calls])
    assert list((tmp_path / "work").iterdir()) == []
    again = IMAGES.mirror(config([BUILT]))
    assert again["changed"] is False and len(notes.read_text(encoding="utf-8").splitlines()) == len(calls)


def part(text: bytes = b"a part", **changes: str) -> dict[str, str]:
    file = {
        "owner": "example",
        "package": "part",
        "version": "1.0",
        "file": "part.tar.gz",
        "url": "https://example.org/p",
    }
    return file | {"sha256": hashlib.sha256(text).hexdigest()} | changes


def test_a_build_gets_files_of_the_mirror(setup: Any) -> None:
    _, _, registry, config = setup
    notes = builders(registry.parent)
    IMAGES.mirror(config([BUILT | {"build": BUILT["build"] | {"files": [part()]}}]))
    calls = [json.loads(line) for line in notes.read_text(encoding="utf-8").splitlines()]
    (made,) = [words for name, words, _ in calls if name == "make"]
    assert made[-1].startswith("FILES=") and made[-1].endswith("/files")
    assert [words for name, words, _ in calls if name == "ls"] == [["part.tar.gz"]]


@pytest.mark.parametrize(
    ("file", "message"),
    [(part(b"other"), "the mirror holds another file"), (part(version="2.0"), "not in the file mirror")],
)
def test_a_wrong_or_missing_file_stops_before_the_build(setup: Any, file: dict[str, str], message: str) -> None:
    _, _, registry, config = setup
    notes = builders(registry.parent)
    with pytest.raises(ValueError, match=f"part.tar.gz: {message}"):
        IMAGES.mirror(config([BUILT | {"build": BUILT["build"] | {"files": [file]}}]))
    assert '["make"' not in notes.read_text(encoding="utf-8")


def test_a_build_that_fails_says_why_and_leaves_nothing(setup: Any, tmp_path: Path) -> None:
    _, _, registry, config = setup
    builders(registry.parent, broken="make")
    with pytest.raises(ValueError, match="make build failed: no luck"):
        IMAGES.mirror(config([BUILT]))
    assert stored(registry)["registry"] == {} and list((tmp_path / "work").iterdir()) == []


def test_the_words_of_a_failed_build_hold_the_cause_and_the_end() -> None:
    said = [
        "#9 ERROR: No matching distribution found for tool",
        *[f"line {number} " + "x" * 80 for number in range(500)],
        "the end",
    ]
    words = IMAGES.last_words("\n".join(said))
    assert words.startswith("#9 ERROR: No matching distribution") and words.endswith("the end")
    assert len(words) < 6500
    assert IMAGES.last_words("only this\n") == "only this"


@pytest.mark.parametrize(
    ("broken", "message"),
    [("docker", "docker does not answer: no luck"), ("python3.12", "makes no virtual environment .*: no luck")]
    + [("", "not installed: python3.99")],
)
def test_what_a_build_needs_is_named_before_anything_is_fetched(setup: Any, broken: str, message: str) -> None:
    _, _, registry, config = setup
    notes = builders(registry.parent, broken=broken)
    built = BUILT if broken else BUILT | {"build": BUILT["build"] | {"python": "python3.99"}}
    with pytest.raises(ValueError, match=message):
        IMAGES.mirror(config([built]))
    assert '["git"' not in (notes.read_text(encoding="utf-8") if notes.exists() else "")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"tag": "1.0"}, "first seven characters of the commit, 0123456"),
        ({"build": {"repository": "example/tool-image", "commit": "develop"}}, "whole commit"),
        ({"build": {"repository": "tool-image", "commit": COMMIT}}, "OWNER/NAME"),
        ({"build": {"repository": "example/tool-image"}}, "needs repository and commit"),
        ({"build": {"repository": "example/tool-image", "commit": COMMIT, "python": "a; b"}}, "python is the name"),
        ({"digest": PINNED}, "Unknown mirror settings"),
    ],
)
def test_a_build_entry_is_checked(setup: Any, changes: dict[str, Any], message: str) -> None:
    _, _, _, config = setup
    with pytest.raises(ValueError, match=message):
        IMAGES.mirror(config([BUILT | changes]))


def test_credentials_never_reach_a_command_line_or_the_output(setup: Any, capsys: pytest.CaptureFixture[str]) -> None:
    _, state, registry, config = setup
    result = IMAGES.mirror(config([entry()]))
    secrets = {ADMIN[1], state["users"]["mirror-reader"]["password"]}
    calls = json.dumps(stored(registry)["calls"])
    assert not [secret for secret in secrets if secret in calls + json.dumps(result) + capsys.readouterr().out]


def test_entries_are_checked(setup: Any) -> None:
    _, _, _, config = setup
    for changes, message in (
        ({"digest": "sha256:abc"}, "digest must be"),
        ({"source": SOURCE + ":1.0"}, "without a tag"),
        ({"source": "Registry.Example/Tool"}, "without a tag"),
        ({"name": "Tool"}, "Invalid image name"),
        ({"tag": "bad tag"}, "invalid tag"),
        ({"owner": "nobody"}, "exist"),
    ):
        with pytest.raises(ValueError, match=message):
            IMAGES.mirror(config([entry(**changes)]))
    with pytest.raises(ValueError, match="Unknown mirror settings"):
        IMAGES.mirror(config([entry() | {"platform": "amd64"}]))
    with pytest.raises(ValueError, match="listed twice"):
        IMAGES.mirror(config([entry(), entry()]))
