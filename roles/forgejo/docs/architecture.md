# forgejo role: architecture

The `forgejo` role is a complete, private, GitHub-like forge that runs on one host: the Forgejo server, its CI/CD,
static site previews, a Flatpak repository for the apps it builds, and the bridges to GitHub. Every part is an
entry point of this one role.

This page is the map. Each part has its own guide (linked below); [operations.md](operations.md) covers running and
recovering it, and [packages.md](packages.md) covers distributing software and adding new package types.

## The rule: a complete Forgejo

A Forgejo installed with this role alone is complete: the server and everything that makes it like GitHub, with CI/CD,
Pages, package distribution and the bridges to GitHub. Other programs, automation included, use the published interface
below and never the role's internals.

## What runs where

![Where each part runs](images/where-each-part-runs.svg)

The diagram shows the reference installation; every address and port is a setting.

Every service binds to loopback unless a setting opens it, every account the services use is a restricted
read-only Forgejo account made for that service, and the only process that talks to GitHub is the GitHub sync,
with credentials from Ansible Vault. CI jobs never reach the internet except through the package proxy that the guest's network has (for example `cookscodeinc.utils.egress_proxy`).

## Entry points

Each entry point is run with `include_role` / `import_role` and `tasks_from: <name>`. Every one has its own
options in `meta/argument_specs.yml`; the ones with a lifecycle take `present`, `absent` and `teardown`.

| Entry point | What it manages | Installs on the host | Guide |
| --- | --- | --- | --- |
| `main` | The Forgejo server (Docker Compose, SQLite, rootless image) | Compose project in `/opt/forgejo` (service `web`, data volume) | [README](../README.md) |
| `server` | The Forgejo server alone, with none of `main`'s optional parts; also a version change | as `main` | [operations.md](operations.md#upgrading-forgejo) |
| `initialize` | Creates or verifies the authorized local administrator | — | [README](../README.md) |
| `transport` | Forgejo on a Unix socket, the proxy group and the loopback front | socket directory, `cookscodeinc-forgejo-http` | [transport.md](transport.md) |
| `integration_policy` | Protected `main`, `develop` and `cla-signatures` branches with required checks | Forgejo settings only | [integration_policy.md](integration_policy.md) |
| `admin_session` | A one-run administrator login with a fresh password | nothing stored | [admin_session.md](admin_session.md) |
| `client` | Installs this role's Forgejo client and CLA check for another program | the files, where the caller says | below |
| `ci_runner` | The registered runners on a CI guest | Runner services, their configurations and registrations, the clean-up timer | [ci_runner.md](ci_runner.md) |
| `ci_image` | Offline CI images built on the CI guest from pinned, verified sources | images on the guest | [ci_image.md](ci_image.md) |
| `ci_guest_identity` (`/connect`) | The CI guest's administrator SSH key | key on the controller (`~/.ssh/cookscodeinc/<guest>/`) | [ci_guest_identity.md](ci_guest_identity.md) |
| `ci_read_credentials` | Read-only credentials so CI can clone listed private repositories | restricted Forgejo accounts and Actions secrets | [ci_read_credentials.md](ci_read_credentials.md) |
| `pages`, `pages_accept`, `pages_remove` | Local static site previews | `cookscodeinc-forgejo-pages-*` | [pages.md](pages.md) |
| `flatpak_repo`, `flatpak_repo_accept`, `flatpak_repo_remove` | The signed Flatpak repository for apps built here | `cookscodeinc-forgejo-flatpak-*` | [flatpak-mirror.md](flatpak-mirror.md) |
| `file_mirror` | Pinned files in the generic package registry and their restricted read-only account | registry packages, `/etc/cookscodeinc-forgejo-mirror/password`, `/opt/cookscodeinc-forgejo-api` | [file-mirror.md](file-mirror.md) |
| `image_mirror` | Pinned container images in the container registry, copied by digest with skopeo; the file mirror's reader account | registry packages, `skopeo`, `/opt/cookscodeinc-forgejo-api` | [image-mirror.md](image-mirror.md) |
| `package_reader` | A restricted read-only package account per registry client (a guest behind a guest relay, another machine), limited to the listed owner organizations | Forgejo accounts `pkg-<name>`, `/etc/cookscodeinc-forgejo-package-readers/<name>/password`, `/opt/cookscodeinc-forgejo-api` | [package-reader.md](package-reader.md) |
| `guest_relay` | Forgejo for guarded guest networks: a relay on each bridge to the loopback front, two tagged guard rules per network | `cookscodeinc-forgejo-guest-relay-*` units, `/opt/cookscodeinc-forgejo-guest-relay`, the networks' guard tables | [guest-relay.md](guest-relay.md) |
| `backup`, `backup_accept` | A full backup of all of the above every day, and the proof that it can be restored (off by default) | `cookscodeinc-forgejo-backup`, `cookscodeinc-forgejo-backup-start-again` | [backup.md](backup.md) |
| `organizations` | Settings of existing organizations (visibility and others) | Forgejo settings only | [organizations.md](organizations.md) |
| `github_sync` (`_remove`) | Optional timed GitHub publish and contribution sync (off by default) | `cookscodeinc-forgejo-github-sync` | [github-sync.md](github-sync.md) |
| — (`files/github_repos.py`) | Owner-run: make GitHub's repositories match the Forgejo list | run by the caller | [github-sync.md](github-sync.md) |
| `github_teams` | Owner-run: the teams of a GitHub organization, their members and the repositories each sees | GitHub settings only | [github-teams.md](github-teams.md) |
| `github_pull_requests` | Owner-run: close the stale pull requests of listed authors and remove their branches | GitHub pull requests and branches only | [github-pull-requests.md](github-pull-requests.md) |
| `github_details` | Owner-run: the description, website, topics, visibility and settings of GitHub repositories | GitHub repository settings only | [github-details.md](github-details.md) |
| `github_secrets` | Owner-run: the Actions secrets of GitHub repositories, set from variables the caller holds, and their Actions variables | GitHub Actions secrets and variables only; a private fingerprint file | [github-secrets.md](github-secrets.md) |
| `github_releases` | Owner-run: the releases of Forgejo repositories, passed to GitHub with their attached files (nothing is deleted or replaced) | GitHub releases, their tags and files only; Forgejo is read with the publisher's token | [github-releases.md](github-releases.md) |

## The interface other programs use

Changing any of these three things is a breaking change and needs a changelog entry.

1. **The administrator session.** The caller opens `admin_session`, hands the run's password
   (`forgejo_admin_session_password`) to whatever needs it, and closes the session in an `always` block.
2. **The `client` entry point.** It installs `forgejo_client.py` (the local Forgejo client and the branch protection)
   and `integration_cla.py` (the CLA check) where the caller names, for programs that load them with `runpy`. One copy
   of each lives here.
3. **Branch protection.** `integration_policy` can name a `coordinator` per repository: then only that account merges.
   Without one, any writer merges once the required checks pass.

## Conventions every part follows

- **Lifecycle:** `present` installs or updates and proves the result; `absent` stops and removes services but keeps
  data and credentials; `teardown` (or a `*_remove_data` flag) also removes data. Destructive paths are guarded by
  explicit confirmation settings. Backups are the exception: no state of `backup` deletes one.
- **Prove, don't assume:** parts that serve something have an `*_accept` entry point that runs the job once and
  checks the result the way a client would (a site answers on its host name; a throwaway Flatpak installation adds
  the repository and sees every app).
- **Restricted service accounts:** each service enrolls its own read-only Forgejo account once, using the
  administrator session only to create and verify it; its password stays in a root-only file and is reused, never
  rotated by a normal run.
- **systemd hygiene:** units run as a dedicated system user or `DynamicUser`, with `ReadWritePaths` limited to the
  service's state; `daemon-reload` runs only when a unit file changed (a test forbids unconditional reloads, which
  can stall PID 1 on a desktop host).
- **Layout:** programs in `/opt/cookscodeinc-forgejo-<part>`, configuration and secrets in
  `/etc/cookscodeinc-forgejo-<part>`, state and published files in `/var/lib/cookscodeinc-forgejo-<part>`.
- **No hidden network:** loopback by default; anything wider is a setting (`*_bind`, `*_allowed_networks`).
