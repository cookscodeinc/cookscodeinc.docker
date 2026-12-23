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
| `host/` | Settings and state of this role's other parts on the host (`/etc` and `/var/lib/cookscodeinc-forgejo-*`): service passwords, the Flatpak signing key |
| `backup.json` | When it was made, by which Forgejo image, how large it is, how long Forgejo was stopped, and where each folder came from |

Every backup is complete by itself; a file that did not change is stored once and shown in every backup (a hard link).
A damaged spot on the disk therefore damages that file in every backup: a second copy on another disk or in another
place is a separate step. A backup holds passwords and keys: the folder is root's alone (0700), and messages and logs
show only paths and sizes. The backup disk needs hard links and exact file times (ext4, xfs, btrfs).

**Not in a backup:** what lies behind a linked folder inside the volume (the link is kept, not its content), storage
outside the volume (another disk, S3), and the settings of the backup itself, which the role writes again. A link that
leads out of everything listed above is never passed over in silence: the nightly run
itself does not fail for it, but it prints a line for each, and `backup_accept` fails until the target is backed up too
or the link is listed in `forgejo_backup_accepted_links`.

## How a run works

The shared helper `cookscodeinc.utils.container_app_backup` makes the backup; its README has every step. In short: it copies everything while Forgejo runs, stops Forgejo, copies
what changed since then and the database, starts Forgejo, and lets SQLite check the copied database. Only then does the
folder get its name. Forgejo's own documentation says to stop it: a copy taken while it runs can be inconsistent and
lose data when it is put back.

- **What you notice:** pushes, sign-ins and CI wait for the short stop. A CI job, or a timer of this role's other
  parts, that needs Forgejo at that moment can fail once.
- **Forgejo is started again whatever happens:** when a copy fails or takes longer than
  `forgejo_backup_longest_stop_minutes`, when the run is killed, at the next boot when the host went down in between,
  and every minute until it works when Docker itself is down (`cookscodeinc-forgejo-backup-start-again.service`).
- **It refuses to start**, and does not touch Forgejo, when nothing is mounted on `forgejo_backup_mount_point`, when the
  copy would leave less than `forgejo_backup_min_free_gib` free, or when a link is on the way to the database.
- **It never upgrades or replaces Forgejo:** it only stops and starts the container that exists.

## How to see that it worked

```console
$ systemctl list-timers cookscodeinc-forgejo-backup.timer     # the next and the last run, by the host's clock
$ sudo python3 -I /opt/cookscodeinc-forgejo-backup/backup.py status /etc/cookscodeinc-forgejo-backup/config.json
$ sudo ls /var/backups/cookscodeinc-forgejo                   # one folder per backup, newest last
$ journalctl -u cookscodeinc-forgejo-backup                   # why a run failed
```

`status` gives the last run (`"ok": true`), how many hours ago it was, and the finished backups. The newest folder's
`backup.json` says how large it is and how long Forgejo was stopped. Each run of the `backup` entry point also says when
the next backup runs.

## The proof (`backup_accept`)

A backup nobody ever restored is a hope. This entry point makes a backup now, restores it into a stand-in folder beside
the backups and compares every file by checksum. Then the Forgejo image that runs now (asked from Docker, not read from
`forgejo_image`) opens the stand-in in a container without network:

- that version accepts the settings file and the database;
- every repository the database names is there, and git accepts it and its wiki;
- every attachment, LFS file and package file (container images included) the database names is there, with its size.

The stand-in is removed in every case. It needs as much room on the backup disk as the data itself, for that time. At
the end it fails when the last run before it had failed or was more than 36 hours ago: the new backup is good, but the
nightly ones were not being made.

**What it does not prove:** that a missing wiki is noticed (the database does not name wikis), avatars and Actions logs
(compared with the backup, but not with the database), and that Forgejo serves the restored data in a browser. Restore
one on another machine once, by the steps below, to see that too.

## Settings

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| `forgejo_backup_state` | str | `present` installs the timer. `absent` and `teardown` remove it and the program. The backups stay in every case; delete them by hand. | `"absent"` |
| `forgejo_backup_dir` | path | Folder that holds the backups. A folder of its own: the role closes it to every account but root, so it refuses one that holds other things. Best on another disk than Forgejo's data. | `"/var/backups/cookscodeinc-forgejo"` |
| `forgejo_backup_mount_point` | str | Mount point of the backup disk. A run refuses while nothing is mounted there, so a missing disk never fills the system disk. Empty: no check. | `""` |
| `forgejo_backup_time` | str | Time of day of the run, `HH:MM`, by the host's own clock and time zone (`timedatectl` shows it). | `"04:30"` |
| `forgejo_backup_keep_days` | int | Days a backup is kept. The three newest always stay. | `14` |
| `forgejo_backup_min_free_gib` | int | GiB that must stay free on the backup disk after a run. | `20` |
| `forgejo_backup_longest_stop_minutes` | int | Longest time a backup may keep Forgejo stopped. After it the copy is ended, Forgejo is started and the run fails. | `30` |
| `forgejo_backup_accepted_links` | list | Links in the data that lead to a place outside the backup and that you accept as a gap (paths on the host or patterns). Any other makes the proof fail. | `[]` |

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
   systemctl stop cookscodeinc-forgejo-backup.timer cookscodeinc-forgejo-backup.service
   cd "$PROJECT" &&
     docker compose stop --timeout=120 web &&
     mv "$DATA" "$DATA.before-restore" &&
     rsync -aHAX --numeric-ids "$BACKUP/data/" "$DATA/"
   ```

   Stopping the service matters too: a backup that runs at that moment would start Forgejo in the middle of this.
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
