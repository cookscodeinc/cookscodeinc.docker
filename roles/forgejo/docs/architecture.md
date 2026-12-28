# forgejo role: architecture

The `forgejo` role is a complete, private, GitHub-like forge that runs on one host: the Forgejo server, its CI/CD,
static site previews, a Flatpak repository for the apps it builds, and the bridges to GitHub. Every part is an
entry point of this one role, and none of it needs the AI collection.

This page is the map. Each part has its own guide (linked below); [operations.md](operations.md) covers running and
recovering it, and [packages.md](packages.md) covers distributing software and adding new package types.

## The rule: the Forgejo package and the AI hooks

The work is split between two collections, and the line between them is a design rule:

| Collection | Holds | Depends on the other? |
| --- | --- | --- |
| `cookscodeinc.docker` (this role) | The whole Forgejo package: the server and everything that makes it like GitHub, including all of CI/CD, Pages, package distribution and the GitHub bridges. | No. A Forgejo installed with this role alone is complete. |
| `cookscodeinc.ai` | Only the hooks that let AI agents use and manage that Forgejo: the agent's account, token, tools and API socket (`forgejo_agent_access`), its read-only CI logs (`forgejo_ci_logs`) and the optional strict merge (`forgejo_strict_merge`, off by default). | Uses this role's published interface (below), never its internals. |

When a new feature is planned, decide its side first: if a plain GitHub-like Forgejo with no agents would want it,
it belongs here; if it only exists so an agent can work, it belongs in `cookscodeinc.ai`.

## What runs where

![Where each part runs](images/where-each-part-runs.svg)

The diagram shows the reference installation; every address and port is a setting.

Every service binds to loopback unless a setting opens it, every account the services use is a restricted
read-only Forgejo account made for that service, and the only process that talks to GitHub is the GitHub sync,
with credentials from Ansible Vault. CI jobs never reach the internet except through the package proxy's allowlist.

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
| `ci_package_proxy` (`_remove`) | The allowlisted package proxy for CI jobs | `cookscodeinc-forgejo-ci-package-proxy` | [ci-package-proxy.md](ci-package-proxy.md) |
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

## The interface cookscodeinc.ai uses

`cookscodeinc.ai` reaches this role only through these three things. Changing any of them is a breaking change
for that collection and needs a changelog entry and a matching change there.

1. **The administrator session.** The caller (for example ansible-config) opens `admin_session`, passes the run's
   password to the agent hook as `forgejo_agent_access_admin_password`, and closes the session in an `always`
   block. The hooks never open a session themselves, so `cookscodeinc.ai` has no dependency on this collection.
2. **The `client` entry point.** It installs `agent_access.py` (the local Forgejo client and the branch-protection
   policy) and `integration_cla.py` (the CLA check) where the caller names, for programs that load them with
   `runpy`, such as the strict merge. One copy of each lives here.
3. **Branch protection.** `integration_policy` names a `coordinator` per repository when the strict merge is on;
   otherwise any writer merges once the required checks pass.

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
  once stalled PID 1 on a desktop host).
- **Layout:** programs in `/opt/cookscodeinc-forgejo-<part>`, configuration and secrets in
  `/etc/cookscodeinc-forgejo-<part>`, state and published files in `/var/lib/cookscodeinc-forgejo-<part>`.
- **No hidden network:** loopback by default; anything wider is a setting (`*_bind`, `*_allowed_networks`).
