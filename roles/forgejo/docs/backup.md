# forgejo role: daily backup

A full backup of Forgejo every day, on this host, made by a systemd timer. Off by default: set
`forgejo_backup_state: "present"` and run the `backup` entry point.

```yaml
- hosts: forgejo_hosts
  gather_facts: false
  tasks:
    - ansible.builtin.include_role: {name: cookscodeinc.docker.forgejo, tasks_from: backup}
      vars:
        forgejo_backup_state: "present"
        forgejo_backup_dir: "/mnt/backup-disk/forgejo"
        forgejo_backup_mount_point: "/mnt/backup-disk"
    - ansible.builtin.include_role: {name: cookscodeinc.docker.forgejo, tasks_from: backup_accept}
```

## What a backup holds

Each backup is one folder, named for its time in UTC, for example `20260131T043000Z`:

| Folder or file | What it is |
| --- | --- |
| `data/` | The whole data volume: database, settings file with its keys, repositories, LFS files, packages, container images, attachments, Actions logs |
| `deployment/` | `forgejo_base_dir`: the Compose file and the database copies of earlier upgrades |
| `host/` | Settings and state of this role's own parts on the host (`/etc` and `/var/lib/cookscodeinc-forgejo-*`): service passwords, the Flatpak signing key |
| `backup.json` | When it was made, by which Forgejo image, how large it is, how long Forgejo was stopped, and where each folder came from |

Every backup is complete by itself. A file that did not change since the backup before is stored once and shown in both
folders (a hard link), so a day costs only what changed. That also means a damaged spot on the disk damages that file
in every backup: a second copy on another disk or in another place is a separate step. The backup disk needs a file
system with hard links and exact file times, such as ext4, xfs or btrfs.

A backup holds passwords and keys. The folder is root's alone (0700), and messages and logs show only paths and sizes.

## How a run works

1. It stops at once when nothing is mounted on `forgejo_backup_mount_point`, or when the copy would leave less than
   `forgejo_backup_min_free_gib` free. Nothing is written then and Forgejo is not touched.
2. It copies everything while Forgejo runs. This is the long part, and nobody notices it.
3. It stops Forgejo, copies again (only what changed in the meantime, and always the database), and starts Forgejo.
   Forgejo's own documentation says to stop it: a copy taken while it runs can be inconsistent and lose data when it is
   put back. Pushes, sign-ins and CI wait for this short time; a CI job that runs at that moment can fail.
4. SQLite checks a copy of the copied database. Only then does the folder get its name; until then it is called
   `.unfinished-...` and does not count.
5. Backups older than `forgejo_backup_keep_days` are removed. A run that failed removes nothing, and the newest backup
   always stays.

Forgejo is started again whatever happens: when a copy fails, when the run is stopped or killed (`ExecStopPost`), and
at the next boot when the host went down in between (`cookscodeinc-forgejo-backup-start-again.service`; Docker does not
do that by itself for a container that was stopped on purpose). A run that failed ends the unit as failed:
`systemctl status cookscodeinc-forgejo-backup` and `journalctl -u cookscodeinc-forgejo-backup` say why.

## The proof (`backup_accept`)

A backup nobody ever restored is a hope. This entry point makes a backup now, restores the newest one into a stand-in
folder beside the backups, compares every file by checksum, and lets the Forgejo image that runs now (asked from
Docker, not read from `forgejo_image`) open the stand-in in a container without network: that version must accept the
database, and every repository the database names must be there and pass git's own check. The stand-in is removed
again in every case. It needs as much room on the backup disk as the data itself, for that time.

At the end it fails when the last run before it had failed or was more than 36 hours ago: the new backup is good, but
the nightly ones were not being made.

## Settings

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| `forgejo_backup_state` | str | `present` installs the timer. `absent` and `teardown` remove it and the program. The backups stay in every case; delete them by hand. | `"absent"` |
| `forgejo_backup_dir` | path | Folder that holds the backups. Best on another disk than Forgejo's data. | `"/var/backups/cookscodeinc-forgejo"` |
| `forgejo_backup_mount_point` | str | Mount point of the backup disk. A run refuses while nothing is mounted there, so a missing disk never fills the system disk. Empty: no check. | `""` |
| `forgejo_backup_time` | str | Time of day of the run, `HH:MM`, in the host's time zone. | `"04:30"` |
| `forgejo_backup_keep_days` | int | Days a backup is kept. | `14` |
| `forgejo_backup_min_free_gib` | int | GiB that must stay free on the backup disk after a run. | `20` |

## How to restore

You need one root shell on the host, open from the first step to the last. Forgejo is down from step 3 to step 6.
Nothing is deleted: what is there now is kept beside the restored data until you remove it.

1. **Choose a backup.** `ls /var/backups/cookscodeinc-forgejo` lists them (your `forgejo_backup_dir`), newest last.
   `cat <folder>/backup.json` shows the Forgejo image that made it, under `image`.
2. **On a new machine only:** set `forgejo_image` to that image and run this role once, so that the empty volume and
   the deployment folder exist. Copy the backup folder to the machine with `rsync -aHAX --numeric-ids`.
   Forgejo opens a backup of its own version or an older one; an older Forgejo refuses a newer database.
3. **Stop the daily backup and Forgejo**, set the present data aside, and copy the backup in its place. Put your
   backup's folder in the first line:

   ```bash
   BACKUP=/var/backups/cookscodeinc-forgejo/20260131T043000Z
   PROJECT=/opt/forgejo
   DATA=$(docker volume inspect --format '{{.Mountpoint}}' cookscodeinc-forgejo_data)
   systemctl stop cookscodeinc-forgejo-backup.timer
   cd "$PROJECT" &&
     docker compose stop --timeout=120 web &&
     mv "$DATA" "$DATA.before-restore" &&
     rsync -aHAX --numeric-ids "$BACKUP/data/" "$DATA/"
   ```

   The `mv` is on one disk and takes no time or room; the copy needs as much room as the data.
4. **If the settings of the role's parts are gone too** (a new machine: service passwords, the Flatpak signing key),
   put them back:

   ```bash
   for place in etc var/lib; do
     if [ -d "$BACKUP/host/$place" ]; then rsync -aHAX --numeric-ids "$BACKUP/host/$place"/cookscodeinc-forgejo-* "/$place/"; fi
   done
   ```

   A site that keeps such a folder under another name finds it in `backup.json` under `host`.

5. **The Compose file** normally needs nothing: the role writes it. `deployment/` is there to look things up.
6. **Start Forgejo** and see it answer (the answer names `"status": "pass"`):

   ```bash
   docker compose start web
   curl --fail --retry 30 --retry-all-errors --retry-delay 2 http://127.0.0.1:3300/api/healthz
   ```

7. **Look at it in the browser**: sign in, open a repository, an old pull request and a release file.
8. **Start the daily backup again** with `systemctl start cookscodeinc-forgejo-backup.timer`, and run your play for the
   role's parts once more on a new machine: it installs their programs and services again.
9. **When you are sure**, remove what was set aside: `rm -r "$DATA.before-restore"`. To go back instead, stop Forgejo,
   move the two folders back the same way, and start it.
