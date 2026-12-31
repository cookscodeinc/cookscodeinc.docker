# GitHub publish and contribution sync

Optional feature of the `cookscodeinc.docker.forgejo` role, enabled with
`forgejo_github_sync_enabled: true`. Default: off. For publishing only when you choose, use
`github_publish.py` (next section) and leave the timer off.

![Forgejo and GitHub sync architecture](github-sync.svg)

## Publish on demand (recommended): `github_publish.py`

Nothing goes to GitHub on a timer. You publish a repository
when you decide it is ready, so GitHub Actions runs once per publish instead of on
every local commit. `files/github_publish.py` runs the same safe steps as the
sync below, for the repositories you name:

1. GitHub-owned branches (`cla-signatures`) are fast-forwarded into Forgejo.
2. Open GitHub pull requests are imported as Forgejo pull requests (`github-pr-N`).
3. `develop` and the release branch (`main` or `master`, or the branches you pass with `--branch`) are pushed to
   GitHub fast-forward only, and only if they changed. If GitHub has commits that
   Forgejo lacks, nothing is pushed: a Forgejo pull request `github-sync-<branch>`
   brings them home first.
4. A GitHub-owned branch that GitHub does not have at all is given to GitHub as an exact copy of Forgejo's
   branch (`"action": "seeded"`, in a dry run `would_seed_github`). This is how a repository that was just
   created on GitHub gets its `cla-signatures` branch. A branch GitHub already has is never pushed.

It never force-pushes your branches.
Always look at `--dry-run` first: it prints every action and changes nothing.

```sh
python3 roles/forgejo/files/github_publish.py example-owner/example-repo --dry-run
python3 roles/forgejo/files/github_publish.py example-owner/example-repo
python3 roles/forgejo/files/github_publish.py example-owner/example-repo --branch develop
```

One-time setup to publish yourself (no sudo):

* GitHub: your existing `gh auth login` is used (`gh auth token`). To use a
  different token, set `github_token_file` in the config.
* Forgejo: create a token in Forgejo under **Settings → Applications** with
  repository read/write and issue/pull request write, and save it to
  `~/.config/github-publish/forgejo-token` (`chmod 600`).
* `~/.config/github-publish/config.json`:

  ```json
  {"forgejo_token_file": "~/.config/github-publish/forgejo-token", "repositories": {}}
  ```

  List repositories under `repositories` only to use `--all` or to map a
  different GitHub name: `{"owner/repo": {"github": "other-owner/repo"}}`.

A program that reaches Forgejo another way loads the file with `runpy` and calls `main(arguments, way)`; `token_way`
in the file shows what `way` returns.
If GitHub requires pull requests on `develop` or `main`, add the publishing
account (or a ruleset bypass for it) so its fast-forward push is accepted.

## Repositories match the Forgejo list: `github_repos.py`

`files/github_repos.py` makes the set of GitHub repositories match a list of your Forgejo
repositories. It changes repositories, never their
contents: publishing stays with `github_publish.py`, so it starts no GitHub Actions run. Plan by default; `--apply`
changes. The token comes from `GH_TOKEN`, for example from `gh auth token`.

| On GitHub | What apply does |
| --- | --- |
| Already under the listed owner and name | Nothing |
| Under a `previous_names` entry (same owner) | Renames it (GitHub keeps history, issues, pull requests, stars; the old name redirects) |
| Under its `previous_owner` (same name) | Transfers it to the listed owner (the old path redirects) |
| Nowhere | Creates it empty, private by default (`create_private`); public if it is named in `public` |
| Under the listed name, private, and named in `public` | Makes it public |
| Under the listed name and also under a previous name or owner | Stops for that repository and changes nothing |

`public` (a list of `owner/repo` names in the settings) is how a repository is shared: add its name and run
the program with `--apply`. A repository is never made private by
this program, so taking a name off the list changes nothing on GitHub.

It never deletes a repository, never makes one private, never changes an existing repository's settings other than
making a repository named in `public` public, and never pushes. Every applied step is read back from GitHub before
the next.


Local Forgejo is the private workshop: your team creates feature
branches, opens pull requests, runs CI on the isolated local runner and merges
there. GitHub is the public front door: it shows what you choose to publish
and is where outside people fork, open pull requests and sign the CLA.

This feature keeps the two in step without either side ever overwriting the
other. It replaces Forgejo's built-in push mirror, which force-overwrites the
remote, and pull mirror, which makes the local repository read-only. Neither
is safe for a repository that receives changes on both sides.

## Rules the sync follows

1. **All merges happen on Forgejo.** Nothing is merged on GitHub by the sync.
2. **Publishing is fast-forward only.** A published branch (default `main`) is
   pushed to GitHub only when GitHub's copy is an ancestor of Forgejo's. The
   push is never forced, so GitHub history can never be lost.
3. **GitHub changes arrive as pull requests.** If GitHub's copy of a
   published branch has commits Forgejo lacks (a merge in the GitHub UI, a
   Dependabot update, a conflict), the sync copies GitHub's tip to the Forgejo
   branch `github-sync-<branch>` and opens a Forgejo pull request into
   `<branch>`. After you merge it on Forgejo, the next run publishes the result.
   Divergence is never resolved automatically.
4. **Outside pull requests are imported for review.** Each open GitHub pull
   request targeting an intake base (default `develop`) is copied to the Forgejo
   branch `github-pr-<number>` with a Forgejo pull request that links back to
   GitHub. When you merge it on Forgejo and the base is later published, GitHub
   marks the original pull request merged with the contributor's commits and
   authorship intact (this relies on merge commits, the established method; a
   squash merge would not be recognised). If the contributor closes the GitHub
   pull request without merging, the sync closes the Forgejo copy and deletes
   its `github-pr-<number>` branch.
5. **GitHub-owned branches are copied, never edited.** Branches listed in
   `copy_from_github` (default `cla-signatures`, written by the GitHub CLA
   assistant) are fast-forwarded into Forgejo so local CLA checks see real
   signatures. If the Forgejo copy has diverged, the sync reports it and stops.
6. **Only sync-owned branches are ever rewritten.** `github-pr-*` and
   `github-sync-*` exist solely as mirrors of GitHub refs and may be updated
   when the contributor force-pushes. Every other ref update on either side is
   a plain push.
7. **Feature branches never leave Forgejo.** Only the branches you list in
   `publish` reach GitHub, so private work and its CI stay local and free.

## What runs where

| Component | Location | Notes |
| :--- | :--- | :--- |
| `github_sync.py` | `/opt/cookscodeinc-forgejo-github-sync/` | Root-owned, read-only to the service. |
| Configuration, tokens, deploy keys, pinned GitHub host keys | `/etc/cookscodeinc-forgejo-github-sync/` | `root:<sync user>`, mode `0640`; directory `0750`. |
| Local git cache and run lock | `/var/lib/cookscodeinc-forgejo-github-sync/` | Owned by the sync user, mode `0700`. |
| `cookscodeinc-forgejo-github-sync.service` | systemd, oneshot | Dedicated non-login account, `ProtectSystem=strict`, no capabilities. |
| `cookscodeinc-forgejo-github-sync.timer` | systemd | Runs every `forgejo_github_sync_interval` (default `5min`). |

The service runs on the Forgejo host, which has internet access. The isolated
CI runner never holds GitHub credentials and never contacts
GitHub; it only uses Forgejo.

## Credentials

Store every value in Ansible Vault. None is ever written to logs.

| Credential | Variable | Scope |
| :--- | :--- | :--- |
| Forgejo token | `forgejo_github_sync_forgejo_token` | A Forgejo account with write access to the synchronized repositories (push branches, open and close pull requests). Do not use an administrator token. |
| GitHub read token | `forgejo_github_sync_github_token` | Fine-grained personal access token or GitHub App token limited to the synchronized repositories, with read-only **Pull requests** and **Metadata**. Deploy keys cannot list pull requests, so this read token is required. |
| Deploy key per repository | `deploy_key` in each `forgejo_github_sync_repositories` item | SSH private key whose public half is added to that GitHub repository as a deploy key **with write access**. One key per repository; a key cannot reach any other repository. |

GitHub's SSH host keys are pinned automatically from
`https://api.github.com/meta` (TLS-authenticated) unless you set
`forgejo_github_sync_github_known_hosts` explicitly.

## GitHub-side setup for each repository

1. Generate a key pair on a trusted machine:
   `ssh-keygen -t ed25519 -N "" -C "forgejo-github-sync <repo>" -f <repo>-sync`
2. In the GitHub repository: **Settings → Deploy keys → Add deploy key**, paste
   `<repo>-sync.pub`, and tick **Allow write access**.
3. Put the private key in Vault as that repository's `deploy_key`.
4. **Protected published branches.** If `main` (or another published branch)
   requires pull requests on GitHub, a direct push is rejected. Add a
   repository ruleset (**Settings → Rules → Rulesets**) that targets the branch
   and lists the deploy key under **Bypass list → Deploy keys**. Keep the other
   protections (no deletion, no force push). Private repositories on GitHub
   Free have no branch protection and need no ruleset.
5. Stop merging on GitHub for published branches. Merges belong on Forgejo; a
   change made on GitHub is not lost, but it returns as a Forgejo pull request.

Before enabling a repository for the first time, compare GitHub and Forgejo:
the first run publishes only if GitHub's branch is an ancestor of Forgejo's,
and otherwise opens a `github-sync-<branch>` pull request, so nothing is
overwritten either way.

## Example inventory

```yaml
forgejo_github_sync_enabled: true
forgejo_github_sync_forgejo_token: "{{ vault_forgejo_github_sync_forgejo_token }}"
forgejo_github_sync_github_token: "{{ vault_forgejo_github_sync_github_token }}"
forgejo_github_sync_repositories:
  - forgejo: "cookscodeinc/cookscodeinc.docker"
    github: "cookscodeinc/cookscodeinc.docker"
    deploy_key: "{{ vault_github_sync_keys['cookscodeinc.docker'] }}"
  - forgejo: "example-owner/example-config"
    github: "example-owner/example-config"
    deploy_key: "{{ vault_github_sync_keys['example-config'] }}"
    publish:
      - "main"
      - "develop"
    copy_from_github: []
    intake_bases:
      - "develop"
      - "main"
```

Per-repository keys and their defaults:

| Key | Default | Meaning |
| :--- | :--- | :--- |
| `forgejo` | required | Forgejo `owner/repository`. |
| `github` | required | GitHub `owner/repository`. |
| `deploy_key` | required | SSH private key with write access to the GitHub repository. |
| `publish` | `forgejo_github_sync_default_publish` (`["main"]`) | Branches published Forgejo → GitHub by fast-forward. |
| `copy_from_github` | `forgejo_github_sync_default_copy_from_github` (`["cla-signatures"]`) | GitHub-owned branches fast-forwarded into Forgejo. Must not overlap `publish`. |
| `intake_pull_requests` | `true` | Import open GitHub pull requests as `github-pr-<n>`. |
| `intake_bases` | `forgejo_github_sync_default_intake_bases` (`["develop"]`) | GitHub pull request base branches to import. |

## Operating it

* Status: `systemctl list-timers cookscodeinc-forgejo-github-sync.timer`
* Log of every action, one JSON object per line:
  `journalctl -u cookscodeinc-forgejo-github-sync.service`
* Run now: `sudo systemctl start cookscodeinc-forgejo-github-sync.service`
* One repository, by hand:
  `sudo runuser -u forgejo-github-sync -- /usr/bin/python3 -I /opt/cookscodeinc-forgejo-github-sync/github_sync.py --repository owner/repo`
* Check configuration without network:
  add `--validate` to the command above.
* Turn it off: set `forgejo_github_sync_enabled: false` and run the role. The
  timer, units, program and credentials are removed; the git cache stays unless
  `forgejo_github_sync_remove_cache: true`. GitHub and Forgejo repositories are
  not changed.

A run that overlaps a previous one exits immediately (`skipped`). A failure in
one repository is logged and the others still run; the service exits non-zero
so `systemctl --failed` shows it.

## Log actions

| Action | Meaning |
| :--- | :--- |
| `published` | Forgejo branch fast-forwarded on GitHub. |
| `intake_pending` | GitHub had commits Forgejo lacks; review the `github-sync-<branch>` pull request on Forgejo. |
| `copied` | GitHub-owned branch fast-forwarded into Forgejo. |
| `copy_diverged` | Forgejo's copy of a GitHub-owned branch has its own commits; nothing changed. Investigate. |
| `pull_request_imported` | GitHub pull request copied to `github-pr-<n>`. |
| `pull_request_retired` | GitHub pull request closed without merge; Forgejo copy closed and its branch deleted. |
| `failed` | That repository stopped; the error explains why. Nothing partial is forced. |
| `skipped` | Previous run still active. |

## Testing

`tests/test_forgejo_github_sync.py` exercises the program against real local
git repositories that stand in for Forgejo and GitHub: fast-forward publish,
refusal to overwrite divergent history, pull request intake and retirement,
GitHub-owned branch copying and configuration validation. Live acceptance
(real tokens and deploy keys) is a separate step per repository and is not
claimed by the unit tests.
