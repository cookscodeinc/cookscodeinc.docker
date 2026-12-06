"""github_publish: dry run changes nothing; real run fast-forwards; diverged GitHub is never overwritten."""

# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later

import runpy
import subprocess
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1] / "roles/forgejo/files/github_publish.py"
IDENTITY = ["-c", "user.name=t", "-c", "user.email=t@example.com"]


class FakeApi:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def call(self, method, path, payload=None, ok=(200,)):
        self.calls.append((method, path))
        return [] if method == "GET" else {"number": 99}


def sh(*args: str, cwd: Path) -> str:
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def test_publish_is_safe_in_every_direction(tmp_path: Path) -> None:
    pub = runpy.run_path(str(TOOL), run_name="lib")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "GIT_TERMINAL_PROMPT": "0"}
    for name in ("forgejo.git", "github.git", "cache.git"):
        sh("git", "init", "-q", "--bare", name, cwd=tmp_path)
    work = tmp_path / "w"
    sh("git", "init", "-q", "-b", "develop", str(work), cwd=tmp_path)

    def commit(message: str) -> None:
        (work / "f").write_text(message)
        sh("git", "add", "f", cwd=work)
        sh("git", *IDENTITY, "commit", "-qm", message, cwd=work)

    def tip(repo: str, branch: str = "develop") -> str:
        return sh("git", "--git-dir", repo, "rev-parse", branch, cwd=tmp_path)

    commit("one")
    for repo in ("forgejo.git", "github.git"):
        sh("git", "push", "-q", str(tmp_path / repo), "develop", cwd=work)
    commit("two")
    sh("git", "push", "-q", str(tmp_path / "forgejo.git"), "develop", cwd=work)
    spec = {"forgejo": "o/r", "github": "o/r", "publish": ["develop"], "copy_from_github": [],
            "intake_pull_requests": False}
    log: list[dict] = []

    def run(cls) -> FakeApi:
        forgejo = FakeApi()
        remotes = (str(tmp_path / "forgejo.git"), str(tmp_path / "github.git"))
        cls(spec, pub["Git"](tmp_path / "cache.git", env), (forgejo, FakeApi()), remotes, log.append).run()
        return forgejo

    before = tip("github.git")
    run(pub["DryRun"])
    assert tip("github.git") == before
    assert [entry["action"] for entry in log] == ["would_push", "would_publish"]

    run(pub["RepoSync"])
    assert tip("github.git") == tip("forgejo.git")

    sh("git", "fetch", "-q", str(tmp_path / "github.git"), "develop", cwd=work)
    sh("git", "reset", "-q", "--hard", "FETCH_HEAD", cwd=work)
    commit("made on github")
    sh("git", "push", "-q", str(tmp_path / "github.git"), "develop", cwd=work)
    github_tip, forgejo_tip = tip("github.git"), tip("forgejo.git")
    forgejo = run(pub["RepoSync"])
    assert tip("github.git") == github_tip
    assert tip("forgejo.git") == forgejo_tip
    assert tip("forgejo.git", "github-sync-develop") == github_tip
    assert ("POST", "/repos/o/r/pulls") in forgejo.calls


def test_local_only_repository_is_never_published(tmp_path: Path) -> None:
    config = tmp_path / "config.json"
    config.write_text('{"github_token_file": "%s", "repositories": {}}' % (tmp_path / "token"))
    (tmp_path / "token").write_text("x")
    pub = runpy.run_path(str(TOOL), run_name="lib")
    with pytest.raises(SystemExit, match="local only"):
        pub["main"](["jcook3701/ansible-config", "--config", str(config)])
