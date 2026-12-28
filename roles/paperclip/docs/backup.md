<!-- SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook -->
<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Paperclip's daily backup

```yaml
- name: Back up Paperclip every day, and prove it now
  ansible.builtin.include_role:
    name: cookscodeinc.docker.paperclip
    tasks_from: "{{ item }}"
  loop: [backup, backup_accept]
  vars:
    paperclip_backup_state: "present"
```

Every night at `paperclip_backup_time` the shared helper `cookscodeinc.utils.container_app_backup` copies Paperclip's
data folder while it runs, pauses the `paperclip` service, copies what changed and the whole database folder, and lets
it go on. **Paperclip does not answer for that time; an agent run that is going on waits, and a request with a time
limit can fail.** The container is not stopped, so containers that use its network (a model gateway's sidecar with
`network_mode: container:`) stay joined to it; the run checks that afterwards and fails when one is not. Room check,
keeping (`paperclip_backup_keep_days`, the three newest always), and the timer are the helper's. `paperclip_state`
`absent` and `teardown` remove the timer, never a backup.

The database is PostgreSQL's data folder, copied with every process frozen; PostgreSQL recovers it as after a power
cut. It opens only with the same PostgreSQL major version, so restore it with the image that made it. `backup_accept`
compares files and looks for the data folder; it does not start Paperclip with it. `restore` does.

## What is not in the backup

| Not in it | Setting that brings it back |
| :--- | :--- |
| `.env`: the sign-in and the tool signing secret | `paperclip_auth_secret`, `paperclip_tool_signing_secret` |
| `data/instances/default/secrets/master.key`: stored secrets are encrypted with it | `paperclip_secrets_master_key` |
| `data/instances/default/.env`, when somebody made one | none: keep it yourself |
| `data/instances/default/db/postmaster.pid` | nothing to keep |

Keep the three values in a vault. **Without them a restore does not work**, so the backup is not switched on without
them. For an installation that runs already, read them once on its host (`sudo cat /opt/paperclip/.env` and
`sudo cat /opt/paperclip/data/instances/default/secrets/master.key`) and put them in the vault; not into a chat, a
ticket or a log. The role stops when a value is not the one in use, and every night's run compares them again (by
digest) before it copies anything.

## How to restore

**By the role** (`tasks_from: restore`), with the same settings as always:

```yaml
- name: Put a backup of Paperclip back
  ansible.builtin.include_role:
    name: cookscodeinc.docker.paperclip
    tasks_from: restore
  vars:
    paperclip_restore_backup: "20260131T051000Z"
```

It stops Paperclip, sets the present data aside in `data.before-restore-<date>`, copies the backup, starts Paperclip and
checks that it answers and that the owner's account signs in. A second run with the same backup changes nothing.

**By hand,** when Ansible cannot run: you need one root shell on the host. What is there now is set aside, not deleted. All later lines need the first two.

1. **Choose a backup.** On a new machine, first copy its folder there with `rsync -aHAX --numeric-ids`.

   ```bash
   BACKUP=/var/backups/cookscodeinc-paperclip/20260131T051000Z
   PROJECT=/opt/paperclip
   grep '"image"' "$BACKUP/backup.json"
   ```

   The last line shows the Paperclip image that made the backup: it must run after the restore
   (`paperclip_image` in your settings). The disk of `$PROJECT` needs room for the data beside the present one.

2. **Only where Paperclip is installed already:** stop the daily backup and Paperclip, and set the data aside.

   ```bash
   systemctl stop cookscodeinc-paperclip-backup.timer cookscodeinc-paperclip-backup.service
   cd "$PROJECT" &&
     docker compose stop --timeout=120 paperclip &&
     cd / &&
     mv --no-target-directory "$PROJECT/data" "$PROJECT/data.before-restore"
   ```

3. **Copy the data back** (also on a new machine). The lines do nothing while `$PROJECT/data` is there, so a step 2
   that failed costs nothing. After a copy that stopped half-way, run them again.

   ```bash
   [ ! -e "$PROJECT/data" ] &&
     install -d -m 0750 "$PROJECT" &&
     rsync -aHAX --numeric-ids --delete "$BACKUP/data/" "$PROJECT/data.restoring/" &&
     mv --no-target-directory "$PROJECT/data.restoring" "$PROJECT/data"
   ```

4. **Run your play for this role** with the three keys and the image from step 1. It writes `.env` (on a new machine)
   and the master key, and starts Paperclip. Then sign in, open a company and a task, and use a stored secret once.
5. **Start the daily backup again:** `systemctl start cookscodeinc-paperclip-backup.timer`. On a new machine run
   `tasks_from: backup` instead.
6. **When you are sure**, remove what was set aside: `rm --recursive /opt/paperclip/data.before-restore`.

To go back before step 6: stop Paperclip, move `data` away, move `data.before-restore` back to `data`, run the play.
What was made after the backup is gone after a restore.
