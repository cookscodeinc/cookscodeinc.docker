#!/usr/bin/python3
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Publish local Forgejo work to GitHub on demand, and bring GitHub changes back. Nothing runs on a timer.

    github-publish REPO [REPO ...] [--dry-run] [--branch develop --branch main] [--no-intake]
    github-publish --all [--dry-run]

REPO is a Forgejo name such as cookscodeinc/cookscodeinc.docker (the GitHub repository has the same name
unless the config maps it). For each repository, in this order:
  1. GitHub-owned branches (cla-signatures) are fast-forwarded into Forgejo.
  2. Open GitHub pull requests are imported as Forgejo pull requests (github-pr-N).
  3. Each chosen branch (default develop and the release branch, main or master) is pushed to GitHub, fast-forward only, and only if it changed.
     If GitHub has commits Forgejo lacks, nothing is pushed; a Forgejo pull request (github-sync-<branch>)
     brings them home instead.
Never force-pushes your branches. --dry-run prints every action and changes nothing on either side.

Who can run it:
  * You (jcook): GitHub access comes from your existing `gh auth login`; Forgejo access from the token file in
    the config (create it once in Forgejo: Settings -> Applications).
  * An agent (chat-gpt): GitHub access from the token file you gave it; Forgejo access through its managed socket.
Config: ~/.config/github-publish/config.json (see README.md).
"""

import argparse
import base64
import json
import os
import runpy
import subprocess
import sys
from pathlib import Path
from typing import Any, ClassVar

HERE = Path(__file__).resolve().parent
sync = runpy.run_path(str(HERE / "github_sync.py"))
RepoSync, Api, Git, SyncError = sync["RepoSync"], sync["Api"], sync["Git"], sync["SyncError"]
CONFIG = Path.home() / ".config" / "github-publish" / "config.json"
AGENT_TOOLS = Path.home() / ".forgejo-agent"


class SocketApi:
    """Forgejo API through the agent's managed socket (agents never hold a Forgejo token)."""

    def __init__(self) -> None:
        self.ns = runpy.run_path(str(AGENT_TOOLS / "forgejo-pr"), run_name="publish")
        self.client = self.ns["Client"]()

    def call(self, method, path, payload=None, ok=(200,)):
        conn = self.ns["LocalConnection"]("localhost", timeout=60)
        body = None if payload is None else json.dumps(payload)
        conn.request(method, "/api/v1" + path, body=body,
                     headers={"Authorization": self.client.auth, "Content-Type": "application/json"})
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        if resp.status not in ok:
            raise SyncError(f"{method} {path} -> HTTP {resp.status}")
        return json.loads(raw) if raw.strip() else None


class DryRun(RepoSync):
    """Report what a real run would do; change nothing anywhere."""

    RENAMED: ClassVar[dict[str, str]] = {"published": "would_publish", "copied": "would_copy_from_github",
               "intake_pending": "would_bring_github_changes_home", "pull_request_imported": "would_import_github_pr"}

    def event(self, action, **detail):
        super().event(self.RENAMED.get(action, action), **detail)

    def push(self, remote, sha, branch, force=False):
        side = "github" if remote == self.gh_remote else "forgejo"
        self.event("would_push", to=side, branch=branch, sha=sha, force=force)

    def ensure_forgejo_pr(self, head, base, title, body):
        self.event("would_open_forgejo_pr", head=head, base=base, title=title)
        return 0

    def retire_closed(self, open_numbers):
        return None

    def import_pull_request(self, pr):
        self.event("would_import_github_pr", github_pr=int(pr["number"]), title=pr["title"])


def release_branch(forgejo: Any, name: str) -> str:
    """The repository's release branch: its default branch (main or master), never develop."""
    default = forgejo.call("GET", f"/repos/{name}")["default_branch"]
    return default if default != "develop" else "main"


def github_token(config: dict[str, Any]) -> str:
    path = config.get("github_token_file")
    if path:
        value = Path(os.path.expanduser(path)).read_text(encoding="utf-8").strip()
    else:
        proc = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=False)
        value = proc.stdout.strip()
    if not value:
        raise SystemExit("No GitHub credential: run `gh auth login`, or set github_token_file in the config.")
    return value


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("repositories", nargs="*", help="Forgejo owner/repo names")
    parser.add_argument("--all", action="store_true", help="every repository in the config")
    parser.add_argument("--dry-run", action="store_true", help="show what would happen; change nothing")
    parser.add_argument("--branch", action="append", help="branch to publish (repeatable; default develop, main)")
    parser.add_argument("--no-intake", action="store_true", help="skip importing GitHub pull requests")
    parser.add_argument("--config", default=str(CONFIG))
    args = parser.parse_args(argv)
    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    mapping = config.get("repositories", {})
    names = sorted(mapping) if args.all else args.repositories
    if not names:
        parser.error("name at least one repository, or use --all")

    token = github_token(config)
    github = Api(config.get("github_api", "https://api.github.com"), token, "Bearer")
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    agent = config.get("forgejo") == "agent-socket"
    if agent:
        forgejo = SocketApi()
        path_env = f"{AGENT_TOOLS}:/usr/bin:/bin"
        fj_header = []
    else:
        fj_token = Path(os.path.expanduser(config["forgejo_token_file"])).read_text(encoding="utf-8").strip()
        forgejo = Api(config.get("forgejo_api", "http://127.0.0.1:3300/api/v1"), fj_token, "token")
        path_env = "/usr/bin:/bin"
        fj_header = [(f"http.{config.get('forgejo_git', 'http://127.0.0.1:3300')}/.extraHeader",
                      f"Authorization: token {fj_token}")]
    headers = [*fj_header, ("http.https://github.com/.extraHeader", f"Authorization: Basic {basic}")]
    state = Path(os.path.expanduser(config.get("cache_dir", "~/.cache/github-publish")))
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    env = {"PATH": path_env, "HOME": str(Path.home()), "GIT_TERMINAL_PROMPT": "0",
           "GIT_CONFIG_COUNT": str(len(headers))}
    for i, (key, value) in enumerate(headers):
        env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"] = key, value

    failures = 0
    for name in names:
        entry = mapping.get(name, {})
        spec = {
            "forgejo": name,
            "github": entry.get("github", name),
            "publish": args.branch or entry.get("publish", ["develop", release_branch(forgejo, name)]),
            "copy_from_github": entry.get("copy_from_github", ["cla-signatures"]),
            "intake_pull_requests": not args.no_intake and entry.get("intake_pull_requests", True),
            "intake_bases": entry.get("intake_bases", ["develop"]),
        }
        try:
            sync["validate"]({"repositories": [spec]})
            cache = state / (name.replace("/", "__") + ".git")
            if not cache.exists():
                subprocess.run(["git", "init", "-q", "--bare", str(cache)], check=True)
            fj_remote = f"forgejo::{name}" if agent else f"{config.get('forgejo_git', 'http://127.0.0.1:3300')}/{name}.git"
            remotes = (fj_remote, f"https://github.com/{spec['github']}.git")
            cls = DryRun if args.dry_run else RepoSync
            cls(spec, Git(cache, env), (forgejo, github), remotes,
                lambda record: print(json.dumps(record), flush=True)).run()
            print(json.dumps({"repository": name, "action": "done", "dry_run": args.dry_run}), flush=True)
        except (SyncError, KeyError, ValueError, OSError) as error:
            failures += 1
            print(json.dumps({"repository": name, "action": "failed", "error": str(error)}), flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
