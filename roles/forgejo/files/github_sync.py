#!/usr/bin/python3
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keep approved local Forgejo repositories and their GitHub copies in step without losing work.

Forgejo is where merges happen; GitHub is the public front door.
* Publish: approved branches move from Forgejo to GitHub by fast-forward only.
* Intake: anything new on GitHub (commits on published branches, open fork pull requests,
  GitHub-owned branches such as cla-signatures) is brought into Forgejo. Published-branch
  changes always arrive as a Forgejo pull request, never as a direct push.
* A GitHub-owned branch that GitHub does not have at all (a repository that was just created) is
  given to GitHub once, as an exact copy of Forgejo's branch. From then on GitHub owns it.
* Divergence is never resolved automatically: the sync opens a Forgejo pull request instead.
Only the sync-owned ``github-pr-N`` and ``github-sync-<branch>`` Forgejo branches are ever
rewritten. Every other ref update on either side is a plain, non-forced push.
"""

import argparse
import fcntl
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

NAME = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}\Z")
SYNC_PREFIXES = ("github-pr-", "github-sync-")

Log = Callable[[dict[str, Any]], None]


class SyncError(RuntimeError):
    """A condition that stops one repository but never the others."""


class Api:
    """Minimal JSON client; Forgejo and GitHub differ only in base URL and auth header."""

    def __init__(self, base: str, token: str, scheme: str) -> None:
        self.base, self.auth = base.rstrip("/"), f"{scheme} {token}"

    def call(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        ok: tuple[int, ...] = (200,),
    ) -> Any:
        """Send one request and return the decoded JSON body, or None when empty."""
        data = None if payload is None else json.dumps(payload).encode()
        headers = {
            "Authorization": self.auth,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "cookscodeinc-forgejo-github-sync",
        }
        req = urllib.request.Request(
            self.base + path, data=data, method=method, headers=headers
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                status, body = resp.status, resp.read()
        except urllib.error.HTTPError as error:
            status, body = error.code, error.read()
        if status not in ok:
            raise SyncError(f"{method} {path} -> HTTP {status}")
        return json.loads(body) if body.strip() else None


class Git:
    """Run git in the local bare cache for one repository."""

    def __init__(self, cache: Path, env: dict[str, str]) -> None:
        self.cache, self.env = cache, env

    def run(self, *args: str, check: bool = True) -> "subprocess.CompletedProcess[str]":
        """Run one git command; raise SyncError on failure when check is set."""
        proc = subprocess.run(
            ["git", "-C", str(self.cache), *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
        if check and proc.returncode:
            raise SyncError(f"git {args[0]} failed: {proc.stderr.strip()[-300:]}")
        return proc

    def rev(self, ref: str) -> str | None:
        """Return the commit a ref points to, or None when it does not exist."""
        proc = self.run("rev-parse", "-q", "--verify", ref + "^{commit}", check=False)
        return proc.stdout.strip() or None

    def is_ancestor(self, older: str, newer: str) -> bool:
        """Report whether older is reachable from newer."""
        return (
            self.run(
                "merge-base", "--is-ancestor", older, newer, check=False
            ).returncode
            == 0
        )


class RepoSync:
    """Synchronize one Forgejo repository with its GitHub copy."""

    def __init__(
        self,
        spec: dict[str, Any],
        git: Git,
        apis: tuple[Any, Any],
        remotes: tuple[str, str],
        log: Log,
    ) -> None:
        self.spec, self.git, self.log = spec, git, log
        self.forgejo, self.github = apis
        self.fj_remote, self.gh_remote = remotes
        self.fj_api = "/repos/" + spec["forgejo"]
        self.gh_api = "/repos/" + spec["github"]
        self.checked: set[str] = set()

    def event(self, action: str, **detail: Any) -> None:
        """Record one action as a JSON log line."""
        self.log({"repository": self.spec["forgejo"], "action": action, **detail})

    def fetch(self) -> None:
        """Refresh both sides into separate ref namespaces of the cache."""
        self.git.run(
            "fetch",
            "-q",
            "--prune",
            "--no-tags",
            self.fj_remote,
            "+refs/heads/*:refs/forgejo/*",
        )
        self.git.run(
            "fetch",
            "-q",
            "--prune",
            "--no-tags",
            self.gh_remote,
            "+refs/heads/*:refs/github/*",
        )

    def push(self, remote: str, sha: str, branch: str, force: bool = False) -> None:
        """Push an exact commit to a branch; force only for sync-owned branches."""
        if force and not branch.startswith(SYNC_PREFIXES):
            raise SyncError(f"Refusing to force-push non-sync branch {branch}")
        refspec = ("+" if force else "") + f"{sha}:refs/heads/{branch}"
        self.git.run("push", "-q", "--no-verify", remote, refspec)

    def ensure_forgejo_pr(self, head: str, base: str, title: str, body: str) -> int:
        """Return the open Forgejo pull request for head->base, creating it once."""
        for pr in self.forgejo.call("GET", f"{self.fj_api}/pulls?state=open&limit=50"):
            if pr["head"]["ref"] == head and pr["base"]["ref"] == base:
                return int(pr["number"])
        payload = {"head": head, "base": base, "title": title, "body": body}
        pr = self.forgejo.call("POST", f"{self.fj_api}/pulls", payload, ok=(201,))
        return int(pr["number"])

    def pending(self, branch: str) -> str | None:
        """The commit that publishing this branch would push to GitHub, if any."""
        local, public = self.git.rev(f"refs/forgejo/{branch}"), self.git.rev(
            f"refs/github/{branch}"
        )
        if local is None or local == public:
            return None
        if public is None or self.git.is_ancestor(public, local):
            return str(local)
        return None

    def check(self, sha: str) -> None:
        """Ask the configured command whether this commit may go to GitHub; only exit status 0 is a yes.

        An empty command means no check. A configuration without the setting is refused, so that an old
        configuration never publishes unchecked. The command gets no token.
        """
        command = self.spec.get("check_command")
        if command is None:
            raise SyncError("The configuration has no check_command; nothing is pushed")
        if not command or sha in self.checked:
            return
        argv = [*command, "--git-dir", str(self.git.cache), "--commit", sha]
        argv += ["--repository", self.spec["forgejo"]]
        env = {key: self.git.env[key] for key in ("PATH", "HOME") if key in self.git.env}
        try:
            proc = subprocess.run(
                argv, env=env, capture_output=True, text=True, timeout=1800, check=False
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise SyncError(f"The check could not run; nothing is pushed: {error}") from error
        if proc.returncode:
            report = (proc.stdout + proc.stderr)[-4000:]
            raise SyncError(f"The check refused {sha}; nothing is pushed.\n{report}")
        self.checked.add(sha)

    def publish(self, branch: str) -> None:
        """Fast-forward GitHub to Forgejo, or open a Forgejo pull request for GitHub-only commits."""
        local, public = self.git.rev(f"refs/forgejo/{branch}"), self.git.rev(
            f"refs/github/{branch}"
        )
        if local is None or local == public:
            return
        if public is None or self.git.is_ancestor(public, local):
            self.check(local)
            self.push(self.gh_remote, local, branch)
            self.event("published", branch=branch, sha=local)
            return
        head = "github-sync-" + branch.replace("/", "-")
        self.push(self.fj_remote, public, head, force=True)
        number = self.ensure_forgejo_pr(
            head,
            branch,
            f"Sync GitHub changes into {branch}",
            f"GitHub `{branch}` has commits that are not on Forgejo `{branch}`. Merge this pull "
            "request on Forgejo; the next sync run then publishes the result to GitHub.",
        )
        self.event(
            "intake_pending",
            branch=branch,
            github=public,
            forgejo=local,
            pull_request=number,
        )

    def copy_from_github(self, branch: str) -> None:
        """Fast-forward a GitHub-owned branch into Forgejo; report divergence."""
        public, local = self.git.rev(f"refs/github/{branch}"), self.git.rev(
            f"refs/forgejo/{branch}"
        )
        if public is None or public == local:
            return
        if local is None or self.git.is_ancestor(local, public):
            self.push(self.fj_remote, public, branch)
            self.event("copied", branch=branch, sha=public)
        else:
            self.event("copy_diverged", branch=branch, github=public, forgejo=local)

    def seed_pending(self, branch: str) -> str | None:
        """The commit that would give GitHub a GitHub-owned branch it does not have at all, if any."""
        local = self.git.rev(f"refs/forgejo/{branch}")
        if local is None or self.git.rev(f"refs/github/{branch}") is not None:
            return None
        return str(local)

    def seed_github(self, branch: str) -> None:
        """Give GitHub a GitHub-owned branch it lacks: Forgejo's branch as it is.

        A repository that was just created on GitHub has no cla-signatures branch, and nothing there
        would ever create it. This is the one time such a branch goes from Forgejo to GitHub: as a new
        branch, an exact copy. Once GitHub has it, GitHub owns it again and it is only copied home.
        """
        if sha := self.seed_pending(branch):
            self.check(sha)
            self.push(self.gh_remote, sha, branch)
            self.event("seeded", branch=branch, sha=sha)

    def import_pull_request(self, pr: dict[str, Any]) -> None:
        """Mirror one open GitHub pull request to a Forgejo branch and pull request."""
        number, sha = int(pr["number"]), str(pr["head"]["sha"])
        branch = f"github-pr-{number}"
        if self.git.rev(f"refs/forgejo/{branch}") != sha:
            refspec = f"+refs/pull/{number}/head:refs/github-pull/{number}"
            self.git.run("fetch", "-q", "--no-tags", self.gh_remote, refspec)
            if self.git.rev(f"refs/github-pull/{number}") != sha:
                raise SyncError(f"GitHub PR {number} moved during fetch")
            self.push(self.fj_remote, sha, branch, force=True)
            self.event("pull_request_imported", github_pr=number, sha=sha)
        self.ensure_forgejo_pr(
            branch,
            pr["base"]["ref"],
            f"GitHub #{number}: {pr['title']}"[:250],
            f"Imported from {pr['html_url']} by @{pr['user']['login']}.\n\n"
            "Review and merge here. When the merged branch is published, GitHub marks the "
            "original pull request as merged with the contributor's commits intact.",
        )

    def intake_pull_requests(self) -> None:
        """Import every open GitHub pull request that targets an intake base."""
        bases = set(self.spec.get("intake_bases", ["develop"]))
        open_numbers: set[int] = set()
        page = 1
        while True:
            rows = self.github.call(
                "GET", f"{self.gh_api}/pulls?state=open&per_page=100&page={page}"
            )
            for pr in rows:
                if pr["base"]["ref"] in bases:
                    open_numbers.add(int(pr["number"]))
                    self.import_pull_request(pr)
            if len(rows) < 100:
                break
            page += 1
        self.retire_closed(open_numbers)

    def retire_closed(self, open_numbers: set[int]) -> None:
        """Close Forgejo copies of GitHub pull requests closed without merging."""
        for pr in self.forgejo.call("GET", f"{self.fj_api}/pulls?state=open&limit=50"):
            match = re.fullmatch(r"github-pr-(\d+)", pr["head"]["ref"])
            if not match or int(match.group(1)) in open_numbers:
                continue
            upstream = self.github.call("GET", f"{self.gh_api}/pulls/{match.group(1)}")
            if upstream["state"] == "closed" and not upstream.get("merged"):
                self.forgejo.call(
                    "PATCH",
                    f"{self.fj_api}/pulls/{pr['number']}",
                    {"state": "closed"},
                    ok=(201,),
                )
                self.forgejo.call(
                    "DELETE", f"{self.fj_api}/branches/{pr['head']['ref']}", ok=(204,)
                )
                self.event("pull_request_retired", github_pr=int(match.group(1)))

    def run(self) -> None:
        """Run one full synchronization pass for this repository."""
        self.fetch()
        for branch in self.spec.get("copy_from_github", []):
            self.copy_from_github(branch)
        if self.spec.get("intake_pull_requests", True):
            self.intake_pull_requests()
        branches = self.spec.get("publish", ["main"])
        owned = self.spec.get("copy_from_github", [])
        # Every commit is checked before the first one is pushed.
        for branch in branches:
            if sha := self.pending(branch):
                self.check(sha)
        for branch in owned:
            if sha := self.seed_pending(branch):
                self.check(sha)
        for branch in branches:
            self.publish(branch)
        # After the published branches: a new repository's first branch is never the signature branch.
        for branch in owned:
            self.seed_github(branch)


def validate(config: dict[str, Any]) -> None:
    """Reject configurations that could sync the wrong repository or branch."""
    repos = config["repositories"]
    if not isinstance(repos, list) or not repos:
        raise SyncError("No repositories configured")
    for spec in repos:
        if not (NAME.fullmatch(spec["forgejo"]) and NAME.fullmatch(spec["github"])):
            raise SyncError("Invalid repository name")
        for key in ("publish", "copy_from_github", "intake_bases"):
            for branch in spec.get(key, []):
                if not BRANCH.fullmatch(branch) or branch.startswith(SYNC_PREFIXES):
                    raise SyncError(f"Invalid branch {branch!r}")
        if set(spec.get("publish", ["main"])) & set(spec.get("copy_from_github", [])):
            raise SyncError("A branch cannot be both published and copied from GitHub")


def secret(path: str) -> str:
    """Read one non-empty credential file."""
    value = Path(path).read_text(encoding="utf-8").strip()
    if not value:
        raise SyncError(f"Empty credential {path}")
    return value


def git_env(
    config: dict[str, Any], spec: dict[str, Any], forgejo_token: str
) -> dict[str, str]:
    """Build a minimal git environment: Forgejo token header and a pinned per-repo SSH key."""
    ssh = (
        f"ssh -i {spec['deploy_key']} -o IdentitiesOnly=yes -o BatchMode=yes "
        f"-o StrictHostKeyChecking=yes -o UserKnownHostsFile={config['known_hosts']}"
    )
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(config["state_dir"]),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"http.{config['forgejo_git'].rstrip('/')}/.extraHeader",
        "GIT_CONFIG_VALUE_0": f"Authorization: token {forgejo_token}",
        "GIT_SSH_COMMAND": ssh,
    }


def run_all(config: dict[str, Any], only: str | None, state: Path) -> int:
    """Synchronize the selected repositories while holding the run lock."""
    forgejo_token = secret(config["forgejo_token_file"])
    forgejo = Api(config["forgejo_api"], forgejo_token, "token")
    github_api = config.get("github_api", "https://api.github.com")
    github = Api(github_api, secret(config["github_token_file"]), "Bearer")
    failures = 0
    for spec in config["repositories"]:
        if only and spec["forgejo"] != only:
            continue
        cache = state / "repos" / (spec["forgejo"].replace("/", "__") + ".git")
        if not cache.exists():
            subprocess.run(["git", "init", "-q", "--bare", str(cache)], check=True)
        remotes = (
            f"{config['forgejo_git'].rstrip('/')}/{spec['forgejo']}.git",
            f"git@github.com:{spec['github']}.git",
        )
        sync = RepoSync(
            {**spec, "check_command": config.get("check_command")},
            Git(cache, git_env(config, spec, forgejo_token)),
            (forgejo, github),
            remotes,
            lambda record: print(json.dumps(record), flush=True),
        )
        try:
            sync.run()
        except (SyncError, KeyError, ValueError) as error:
            failures += 1
            print(
                json.dumps(
                    {
                        "repository": spec["forgejo"],
                        "action": "failed",
                        "error": str(error),
                    }
                ),
                flush=True,
            )
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    """Synchronize every configured repository; return non-zero if any failed."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--config", default="/etc/cookscodeinc-forgejo-github-sync/config.json"
    )
    parser.add_argument("--repository", help="Sync only this Forgejo repository")
    parser.add_argument(
        "--validate",
        action="store_true",
        help="Check configuration and credential files without network access",
    )
    args = parser.parse_args(argv)
    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    validate(config)
    if args.validate:
        credentials = [
            config["forgejo_token_file"],
            config["github_token_file"],
            config["known_hosts"],
        ]
        for path in credentials + [
            spec["deploy_key"] for spec in config["repositories"]
        ]:
            secret(path)
        print(
            json.dumps(
                {"action": "validated", "repositories": len(config["repositories"])}
            )
        )
        return 0
    state = Path(config["state_dir"])
    with open(state / ".lock", "w", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(
                json.dumps({"action": "skipped", "reason": "previous run still active"})
            )
            return 0
        return run_all(config, args.repository, state)


if __name__ == "__main__":
    sys.exit(main())
