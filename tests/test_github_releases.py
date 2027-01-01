# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline tests for the releases program (roles/forgejo/files/github_releases.py), against a made-up Forgejo and
a made-up GitHub."""

import hashlib
import json
import runpy
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/forgejo"
PROGRAM = runpy.run_path(str(ROLE / "files/github_releases.py"))
APP = "example-org/example-app"
BASE = "/repos/example-org/example-app"
ONE, TWO, THREE, OTHER = "1" * 40, "2" * 40, "3" * 40, "f" * 40
BUNDLE, SUMS = b"made-up bundle " * 100, b"made-up checksum line\n"
WANTED = [{"name": APP, "tags": ["v*"]}]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FakeForgejo:
    """Made-up repositories with their releases, tags and attached files; `fetch` is the made-up download."""

    def __init__(self) -> None:
        self.releases: dict[str, list[dict[str, Any]]] = {APP: []}
        self.tags: dict[str, dict[str, str]] = {APP: {}}
        self.files: dict[str, bytes] = {}
        self.fetched: list[str] = []
        self.folders: list[tuple[Path, int]] = []
        self.short = False

    def add(self, tag: str, commit: str, files: dict[str, bytes] | None = None, **more: Any) -> None:
        assets = []
        for name, data in (files or {}).items():
            uuid = f"{tag}-{name}"
            self.files[uuid] = data
            assets.append({"name": name, "size": len(data), "uuid": uuid, "type": "attachment"})
        self.tags[APP][tag] = commit
        release = {"tag_name": tag, "name": f"Release {tag}", "body": f"Notes of {tag}", "draft": False,
                   "prerelease": False, "assets": assets, **more}
        self.releases[APP].insert(0, release)  # Forgejo lists the newest first

    def __call__(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        assert method == "GET" and body is None, "the program only reads Forgejo"
        name = "/".join(path.split("/")[2:4])
        if name not in self.releases:
            return 404, {"message": "Not Found"}
        rest = path.split("/", 4)[4]
        if rest.startswith("releases?"):
            page = int(path.rsplit("page=", 1)[1])
            return 200, self.releases[name][(page - 1) * 50:page * 50]
        assert rest.startswith("tags/"), path
        commit = self.tags[name].get(rest[len("tags/"):])
        return (200, {"name": rest[len("tags/"):], "commit": {"sha": commit}}) if commit else (404, None)

    def fetch(self, asset: dict[str, Any], destination: Path) -> tuple[int, str]:
        self.fetched.append(asset["uuid"])
        self.folders.append((destination.parent, destination.parent.stat().st_mode & 0o777))
        assert not destination.exists(), "a file of an earlier step was kept"
        data = self.files[asset["uuid"]][:-1] if self.short else self.files[asset["uuid"]]
        destination.write_bytes(data)
        return len(data), sha256(data)


class FakeGitHub:
    """Made-up repositories with their commits, tags, releases and files; `upload` is the made-up upload address.
    Anything but a read, a new release or a new file fails the test."""

    def __init__(self, *commits: str) -> None:
        self.commits = {APP: set(commits)}
        self.tags: dict[str, dict[str, tuple[str, str]]] = {APP: {}}
        self.releases: dict[str, list[dict[str, Any]]] = {APP: []}
        self.writes: list[tuple[str, str, Any]] = []
        self.refuse_create = self.refuse_upload = ""
        self.digests, self.damage = True, False
        self.number = 0

    def asset(self, name: str, data: bytes) -> dict[str, Any]:
        self.number += 1
        return {"id": self.number, "name": name, "size": len(data), "state": "uploaded",
                "digest": f"sha256:{sha256(data)}" if self.digests else None}

    def add(self, tag: str, commit: str, files: dict[str, bytes] | None = None, **more: Any) -> dict[str, Any]:
        self.number += 1
        if not more.get("draft"):
            self.tags[APP].setdefault(tag, ("commit", commit))
        release = {"id": self.number, "tag_name": tag, "name": f"Release {tag}", "body": f"Notes of {tag}",
                   "draft": False, "prerelease": False, "target_commitish": commit, **more}
        release["assets"] = [self.asset(name, data) for name, data in (files or {}).items()]
        self.releases[APP].append(release)
        return release

    def __call__(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        name = "/".join(path.split("/")[2:4])
        if name not in self.releases:
            return 404, {"message": "Not Found"}
        rest = path.split("/", 4)[4]
        if method == "POST":
            self.writes.append((method, path, body))
            assert rest == "releases" and body is not None, path
            if self.refuse_create:
                return 403, {"message": self.refuse_create}
            if body["tag_name"] not in self.tags[name] and body["target_commitish"] not in self.commits[name]:
                return 422, {"message": "Validation Failed"}
            more = {key: body[key] for key in ("name", "body", "draft", "prerelease")}
            return 201, self.add(body["tag_name"], body["target_commitish"], **more)
        assert method == "GET" and body is None, f"the program never sends {method} to GitHub"
        if rest.startswith("releases?"):
            page = int(path.rsplit("page=", 1)[1])
            return 200, self.releases[name][(page - 1) * 100:page * 100]
        if rest.startswith("releases/assets/"):
            held = [asset for release in self.releases[name] for asset in release["assets"]
                    if str(asset["id"]) == rest.rsplit("/", 1)[1]]
            return (200, held[0]) if held else (404, {"message": "Not Found"})
        if rest.startswith("git/ref/tags/"):
            kind, sha = self.tags[name].get(rest[len("git/ref/tags/"):], ("", ""))
            return (200, {"ref": "refs/" + rest[len("git/ref/"):], "object": {"type": kind, "sha": sha}}) if kind \
                else (404, {"message": "Not Found"})
        if rest.startswith("git/tags/"):
            return 200, {"tag": "annotated", "object": {"type": "commit", "sha": ONE}}
        assert rest.startswith("git/commits/"), path
        return (200, {"sha": rest.rsplit("/", 1)[1]}) if rest.rsplit("/", 1)[1] in self.commits[name] \
            else (404, {"message": "Not Found"})

    def upload(self, repository: str, release: int, name: str, file: Path) -> tuple[int, Any]:
        self.writes.append(("POST", f"uploads{BASE}/releases/{release}/assets", name))
        assert repository == APP
        if self.refuse_upload:
            return 403, {"message": self.refuse_upload}
        held = next(item for item in self.releases[repository] if item["id"] == release)
        if any(asset["name"] == name for asset in held["assets"]):
            return 422, {"message": "Validation Failed"}
        data = file.read_bytes()
        held["assets"].append(self.asset(name, data[:-1] if self.damage else data))
        return 201, held["assets"][-1]


def run(forgejo: FakeForgejo, github: FakeGitHub, do_apply: bool = False,
        wanted: list[dict[str, Any]] | None = None) -> tuple[int, list[dict[str, Any]]]:
    out: list[dict[str, Any]] = []
    settings = {"repositories": WANTED if wanted is None else wanted, "config": "unused"}
    failures = PROGRAM["run"](github, github.upload, forgejo, forgejo.fetch, settings, do_apply, out.append)
    return failures, out


def both() -> tuple[FakeForgejo, FakeGitHub]:
    """Forgejo with two version releases; GitHub with their commits and nothing else."""
    forgejo, github = FakeForgejo(), FakeGitHub(ONE, TWO)
    forgejo.add("v1.0.0", ONE, {"example-app.flatpak": BUNDLE, "example-app.flatpak.sha256": SUMS})
    forgejo.add("v1.1.0", TWO, {"example-app.flatpak": BUNDLE + b"!"}, prerelease=True)
    return forgejo, github


def test_the_plan_prints_every_kind_of_line_and_changes_nothing() -> None:
    forgejo, github = both()
    forgejo.add("v1.2.0", THREE, {"example-app.flatpak": BUNDLE})  # its commit is not on GitHub
    forgejo.add("v2.0.0", THREE, draft=True)
    forgejo.add("nightly", TWO, {"example-app.flatpak": BUNDLE})
    github.add("v1.0.0", ONE, {"example-app.flatpak": BUNDLE, "left-over.txt": b"old"})
    github.add("made-on-github", TWO)
    failures, out = run(forgejo, github)
    assert failures == 1 and github.writes == []
    assert out == [
        {"action": "ok", "repository": APP, "tag": "v1.0.0"},
        {"action": "ok", "repository": APP, "tag": "v1.0.0", "asset": "example-app.flatpak", "verified": "sha256"},
        {"action": "upload_asset", "repository": APP, "tag": "v1.0.0", "asset": "example-app.flatpak.sha256",
         "size": len(SUMS)},
        {"action": "unnamed", "repository": APP, "tag": "v1.0.0", "asset": "left-over.txt"},
        {"action": "create_release", "repository": APP, "tag": "v1.1.0", "commit": TWO},
        {"action": "upload_asset", "repository": APP, "tag": "v1.1.0", "asset": "example-app.flatpak",
         "size": len(BUNDLE) + 1},
        {"action": "error", "repository": APP, "tag": "v1.2.0",
         "reason": f"GitHub does not have the commit {THREE}: publish the branch first"},
        {"action": "unnamed", "repository": APP, "tag": "made-on-github"},
    ]


def test_apply_makes_the_same_release_at_the_same_commit_and_a_second_plan_is_clean() -> None:
    forgejo, github = both()
    failures, out = run(forgejo, github, do_apply=True)
    assert failures == 0
    assert [(line["action"], line["tag"], line.get("asset"), line["status"], line.get("verified")) for line in out] == [
        ("create_release", "v1.0.0", None, "created", None),
        ("upload_asset", "v1.0.0", "example-app.flatpak", "uploaded", "sha256"),
        ("upload_asset", "v1.0.0", "example-app.flatpak.sha256", "uploaded", "sha256"),
        ("create_release", "v1.1.0", None, "created", None),
        ("upload_asset", "v1.1.0", "example-app.flatpak", "uploaded", "sha256"),
    ]
    assert [write[2] for write in github.writes if write[1] == f"{BASE}/releases"] == [
        {"tag_name": "v1.0.0", "target_commitish": ONE, "name": "Release v1.0.0", "body": "Notes of v1.0.0",
         "draft": False, "prerelease": False},
        {"tag_name": "v1.1.0", "target_commitish": TWO, "name": "Release v1.1.0", "body": "Notes of v1.1.0",
         "draft": False, "prerelease": True},
    ]
    assert github.tags[APP] == {"v1.0.0": ("commit", ONE), "v1.1.0": ("commit", TWO)}
    first = github.releases[APP][0]["assets"]
    assert [(asset["name"], asset["size"], asset["digest"]) for asset in first] == [
        ("example-app.flatpak", len(BUNDLE), f"sha256:{sha256(BUNDLE)}"),
        ("example-app.flatpak.sha256", len(SUMS), f"sha256:{sha256(SUMS)}"),
    ]
    writes = len(github.writes)
    for again in (False, True):
        failures, out = run(forgejo, github, do_apply=again)
        assert failures == 0 and {line["action"] for line in out} == {"ok"} and len(out) == 5
        assert all(line["verified"] == "sha256" for line in out if "asset" in line)
    assert len(github.writes) == writes


def test_without_a_digest_from_github_the_line_says_size_and_claims_no_checksum() -> None:
    forgejo, github = both()
    github.digests = False
    failures, out = run(forgejo, github, do_apply=True)
    assert failures == 0 and {line["verified"] for line in out if "asset" in line} == {"size"}
    forgejo.fetched.clear()
    failures, out = run(forgejo, github)
    assert failures == 0 and {line["verified"] for line in out if "asset" in line} == {"size"}
    assert forgejo.fetched == []  # nothing to hold a checksum against, so no file is read


def test_a_commit_github_does_not_have_makes_no_tag_and_no_release() -> None:
    forgejo, github = both()
    github.commits[APP] = {ONE}
    failures, out = run(forgejo, github, do_apply=True)
    assert failures == 1 and out[-1] == {
        "action": "error", "repository": APP, "tag": "v1.1.0",
        "reason": f"GitHub does not have the commit {TWO}: publish the branch first"}
    assert "v1.1.0" not in github.tags[APP] and [release["tag_name"] for release in github.releases[APP]] == ["v1.0.0"]
    assert not any(isinstance(write[2], dict) and write[2]["tag_name"] == "v1.1.0" for write in github.writes)


def test_a_release_github_refuses_is_a_failure_and_none_of_its_files_is_sent() -> None:
    forgejo, github = both()
    github.refuse_create = "Resource not accessible"
    failures, out = run(forgejo, github, do_apply=True)
    assert failures == 5 and {line["status"] for line in out} == {"failed"}
    assert out[0]["error"] == "Resource not accessible" and out[1]["error"] == "the release was not created"
    assert github.releases[APP] == [] and forgejo.fetched == []
    assert all(write[1] == f"{BASE}/releases" for write in github.writes)


def test_a_file_github_refuses_is_a_failure_and_the_others_go_on() -> None:
    forgejo, github = both()
    github.refuse_upload = "Resource not accessible"
    failures, out = run(forgejo, github, do_apply=True)
    assert failures == 3 and [line["status"] for line in out] == ["created", "failed", "failed", "created", "failed"]
    assert out[1]["error"] == "Resource not accessible" and "verified" not in out[1]
    assert [release["assets"] for release in github.releases[APP]] == [[], []]


def test_a_file_that_differs_is_reported_and_never_replaced() -> None:
    forgejo, github = both()
    github.add("v1.0.0", ONE, {"example-app.flatpak": BUNDLE[:-1] + b"?", "example-app.flatpak.sha256": SUMS + b"x"})
    github.add("v1.1.0", TWO, {"example-app.flatpak": BUNDLE + b"!"})
    for do_apply in (False, True):
        failures, out = run(forgejo, github, do_apply=do_apply)
        assert failures == 2 and github.writes == []
        assert out[1] == {"action": "differs", "repository": APP, "tag": "v1.0.0", "asset": "example-app.flatpak",
                          "reason": "another checksum", "forgejo": sha256(BUNDLE),
                          "github": sha256(BUNDLE[:-1] + b"?")}
        assert out[2] == {"action": "differs", "repository": APP, "tag": "v1.0.0",
                          "asset": "example-app.flatpak.sha256", "reason": "another size", "forgejo": len(SUMS),
                          "github": len(SUMS) + 1}
        assert [line["action"] for line in out] == ["ok", "differs", "differs", "ok", "ok"]


def test_a_tag_at_another_commit_is_reported_and_nothing_is_made_or_compared() -> None:
    forgejo, github = both()
    github.add("v1.0.0", OTHER, {"example-app.flatpak": BUNDLE})
    github.tags[APP]["v1.1.0"] = ("commit", OTHER)  # a tag without a release
    failures, out = run(forgejo, github, do_apply=True)
    assert failures == 2 and github.writes == [] and forgejo.fetched == []
    assert out == [
        {"action": "differs", "repository": APP, "tag": "v1.0.0", "reason": "the tag points at another commit",
         "forgejo": ONE, "github": OTHER},
        {"action": "differs", "repository": APP, "tag": "v1.1.0", "reason": "the tag points at another commit",
         "forgejo": TWO, "github": OTHER},
    ]


def test_a_tag_with_a_message_is_followed_to_its_commit_and_a_tag_without_a_release_gets_one() -> None:
    forgejo, github = both()
    github.tags[APP]["v1.0.0"] = ("tag", "a" * 40)  # the made-up tag object points at ONE
    github.commits[APP] = {TWO}  # the tag is there, so the commit is not asked for
    failures, out = run(forgejo, github, do_apply=True)
    assert failures == 0 and [line["status"] for line in out] == ["created", "uploaded", "uploaded", "created",
                                                                  "uploaded"]
    assert github.tags[APP]["v1.0.0"] == ("tag", "a" * 40)


def test_a_draft_on_github_is_reported_and_left_alone() -> None:
    forgejo, github = both()
    github.add("v1.0.0", ONE, draft=True)
    failures, out = run(forgejo, github, do_apply=True)
    assert failures == 1 and out[0] == {"action": "differs", "repository": APP, "tag": "v1.0.0",
                                        "reason": "GitHub holds a draft of this release"}
    assert [write[2]["tag_name"] for write in github.writes if isinstance(write[2], dict)] == ["v1.1.0"]


def test_what_github_has_and_forgejo_does_not_is_never_touched() -> None:
    forgejo, github = FakeForgejo(), FakeGitHub(ONE)
    forgejo.add("nightly", ONE, {"example-app.flatpak": BUNDLE})
    github.add("nightly", OTHER, {"example-app.flatpak": b"other"})
    github.add("v0.1.0", ONE, {"old.txt": b"old"})
    before = json.dumps(github.releases)
    failures, out = run(forgejo, github, do_apply=True)
    assert failures == 0 and github.writes == [] and json.dumps(github.releases) == before
    assert out == [{"action": "unnamed", "repository": APP, "tag": "nightly"},
                   {"action": "unnamed", "repository": APP, "tag": "v0.1.0"}]


@pytest.mark.parametrize(
    ("patterns", "tags"),
    [
        (["v*"], ["v1.0.0", "v1.1.0"]),
        (["v1.0.*"], ["v1.0.0"]),
        (["v1.1.0", "night*"], ["v1.1.0", "nightly"]),
        (["V*"], []),
        (["*"], ["v1.0.0", "v1.1.0", "nightly"]),
    ],
)
def test_only_tags_a_pattern_matches_are_copied_and_a_draft_never(patterns: list[str], tags: list[str]) -> None:
    forgejo, github = both()
    forgejo.add("nightly", TWO)
    forgejo.add("v9.9.9", TWO, draft=True)
    failures, out = run(forgejo, github, do_apply=True, wanted=[{"name": APP, "tags": patterns}])
    assert failures == 0 and [line["tag"] for line in out if line["action"] == "create_release"] == tags
    assert [release["tag_name"] for release in github.releases[APP]] == tags


def test_a_link_attached_to_a_release_is_not_a_file_and_is_left_out() -> None:
    forgejo, github = both()
    forgejo.releases[APP][0]["assets"].append({"name": "website", "size": 0, "uuid": "none", "type": "external"})
    failures, out = run(forgejo, github, do_apply=True)
    assert failures == 0 and "website" not in [line.get("asset") for line in out]


@pytest.mark.parametrize(
    ("wanted", "word"),
    [
        ([{"name": "example-app", "tags": ["v*"]}], "the name must be owner/name"),
        ([{"name": "example-org/", "tags": ["v*"]}], "the name must be owner/name"),
        ([{"name": APP, "tags": ["v*"]}, {"name": APP, "tags": ["v*"]}], "named twice"),
        ([{"name": APP}], "names no tag pattern"),
        ([{"name": APP, "tags": []}], "names no tag pattern"),
        ([{"name": APP, "tags": "v*"}], "names no tag pattern"),
        ([{"name": APP, "tags": ["v*", ""]}], "names no tag pattern"),
        ([{"name": APP, "tags": [1]}], "names no tag pattern"),
    ],
)
def test_unusable_settings_are_refused_before_either_side_is_read(wanted: list[dict[str, Any]], word: str) -> None:
    def unreachable(*_args: Any) -> tuple[int, Any]:
        raise AssertionError("a side was read")

    out: list[dict[str, Any]] = []
    failures = PROGRAM["run"](unreachable, unreachable, unreachable, unreachable,
                              {"repositories": wanted, "config": "unused"}, True, out.append)
    assert failures >= 1 and {line["action"] for line in out} == {"refuse"}
    assert any(word in line["reason"] for line in out), out


def test_a_repository_one_side_cannot_read_fails_and_the_others_go_on() -> None:
    forgejo, github = both()
    forgejo.releases["example-org/example-other"] = []
    forgejo.tags["example-org/example-other"] = {}
    github.releases["example-org/example-third"] = []
    wanted = [{"name": "example-org/example-other", "tags": ["v*"]},
              {"name": "example-org/example-third", "tags": ["v*"]}, *WANTED]
    failures, out = run(forgejo, github, wanted=wanted)
    assert failures == 2 and out[:2] == [
        {"action": "error", "repository": "example-org/example-other",
         "reason": "cannot read the releases on GitHub (HTTP 404)"},
        {"action": "error", "repository": "example-org/example-third",
         "reason": "cannot read the releases on Forgejo (HTTP 404)"},
    ]
    assert [line["action"] for line in out[2:]] == ["create_release", "upload_asset", "upload_asset",
                                                   "create_release", "upload_asset"]


def test_a_tag_or_a_file_forgejo_cannot_give_is_an_error_of_that_release_only() -> None:
    forgejo, github = both()
    github.add("v1.0.0", ONE, {"example-app.flatpak": BUNDLE})
    del forgejo.tags[APP]["v1.1.0"]
    failures, out = run(forgejo, github)
    assert failures == 1 and out[-1] == {"action": "error", "repository": APP, "tag": "v1.1.0",
                                         "reason": "cannot read the tag's commit on Forgejo (HTTP 404)"}
    assert [line["action"] for line in out] == ["ok", "ok", "upload_asset", "error"]

    def broken(_asset: dict[str, Any], _destination: Path) -> tuple[int, str]:
        raise PROGRAM["UnreadableError"]("cannot read the file from Forgejo (HTTP 403)")

    out = []
    failures = PROGRAM["run"](github, github.upload, forgejo, broken, {"repositories": WANTED}, True, out.append)
    assert failures == 3 and github.writes == []
    assert out[1] == {"action": "error", "repository": APP, "tag": "v1.0.0", "asset": "example-app.flatpak",
                      "reason": "cannot read the file from Forgejo (HTTP 403)"}
    assert out[2]["status"] == "failed" and out[2]["error"] == "cannot read the file from Forgejo (HTTP 403)"


def test_a_file_that_arrives_short_or_is_stored_differently_is_a_failure_and_stays() -> None:
    forgejo, github = both()
    forgejo.short = True
    failures, out = run(forgejo, github, do_apply=True)
    assert failures == 3 and out[1]["error"] == f"Forgejo sent {len(BUNDLE) - 1} bytes, the release lists {len(BUNDLE)}"
    assert not any(write[1].startswith("uploads") for write in github.writes)
    forgejo, github = both()
    github.damage = True
    failures, out = run(forgejo, github, do_apply=True)
    assert failures == 3 and out[1]["status"] == "failed" and "verified" not in out[1]
    assert out[1]["error"] == "GitHub holds another size than Forgejo"
    assert len(github.releases[APP][0]["assets"]) == 2  # reported, not removed
    failures, out = run(forgejo, github)
    assert [line["action"] for line in out] == ["ok", "differs", "differs", "ok", "differs"]


def test_more_than_one_page_of_releases_is_read_on_both_sides() -> None:
    forgejo, github = FakeForgejo(), FakeGitHub(ONE)
    for number in range(120):
        forgejo.add(f"v0.0.{number}", ONE)
        github.add(f"v0.0.{number}", ONE)
    github.add("made-on-github", ONE)
    failures, out = run(forgejo, github)
    assert failures == 0 and len(out) == 121 and out[0]["tag"] == "v0.0.0" and out[-1]["action"] == "unnamed"


def test_nothing_is_ever_deleted_or_replaced_and_forgejo_is_only_read() -> None:
    forgejo, github = both()
    forgejo.add("v1.2.0", THREE, {"example-app.flatpak": BUNDLE})
    github.add("v1.0.0", ONE, {"example-app.flatpak": b"another file"})
    github.add("made-on-github", TWO, {"old.txt": b"old"})
    run(forgejo, github, do_apply=True)
    run(forgejo, github, do_apply=True)
    # The made-up sides fail the test on any DELETE, PATCH or PUT and on any write to Forgejo.
    assert {(method, path.rsplit("/", 1)[1]) for method, path, _body in github.writes} == {("POST", "releases"),
                                                                                           ("POST", "assets")}
    assert github.releases[APP][0]["assets"][0]["size"] == len(b"another file")
    assert [release["tag_name"] for release in github.releases[APP]] == ["v1.0.0", "made-on-github", "v1.1.0"]
    source = (ROLE / "files/github_releases.py").read_text(encoding="utf-8")
    assert not any(word in source for word in ('"DELETE"', '"PATCH"', '"PUT"', "subprocess", "git push"))


def test_each_file_passes_through_a_private_directory_that_is_removed() -> None:
    forgejo, github = both()
    run(forgejo, github, do_apply=True)
    run(forgejo, github)
    assert len(forgejo.fetched) == 6 and {mode for _folder, mode in forgejo.folders} == {0o700}
    assert not any(folder.exists() for folder, _mode in forgejo.folders)


class Server(BaseHTTPRequestHandler):
    """A made-up server on this machine: the attachment address of Forgejo and the upload address of GitHub."""

    seen: ClassVar[list[tuple[str, str, str | None, bytes]]] = []

    def answer(self, status: int, body: bytes, location: str = "") -> None:
        self.send_response(status)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        Server.seen.append(("GET", self.path, self.headers.get("Authorization"), b""))
        if self.path == "/attachments/moved":
            self.answer(302, b"", f"http://127.0.0.1:{self.server.server_address[1]}/elsewhere")
        elif self.path == "/attachments/missing":
            self.answer(404, b"")
        else:
            self.answer(200, BUNDLE * 50)

    def do_POST(self) -> None:
        sent = self.rfile.read(int(self.headers["Content-Length"]))
        Server.seen.append(("POST", self.path, self.headers.get("Authorization"), sent))
        if "refused" in self.path:
            self.answer(422, json.dumps({"message": "Validation Failed"}).encode())
        else:
            self.answer(201, json.dumps({"id": 7, "name": "example app.flatpak", "size": len(sent)}).encode())

    def log_message(self, *_args: Any) -> None:
        return None


@pytest.fixture
def server(monkeypatch) -> Any:
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    Server.seen = []
    running = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=running.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{running.server_address[1]}"
    running.shutdown()
    running.server_close()


def test_a_file_is_read_from_forgejo_s_own_address_only_and_no_redirect_is_followed(server: str,
                                                                                   tmp_path: Path) -> None:
    fetch = PROGRAM["forgejo_fetch"](server, "example-forgejo-token")
    assert fetch({"uuid": "0000-example"}, tmp_path / "asset") == (len(BUNDLE) * 50, sha256(BUNDLE * 50))
    assert (tmp_path / "asset").read_bytes() == BUNDLE * 50
    assert Server.seen == [("GET", "/attachments/0000-example", "token example-forgejo-token", b"")]
    for name, status in (("moved", 302), ("missing", 404)):
        with pytest.raises(PROGRAM["UnreadableError"], match=f"cannot read the file from Forgejo \\(HTTP {status}\\)"):
            fetch({"uuid": name}, tmp_path / name)
    assert not any(path == "/elsewhere" for _method, path, _auth, _sent in Server.seen)
    with pytest.raises(PROGRAM["UnreadableError"]) as refused:
        PROGRAM["forgejo_fetch"]("http://127.0.0.1:1", "example-forgejo-token")({"uuid": "x"}, tmp_path / "none")
    assert "example-forgejo-token" not in str(refused.value)


def test_a_file_is_sent_to_github_s_upload_address_of_that_release(server: str, tmp_path: Path, monkeypatch) -> None:
    upload = PROGRAM["github_upload"]("example-github-token")
    monkeypatch.setitem(upload.__globals__, "UPLOADS", server)
    (tmp_path / "asset").write_bytes(BUNDLE * 50)
    status, answer = upload(APP, 42, "example app.flatpak", tmp_path / "asset")
    assert status == 201 and answer["size"] == len(BUNDLE) * 50
    assert Server.seen == [("POST", f"{BASE}/releases/42/assets?name=example%20app.flatpak",
                            "Bearer example-github-token", BUNDLE * 50)]
    assert upload("example-org/refused", 42, "a", tmp_path / "asset") == (422, {"message": "Validation Failed"})
    monkeypatch.setitem(upload.__globals__, "UPLOADS", "http://127.0.0.1:1")
    status, answer = upload(APP, 42, "a", tmp_path / "asset")
    assert status == 0 and "example-github-token" not in json.dumps(answer)


def test_the_command_line_reads_the_publisher_s_configuration_and_prints_no_token(tmp_path: Path, monkeypatch,
                                                                                  capsys) -> None:
    settings, config, token = tmp_path / "settings.json", tmp_path / "config.json", tmp_path / "forgejo-token"
    settings.write_text(json.dumps({"repositories": [{"name": "example-org/example-app", "tags": ["v*"]}],
                                    "config": str(config)}), encoding="utf-8")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.delenv("GH_TOKEN", raising=False)
    assert PROGRAM["main"]([str(settings)]) == 2
    monkeypatch.setenv("GH_TOKEN", "example-github-token")
    assert PROGRAM["main"]([str(settings)]) == 2 and "github_publish" in capsys.readouterr().err
    token.write_text("example-forgejo-token\n", encoding="utf-8")
    config.write_text(json.dumps({"forgejo_api": "http://127.0.0.1:1/api/v1", "forgejo_git": "http://127.0.0.1:1",
                                  "forgejo_token_file": str(token)}), encoding="utf-8")
    assert PROGRAM["main"]([str(settings), "--apply"]) == 1  # nothing listens there: an error line, no trace
    printed = capsys.readouterr()
    lines = [json.loads(line) for line in printed.out.splitlines()]
    assert lines == [{"action": "error", "repository": APP, "reason": "cannot read the releases on Forgejo (HTTP 0)"},
                     {"action": "done", "applied": True, "failures": 1}]
    assert "example-github-token" not in printed.out + printed.err
    assert "example-forgejo-token" not in printed.out + printed.err
    assert PROGRAM["main"]([]) == 2 and PROGRAM["main"](["--apply"]) == 2


def test_the_role_declares_and_documents_the_entry_point() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text(encoding="utf-8"))
    specs = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text(encoding="utf-8"))["argument_specs"]
    names = sorted(name for name in defaults if name.startswith("forgejo_github_releases"))
    assert names == ["forgejo_github_releases", "forgejo_github_releases_mode"]
    options = specs["github_releases"]["options"]
    readme = (ROLE / "README.md").read_text(encoding="utf-8")
    tasks = (ROLE / "tasks/github_releases.yml").read_text(encoding="utf-8")
    for name in names:
        assert name in options and f"`{name}`" in readme and name in tasks, name
    assert defaults["forgejo_github_releases_mode"] == "plan" and defaults["forgejo_github_releases"] == []
    token_task = tasks.split("Read the owner's GitHub token from gh", 1)[1].split("- name:", 1)[0]
    assert "no_log: true" in token_task
    assert "forgejo_github_publish_config_dir" in tasks and "forgejo_github_publish_token_file" not in tasks
    assert tasks.index("always:") < tasks.index("Remove the working directory")
    guide = (ROLE / "docs/github-releases.md").read_text(encoding="utf-8")
    for word in ("ok", "create_release", "upload_asset", "differs", "unnamed", "error", "publish the branch first"):
        assert word in guide, word
    assert "github-releases.md" in (ROLE / "docs/architecture.md").read_text(encoding="utf-8")
    assert "github-releases.md" in readme
