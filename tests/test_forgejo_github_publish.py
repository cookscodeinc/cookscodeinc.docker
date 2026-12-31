"""github_publish: dry run changes nothing; real run fast-forwards; diverged GitHub is never overwritten."""

# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later

import re
import runpy
import subprocess
from pathlib import Path

import yaml

TOOL = Path(__file__).resolve().parents[1] / "roles/forgejo/files/github_publish.py"
ROLE = Path(__file__).resolve().parents[1] / "roles/forgejo"
IDENTITY = ["-c", "user.name=t", "-c", "user.email=t@example.com"]


class FakeApi:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def call(self, method, path, payload=None, ok=(200,)):
        self.calls.append((method, path))
        return [] if method == "GET" else {"number": 99}


def sh(*args: str, cwd: Path) -> str:
    return subprocess.run(
        args, cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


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
    spec = {
        "forgejo": "o/r",
        "check_command": [],
        "github": "o/r",
        "publish": ["develop"],
        "copy_from_github": [],
        "intake_pull_requests": False,
    }
    log: list[dict] = []

    def run(cls) -> FakeApi:
        forgejo = FakeApi()
        remotes = (str(tmp_path / "forgejo.git"), str(tmp_path / "github.git"))
        cls(
            spec,
            pub["Git"](tmp_path / "cache.git", env),
            (forgejo, FakeApi()),
            remotes,
            log.append,
        ).run()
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


def test_dry_run_names_the_signature_branch_a_new_github_repository_gets(tmp_path: Path) -> None:
    pub = runpy.run_path(str(TOOL), run_name="lib")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "GIT_TERMINAL_PROMPT": "0"}
    for name in ("forgejo.git", "github.git", "cache.git"):
        sh("git", "init", "-q", "--bare", name, cwd=tmp_path)
    work = tmp_path / "w"
    sh("git", "init", "-q", "-b", "cla-signatures", str(work), cwd=tmp_path)
    (work / "f").write_text("record")
    sh("git", "add", "f", cwd=work)
    sh("git", *IDENTITY, "commit", "-qm", "record", cwd=work)
    sh("git", "push", "-q", str(tmp_path / "forgejo.git"), "cla-signatures", cwd=work)
    spec = {
        "forgejo": "o/r",
        "check_command": [],
        "github": "o/r",
        "publish": [],
        "copy_from_github": ["cla-signatures"],
        "intake_pull_requests": False,
    }
    log: list[dict] = []
    remotes = (str(tmp_path / "forgejo.git"), str(tmp_path / "github.git"))
    pub["DryRun"](spec, pub["Git"](tmp_path / "cache.git", env), (FakeApi(), FakeApi()), remotes, log.append).run()
    assert [(entry["action"], entry["branch"]) for entry in log] == [
        ("would_push", "cla-signatures"),
        ("would_seed_github", "cla-signatures"),
    ]
    assert log[0]["to"] == "github" and log[0]["force"] is False
    listed = sh("git", "--git-dir", "github.git", "for-each-ref", cwd=tmp_path)
    assert listed == ""


def test_the_token_file_is_the_way_and_another_one_can_be_given(tmp_path: Path) -> None:
    pub = runpy.run_path(str(TOOL), run_name="lib")
    (tmp_path / "token").write_text("not-a-token\n", encoding="utf-8")
    config = {
        "forgejo_token_file": str(tmp_path / "token"),
        "forgejo_git": "http://git.example.com",
    }
    api, path, settings, address = pub["token_way"](config)
    assert isinstance(api, pub["Api"]) and path == "/usr/bin:/bin"
    assert settings == [
        ("http.http://git.example.com/.extraHeader", "Authorization: token not-a-token")
    ]
    assert address("o/r") == "http://git.example.com/o/r.git"
    defaults = pub["main"].__defaults__
    assert defaults is not None and defaults[-1] is pub["token_way"]


# Entry point github_publish: the steps of one person's setup, run with their own account.
def publish_tasks(items: list | None = None) -> list:
    if items is None:
        items = yaml.safe_load(
            (ROLE / "tasks/github_publish.yml").read_text(encoding="utf-8")
        )
    found: list = []
    for item in items:
        found.append(item)
        found.extend(publish_tasks(item.get("block", [])))
    return found


def test_publish_setup_never_logs_a_secret_and_never_becomes_root() -> None:
    secret = re.compile(r"user_input|b64decode|json\.sha1")
    checked = 0
    for task in publish_tasks():
        assert not task.get("become"), task["name"]
        if "block" in task:
            continue
        uses_secret = secret.search(yaml.safe_dump(task)) or task.get(
            "ansible.builtin.pause"
        )
        prints_token = task.get("ansible.builtin.command", {}).get("argv") == [
            "gh",
            "auth",
            "token",
        ]
        if uses_secret or prints_token:
            checked += 1
            assert task.get("no_log") is True, task["name"]
    assert checked >= 9


def test_publish_setup_revokes_only_its_own_token() -> None:
    deletes = [
        t
        for t in publish_tasks()
        if t.get("ansible.builtin.uri", {}).get("method") == "DELETE"
    ]
    assert len(deletes) == 1
    assert (
        deletes[0]["ansible.builtin.uri"]["url"]
        .strip()
        .endswith("/tokens/{{ forgejo_github_publish_token_name }}")
    )
