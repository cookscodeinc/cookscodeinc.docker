# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Behaviour of the optional Forgejo <-> GitHub sync against real local git repositories."""

import json
import os
import runpy
import subprocess
from pathlib import Path
from typing import Any

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "roles"
    / "forgejo"
    / "files"
    / "github_sync.py"
)
MOD = runpy.run_path(str(SCRIPT), run_name="github_sync_under_test")
ENV = {
    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
    "HOME": "/nonexistent",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}
DEFAULT_SPEC = {
    "forgejo": "o/r",
    "check_command": [],
    "github": "o/r",
    "publish": ["main"],
    "intake_pull_requests": False,
}


def git(cwd: Path, *args: str) -> str:
    """Run git in a test directory and return its output."""
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        env=ENV,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


class FakeForgejo:
    """In-memory stand-in for the Forgejo pull request API."""

    def __init__(self) -> None:
        self.pulls: list[dict[str, Any]] = []
        self.deleted: list[str] = []

    def call(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        ok: tuple[int, ...] = (200,),
    ) -> Any:
        """Answer the few requests the sync makes."""
        if method == "GET" and "/pulls?" in path:
            return [p for p in self.pulls if p["state"] == "open"]
        if method == "POST" and path.endswith("/pulls") and payload is not None:
            pr = {
                "number": len(self.pulls) + 1,
                "state": "open",
                "head": {"ref": payload["head"]},
                "base": {"ref": payload["base"]},
                "title": payload["title"],
            }
            self.pulls.append(pr)
            return pr
        if method == "PATCH" and payload is not None:
            self.pulls[int(path.rsplit("/", 1)[1]) - 1]["state"] = payload["state"]
            return None
        if method == "DELETE":
            self.deleted.append(path.rsplit("/", 1)[1])
            return None
        raise AssertionError((method, path))


class FakeGitHub:
    """In-memory stand-in for the GitHub pull request API."""

    def __init__(
        self,
        open_prs: list[dict[str, Any]] | None = None,
        closed: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.open_prs = open_prs or []
        self.closed = closed or {}

    def call(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        ok: tuple[int, ...] = (200,),
    ) -> Any:
        """Return open pull requests on the first page, or one closed pull request."""
        if "/pulls?" in path:
            return self.open_prs if "page=1" in path else []
        return self.closed[path.rsplit("/", 1)[1]]


@pytest.fixture(name="world")
def fixture_world(tmp_path: Path) -> dict[str, Path]:
    """Two identical bare repositories standing in for Forgejo and GitHub, plus a cache."""
    seed = tmp_path / "seed"
    git(tmp_path, "init", "-q", "-b", "main", str(seed))
    (seed / "README").write_text("v1\n", encoding="utf-8")
    git(seed, "add", "README")
    git(seed, "commit", "-q", "-m", "init")
    git(seed, "branch", "develop")
    forgejo, github = tmp_path / "forgejo.git", tmp_path / "github.git"
    for remote in (forgejo, github):
        git(tmp_path, "clone", "-q", "--bare", str(seed), str(remote))
    cache = tmp_path / "cache.git"
    git(tmp_path, "init", "-q", "--bare", str(cache))
    return {
        "tmp": tmp_path,
        "seed": seed,
        "forgejo": forgejo,
        "github": github,
        "cache": cache,
    }


def commit(world: dict[str, Path], remote: str, branch: str, name: str) -> str:
    """Add one commit to a branch of a remote and return its SHA."""
    work = world["tmp"] / f"w-{name}"
    git(world["tmp"], "clone", "-q", "-b", branch, str(world[remote]), str(work))
    (work / name).write_text(name, encoding="utf-8")
    git(work, "add", name)
    git(work, "commit", "-q", "-m", name)
    git(work, "push", "-q", "origin", branch)
    return git(work, "rev-parse", "HEAD")


def run(
    world: dict[str, Path],
    spec: dict[str, Any] | None = None,
    forgejo: FakeForgejo | None = None,
    github: FakeGitHub | None = None,
) -> tuple[list[dict[str, Any]], FakeForgejo]:
    """Run one sync pass and return the logged events and the Forgejo fake."""
    events: list[dict[str, Any]] = []
    forgejo = forgejo or FakeForgejo()
    sync = MOD["RepoSync"](
        spec or DEFAULT_SPEC,
        MOD["Git"](world["cache"], ENV),
        (forgejo, github or FakeGitHub()),
        (str(world["forgejo"]), str(world["github"])),
        events.append,
    )
    sync.run()
    return events, forgejo


def head(remote: Path, branch: str) -> str:
    """Return the commit a branch points to."""
    return git(remote, "rev-parse", f"refs/heads/{branch}")


def add_signature_branch(world: dict[str, Path]) -> None:
    """Create the same cla-signatures branch on both sides."""
    git(world["seed"], "branch", "cla-signatures")
    for remote in ("forgejo", "github"):
        git(world["seed"], "push", "-q", str(world[remote]), "cla-signatures")


SIGNATURE_SPEC = {
    "forgejo": "o/r",
    "check_command": [],
    "github": "o/r",
    "publish": [],
    "copy_from_github": ["cla-signatures"],
    "intake_pull_requests": False,
}
INTAKE_SPEC = {
    "forgejo": "o/r",
    "check_command": [],
    "github": "o/r",
    "publish": [],
    "intake_pull_requests": True,
}


def test_publishes_forgejo_main_by_fast_forward(world: dict[str, Path]) -> None:
    sha = commit(world, "forgejo", "main", "feature")
    events, _ = run(world)
    assert head(world["github"], "main") == sha
    assert events == [
        {"repository": "o/r", "action": "published", "branch": "main", "sha": sha}
    ]


def test_never_overwrites_github_and_opens_a_forgejo_pull_request(
    world: dict[str, Path],
) -> None:
    local = commit(world, "forgejo", "main", "ours")
    public = commit(world, "github", "main", "theirs")
    events, forgejo = run(world)
    assert head(world["github"], "main") == public
    assert head(world["forgejo"], "main") == local
    assert head(world["forgejo"], "github-sync-main") == public
    assert [(p["head"]["ref"], p["base"]["ref"]) for p in forgejo.pulls] == [
        ("github-sync-main", "main")
    ]
    assert events[-1]["action"] == "intake_pending"


def test_github_only_changes_arrive_as_a_pull_request_not_a_push(
    world: dict[str, Path],
) -> None:
    public = commit(world, "github", "main", "dependabot")
    before = head(world["forgejo"], "main")
    _, forgejo = run(world)
    assert head(world["forgejo"], "main") == before
    assert head(world["forgejo"], "github-sync-main") == public
    assert len(forgejo.pulls) == 1


def test_repeat_runs_do_not_duplicate_pull_requests(world: dict[str, Path]) -> None:
    commit(world, "github", "main", "theirs")
    forgejo = FakeForgejo()
    run(world, forgejo=forgejo)
    run(world, forgejo=forgejo)
    assert len(forgejo.pulls) == 1


def test_copies_github_owned_branch_by_fast_forward_only(
    world: dict[str, Path],
) -> None:
    add_signature_branch(world)
    signed = commit(world, "github", "cla-signatures", "signature")
    events, _ = run(world, spec=SIGNATURE_SPEC)
    assert head(world["forgejo"], "cla-signatures") == signed
    assert events == [
        {
            "repository": "o/r",
            "action": "copied",
            "branch": "cla-signatures",
            "sha": signed,
        }
    ]


def test_diverged_github_owned_branch_is_reported_not_forced(
    world: dict[str, Path],
) -> None:
    add_signature_branch(world)
    local = commit(world, "forgejo", "cla-signatures", "local")
    commit(world, "github", "cla-signatures", "public")
    events, _ = run(world, spec=SIGNATURE_SPEC)
    assert head(world["forgejo"], "cla-signatures") == local
    assert events[-1]["action"] == "copy_diverged"


def forgejo_only_signature_branch(world: dict[str, Path]) -> str:
    """A cla-signatures branch that only Forgejo has, as after GitHub's repository was just created."""
    git(world["seed"], "branch", "cla-signatures")
    git(world["seed"], "push", "-q", str(world["forgejo"]), "cla-signatures")
    return commit(world, "forgejo", "cla-signatures", "record")


def has_branch(remote: Path, branch: str) -> bool:
    """Whether a remote has the branch."""
    done = subprocess.run(
        ["git", "-C", str(remote), "rev-parse", "-q", "--verify", f"refs/heads/{branch}"],
        capture_output=True,
        check=False,
    )
    return done.returncode == 0


def test_gives_github_the_signature_branch_it_does_not_have(
    world: dict[str, Path],
) -> None:
    record = forgejo_only_signature_branch(world)
    events, _ = run(world, spec=SIGNATURE_SPEC)
    assert head(world["github"], "cla-signatures") == record
    assert head(world["forgejo"], "cla-signatures") == record
    assert events == [
        {
            "repository": "o/r",
            "action": "seeded",
            "branch": "cla-signatures",
            "sha": record,
        }
    ]
    again, _ = run(world, spec=SIGNATURE_SPEC)
    assert again == []


def test_signature_branch_goes_to_github_after_the_published_branches(
    world: dict[str, Path],
) -> None:
    forgejo_only_signature_branch(world)
    commit(world, "forgejo", "main", "work")
    events, _ = run(world, spec={**SIGNATURE_SPEC, "publish": ["main"]})
    assert [event["action"] for event in events] == ["published", "seeded"]
    assert [event["branch"] for event in events] == ["main", "cla-signatures"]


def test_refused_signature_branch_stops_every_push(world: dict[str, Path]) -> None:
    forgejo_only_signature_branch(world)
    work = commit(world, "forgejo", "main", "work")
    spec = {**SIGNATURE_SPEC, "publish": ["main"], "check_command": ["/bin/false"]}
    with pytest.raises(MOD["SyncError"]):
        run(world, spec=spec)
    assert not has_branch(world["github"], "cla-signatures")
    assert head(world["github"], "main") != work


def test_imports_open_fork_pull_request_for_review(world: dict[str, Path]) -> None:
    sha = commit(world, "github", "develop", "contribution")
    git(world["github"], "update-ref", "refs/pull/7/head", sha)
    git(
        world["github"],
        "update-ref",
        "refs/heads/develop",
        head(world["forgejo"], "develop"),
    )
    pull = {
        "number": 7,
        "title": "Fix typo",
        "base": {"ref": "develop"},
        "head": {"sha": sha},
        "html_url": "https://github.com/o/r/pull/7",
        "user": {"login": "contributor"},
    }
    events, forgejo = run(world, spec=INTAKE_SPEC, github=FakeGitHub(open_prs=[pull]))
    assert head(world["forgejo"], "github-pr-7") == sha
    assert forgejo.pulls[0]["head"]["ref"] == "github-pr-7"
    assert forgejo.pulls[0]["base"]["ref"] == "develop"
    assert {
        "repository": "o/r",
        "action": "pull_request_imported",
        "github_pr": 7,
        "sha": sha,
    } in events


def test_retires_imported_pull_request_closed_without_merge(
    world: dict[str, Path],
) -> None:
    forgejo = FakeForgejo()
    forgejo.pulls.append(
        {
            "number": 1,
            "state": "open",
            "head": {"ref": "github-pr-9"},
            "base": {"ref": "develop"},
        }
    )
    github = FakeGitHub(closed={"9": {"state": "closed", "merged": False}})
    events, forgejo = run(world, spec=INTAKE_SPEC, forgejo=forgejo, github=github)
    assert forgejo.pulls[0]["state"] == "closed"
    assert forgejo.deleted == ["github-pr-9"]
    assert events[-1]["action"] == "pull_request_retired"


def test_keeps_imported_pull_request_that_was_merged_upstream(
    world: dict[str, Path],
) -> None:
    forgejo = FakeForgejo()
    forgejo.pulls.append(
        {
            "number": 1,
            "state": "open",
            "head": {"ref": "github-pr-9"},
            "base": {"ref": "develop"},
        }
    )
    github = FakeGitHub(closed={"9": {"state": "closed", "merged": True}})
    run(world, spec=INTAKE_SPEC, forgejo=forgejo, github=github)
    assert forgejo.pulls[0]["state"] == "open"
    assert forgejo.deleted == []


def test_refuses_to_force_push_a_branch_it_does_not_own(world: dict[str, Path]) -> None:
    sync = MOD["RepoSync"](
        DEFAULT_SPEC,
        MOD["Git"](world["cache"], ENV),
        (FakeForgejo(), FakeGitHub()),
        (str(world["forgejo"]), str(world["github"])),
        lambda record: None,
    )
    with pytest.raises(MOD["SyncError"]):
        sync.push(
            str(world["github"]), head(world["github"], "main"), "main", force=True
        )


@pytest.mark.parametrize(
    "spec",
    [
        {"forgejo": "o/r", "github": "bad name", "publish": ["main"]},
        {"forgejo": "o/r", "github": "o/r", "publish": ["github-pr-1"]},
        {
            "forgejo": "o/r",
            "check_command": [],
            "github": "o/r",
            "publish": ["main"],
            "copy_from_github": ["main"],
        },
        {"forgejo": "o/r", "github": "o/r", "publish": ["../main"]},
    ],
)
def test_rejects_unsafe_configuration(spec: dict[str, Any]) -> None:
    with pytest.raises(MOD["SyncError"]):
        MOD["validate"]({"repositories": [spec]})


def test_rejects_empty_configuration() -> None:
    with pytest.raises(MOD["SyncError"]):
        MOD["validate"]({"repositories": []})


def write_config(tmp_path: Path) -> Path:
    """Write a complete configuration with placeholder credential files."""
    for name in ("forgejo-token", "github-token", "known_hosts", "key"):
        (tmp_path / name).write_text("value\n", encoding="utf-8")
    config = {
        "state_dir": str(tmp_path),
        "forgejo_api": "http://127.0.0.1:3300/api/v1",
        "forgejo_git": "http://127.0.0.1:3300/",
        "forgejo_token_file": str(tmp_path / "forgejo-token"),
        "github_token_file": str(tmp_path / "github-token"),
        "known_hosts": str(tmp_path / "known_hosts"),
        "repositories": [
            {"forgejo": "o/r", "github": "o/r", "check_command": [], "deploy_key": str(tmp_path / "key")}
        ],
    }
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def test_validate_mode_checks_credentials_without_network(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert MOD["main"](["--config", str(write_config(tmp_path)), "--validate"]) == 0
    assert '"validated"' in capsys.readouterr().out


def test_validate_mode_rejects_missing_credential(tmp_path: Path) -> None:
    path = write_config(tmp_path)
    (tmp_path / "github-token").write_text("", encoding="utf-8")
    with pytest.raises(MOD["SyncError"]):
        MOD["main"](["--config", str(path), "--validate"])


def test_git_credential_header_is_scoped_to_forgejo_url(tmp_path: Path) -> None:
    config = json.loads(write_config(tmp_path).read_text(encoding="utf-8"))
    env = MOD["git_env"](config, config["repositories"][0], "secret-token")
    assert env["GIT_CONFIG_KEY_0"] == "http.http://127.0.0.1:3300/.extraHeader"
    assert "StrictHostKeyChecking=yes" in env["GIT_SSH_COMMAND"]
