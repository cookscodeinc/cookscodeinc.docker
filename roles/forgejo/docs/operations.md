# forgejo role: operations

How to run, check and recover the Forgejo package. The map of the parts is in [architecture.md](architecture.md).

## Running the parts

A site playbook includes each entry point on the host it belongs to, usually behind its own tag so one part can be
run alone. A typical order on a fresh host:

1. `main` (server), then `initialize` (the authorized administrator), then `transport` if Forgejo is served from a
   Unix socket.
2. `integration_policy` for the repositories that need protected branches.
3. CI: `ci_guest_identity`, `ci_runner` (host part on the runner host, guest part on the CI guest), `ci_image`,
   `ci_package_proxy`, `ci_read_credentials`.
4. Publishers, each between `admin_session` (open) and `admin_session` with `forgejo_admin_session_state: absent`
   (close, in an `always` block): `pages` then `pages_accept`; `flatpak_repo` then `flatpak_repo_accept`.
5. Optional: `github_sync`; `backup` then `backup_accept` (no administrator session needed).

Every entry point is safe to repeat: a second run with the same settings reports no changes. Run with `--check`
first where the entry point supports it, and limit runs to the host you mean (`--limit`).

```yaml
# Example: the Flatpak mirror with its administrator session (adapt names and hosts)
- hosts: forgejo_hosts
  tasks:
    - block:
        - ansible.builtin.include_role: {name: cookscodeinc.docker.forgejo, tasks_from: admin_session}
        - ansible.builtin.include_role: {name: cookscodeinc.docker.forgejo, tasks_from: flatpak_repo}
          vars:
            forgejo_admin_username: "{{ forgejo_admin_session_user }}"
            forgejo_admin_password: "{{ forgejo_admin_session_password }}"
        - ansible.builtin.include_role: {name: cookscodeinc.docker.forgejo, tasks_from: flatpak_repo_accept}
      always:
        - ansible.builtin.include_role: {name: cookscodeinc.docker.forgejo, tasks_from: admin_session}
          vars: {forgejo_admin_session_state: absent}
```

## Services and logs

| Part | Units | Logs |
| --- | --- | --- |
| Server | Compose project `cookscodeinc-forgejo` (service `web`) | `docker compose -p cookscodeinc-forgejo logs web` |
| Transport | `cookscodeinc-forgejo-http` | `journalctl -u cookscodeinc-forgejo-http` |
| Pages | `cookscodeinc-forgejo-pages-publish.{service,timer}`, `cookscodeinc-forgejo-pages-serve` | `journalctl -u cookscodeinc-forgejo-pages-publish` |
| Flatpak mirror | `cookscodeinc-forgejo-flatpak-publish.{service,timer}`, `cookscodeinc-forgejo-flatpak-serve` | `journalctl -u cookscodeinc-forgejo-flatpak-publish` |
| CI package proxy | `cookscodeinc-forgejo-ci-package-proxy` | `journalctl -u cookscodeinc-forgejo-ci-package-proxy` |
| Daily backup | `cookscodeinc-forgejo-backup.{service,timer}`, `cookscodeinc-forgejo-backup-start-again` | `journalctl -u cookscodeinc-forgejo-backup`; [backup.md](backup.md) |
| GitHub sync | `cookscodeinc-forgejo-github-sync.{service,timer}` | `journalctl -u cookscodeinc-forgejo-github-sync`; [github-sync.md](github-sync.md) |
| CI runner | see [ci_runner.md](ci_runner.md) | on the runner host and the CI guest |

A publisher's timer can be run now with `systemctl start <unit>.service`; its `*_accept` entry point does the same
and proves the result.

## Rules that keep the host healthy

- **systemd reload only on change.** Every part runs `daemon-reload` only when one of its unit files changed. An
  unconditional reload once stalled PID 1 long enough for logind to stop and end the desktop session; a test in
  this collection forbids it.
- **Accounts are enrolled once.** A publisher's restricted account and password are created on the first run and
  reused; normal runs never rotate them. Removing a publisher keeps them unless its remove-data setting is set.
- **Keys never move.** Signing keys are made on the host. Replacing one means removing that publisher with its data
  and installing it again; clients then add the repository again.
- **Teardown needs intent.** `teardown` of the server requires `forgejo_teardown_confirm: true`; data removal of a
  publisher requires its `*_remove_data` setting.

## Recovering

| Symptom | Check |
| --- | --- |
| A release did not reach the Flatpak mirror | The release is not a draft or pre-release and has each bundle and its `.sha256`; the app is listed; the publish log names the refused file. See [flatpak-mirror.md](flatpak-mirror.md). |
| A site stopped updating | A renamed repository still listed under its old name stops the publisher at that site; update `forgejo_pages_sites`. See [pages.md](pages.md). |
| CI jobs cannot download packages | The registry host is not on the proxy's allowlist. See [ci-package-proxy.md](ci-package-proxy.md). |
| A run fails at the administrator session | The session account exists but is not an administrator (never promoted on purpose); see [admin_session.md](admin_session.md). |
| Forgejo is down and `/var/lib/cookscodeinc-forgejo-backup/stopped` exists | A backup stopped it and could not start it. `cookscodeinc-forgejo-backup-start-again` tries every minute and succeeds once Docker works; `journalctl -u cookscodeinc-forgejo-backup-start-again` says what is wrong. |
| Data is lost or damaged | [How to restore](backup.md#how-to-restore) a daily backup. |
| After a host reboot | Units are enabled and start on their own; the CI guest's recovery is the site's VM runbook. |

## Upgrading Forgejo

1. Read Forgejo's release notes for every version in between, and make a full backup of the data volume: that is
   Forgejo's own advice, and the copy below holds the database only. `backup_accept` makes one and proves it. Run it
   right before the upgrade: what was done since the last backup is lost when that backup is the way back.
2. Set `forgejo_image` to the exact version and tag, for example
   `forgejo_image: "codeberg.org/forgejo/forgejo:17.0.4-rootless"`. Forgejo can go straight to the newest version.
3. Run the `server` entry point (the server only), or `main` when it also keeps your optional parts, then each
   publisher's `*_accept` to prove clients still work.

On a version change the role fetches the new image while Forgejo still runs, stops Forgejo, keeps the database in
`<forgejo_base_dir>/database-copies/<old version>.db` (root only, checked by SQLite, one per version), lets the new
version migrate a second copy in a container without network (`forgejo_upgrade_rehearsal`), then starts the new version
on the live database and requires it to be the one that answers. When the copy or that rehearsal fails, the old version
is started again and nothing else changes. Pushes, sign-ins and CI wait while Forgejo is stopped; a running CI job may fail and need another run.

**Going back.** Forgejo changes its database for a newer version, and an older version then refuses it. To go back, set
`forgejo_image` to the old version and `forgejo_restore_database: true`, and run it again: it keeps the newer database too,
then puts the old copy back. Everything recorded since the upgrade (pull requests, comments, CI runs, accounts) is
lost; the Git repositories themselves are not touched. Set it to `false` again afterwards. When files are damaged too, or
this does not work, a daily backup brings everything back:
[After an upgrade that went wrong](backup.md#after-an-upgrade-that-went-wrong) says which way is for which case.

The role's default stays on Forgejo's long-term version. Starting a finished CI run again through the API
(`cookscodeinc.ai.forgejo_agent_access`, `ci-rerun`) needs 17.0 or newer.
