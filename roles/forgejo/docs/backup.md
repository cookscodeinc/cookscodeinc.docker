# forgejo role: daily backup

A full backup of Forgejo every day, on this host, made by a systemd timer. Off by default: set
`forgejo_backup_state: "present"` and run the `backup` entry point.

Something is wrong right now? [How to restore](#how-to-restore), or
[After an upgrade that went wrong](#after-an-upgrade-that-went-wrong).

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

`backup` is cheap and safe to repeat: it keeps the timer installed. `backup_accept` makes a backup now and proves it, so
it stops Forgejo once and takes as long as copying everything: run it when you want that, not in every run.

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

**Not in a backup:** what lies behind a link (the link is kept, not its content), storage outside the volume (another
disk, S3), and the settings of the backup itself, which the role writes again. A link that leads out of everything
listed above is never passed over in silence, also when one of the role's own folders under `/etc` or `/var/lib` is such
a link. The nightly run does not fail for it, but it prints a line for each, and `backup_accept` fails until it is
settled: put the real folder back in the link's place (or mount it there: a mounted folder is copied), or list the link
in `forgejo_backup_accepted_links`.

## How a run works

The shared helper `cookscodeinc.utils.container_app_backup` makes the backup; its README has every step. In short: it
copies everything while Forgejo runs, stops Forgejo, copies what changed since then and the whole database, starts
Forgejo, and lets SQLite check the copied database. Only then does the folder get its name. Forgejo's own documentation
says to stop it: a copy taken while it runs can be inconsistent and lose data when it is put back.

- **What you notice:** pushes, sign-ins and CI wait while Forgejo is stopped. A CI job, or a timer of this role's other
  parts, that needs Forgejo at that moment can fail once.
- **How long that is** depends on the number of files, the size of the database and the disks: the copy in the stop looks
  at every file once more and copies the database whole. Think of tens of seconds up to minutes. Every backup writes its
  own number down: `sudo grep stopped_seconds /var/backups/cookscodeinc-forgejo/*/backup.json`.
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

`status` begins with how old the newest finished backup is in hours (`newest_backup_hours_old`: more than about 25 means
that a night is missing) and whether the last run failed (`last_run_failed`). `null` in the first means that no finished
backup is in the folder: none was made yet, or the backup disk is not mounted. `last_run_failed` can still be `false`
then, because it is about the last run and not about the disk. **Nobody is told by itself when the backups stop being
made:** look here from time to time, or run `backup_accept`, which fails then. Each run of the `backup` entry point also
says when the next backup runs.

## The proof (`backup_accept`)

A backup nobody ever restored is a hope. This entry point makes a backup now, restores it into a stand-in folder beside
the backups and compares every file by checksum. Then the Forgejo image that runs now (asked from Docker, not read from
`forgejo_image`) opens the stand-in in a container without network:

- that version accepts the settings file and the database;
- every repository the database names is there, and git accepts it and its wiki;
- every attachment, LFS file and package file (container images included) the database names is there, with its size.
  When one is missing, the message says whether Forgejo's live data lacks it too. Then the backup is right, and Forgejo
  had lost that file before.

The stand-in is removed in every case. It needs as much room on the backup disk as the data itself, for that time. At
the end it fails when the last run before it had failed or was more than 36 hours ago: the new backup is good, but the
nightly ones were not being made. Run it once more when you know why: the second one passes.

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
| `forgejo_backup_accepted_links` | list | Links that lead to a place outside the backup and that you accept as a gap: full paths on the host, exactly as a run prints them, no patterns. Any other makes the proof fail. | `[]` |

## How to restore

This brings back everything as it was at the time of one backup, and with it the Forgejo version that made the backup.
For an upgrade that went wrong read [the section below](#after-an-upgrade-that-went-wrong) first: there may be a way that
loses less. For one lost repository see [One repository only](#one-repository-only).

You need one root shell on the host. Forgejo is down from step 4 to step 7. Nothing is deleted: what is there now is kept
beside the restored data until you remove it in the last step.

1. **On a new machine only:** set `forgejo_image` to the image named in the backup's `backup.json` and run this role once,
   so that the empty volume and the deployment folder exist. Copy the backup folder to the machine with
   `rsync -aHAX --numeric-ids`.
2. **Choose a backup.** `ls /var/backups/cookscodeinc-forgejo` lists them (your `forgejo_backup_dir`), newest last. Put its
   folder in the first line. All later steps need these lines: type them again whenever you have to open a new shell.

   ```bash
   BACKUP=/var/backups/cookscodeinc-forgejo/20260131T043000Z
   PROJECT=/opt/forgejo
   DATA=$(docker volume inspect --format '{{.Mountpoint}}' cookscodeinc-forgejo_data)
   cd "$PROJECT"
   grep '"image"' "$BACKUP/backup.json"
   ```

   The last line shows the Forgejo image that made the backup. That version will run after the restore.
3. **Look for room.** The disk that holds Docker's volumes needs room for the whole copy beside the present data:

   ```bash
   du -sh "$BACKUP/data"
   df -h "$DATA"
   ```

   When it is too small for both, make room first, or see [Not enough room for both](#not-enough-room-for-both).
4. **Stop the daily backup and Forgejo, and set the present data and Compose file aside:**

   ```bash
   systemctl stop cookscodeinc-forgejo-backup.timer cookscodeinc-forgejo-backup.service
   docker compose stop --timeout=120 web &&
     mv --no-target-directory "$DATA" "$DATA.before-restore" &&
     mv --no-target-directory compose.yml compose.yml.before-restore
   ```

   Stopping the backup's service matters too: a backup that runs at that moment would start Forgejo in the middle of this.
   The `mv` lines take no time and no room.
5. **Copy the backup in their place.** This takes as long as the data is large:

   ```bash
   [ -d "$DATA.before-restore" ] &&
     cp --archive "$BACKUP/deployment/compose.yml" compose.yml &&
     rsync -aHAX --numeric-ids --delete "$BACKUP/data/" "$DATA/"
   ```

   When it stops half-way (a lost connection, a full disk), run these lines again; they go on where they were. Do not
   repeat step 4: what is in `$DATA.before-restore` is your only copy of the data from before.
6. **Only when the settings of the role's parts are gone too** (a new machine: service passwords, the Flatpak signing
   key), put them back:

   ```bash
   for place in etc var/lib; do
     if [ -d "$BACKUP/host/$place" ]; then rsync -aHAX --numeric-ids "$BACKUP/host/$place"/cookscodeinc-forgejo-* "/$place/"; fi
   done
   ```

   A site that keeps such a folder under another name finds it in `backup.json` under `host`.
7. **Start Forgejo** and see it answer (the answer names `"status": "pass"`):

   ```bash
   docker compose up --detach web
   curl --fail --retry 30 --retry-all-errors --retry-delay 2 http://127.0.0.1:3300/api/healthz
   ```

   It is `up`, not `start`: after an upgrade the container that exists is the newer version, and starting that one would
   upgrade the restored database again. `up` makes the container again from the Compose file you just put back; with the
   same version it only starts it. The old image is fetched when it is no longer on this machine.
8. **Look at it in the browser**: sign in, open a repository, an old pull request and a release file.
9. **Set `forgejo_image` to the version that runs now**, the one from step 2, when your settings name another one:
   otherwise the next run of the `server` entry point upgrades Forgejo again. Then start the daily backup:

   ```bash
   systemctl start cookscodeinc-forgejo-backup.timer
   ```

   When its time of day has passed since the last run, it makes a backup at once, and Forgejo stops once more for that.
10. **When you are sure**, remove what was set aside:

    ```bash
    rm --recursive "$DATA.before-restore" compose.yml.before-restore
    ```

**What is gone after a restore:** everything made since that backup, and that includes what other programs still
remember. An access token, an account or a CI runner that was added later is unknown to the restored Forgejo. Run your
plays for the role's other parts once more, with their `*_accept` entry points: they show which one no longer fits, and
its own page says how to make it new. Tokens that people or other tools hold are made again by hand.

### Going back

To what was there before the restore, in the same shell (or after the lines of step 2):

```bash
docker compose stop --timeout=120 web &&
  mv --no-target-directory "$DATA" "$DATA.restored" &&
  mv --no-target-directory "$DATA.before-restore" "$DATA" &&
  mv --no-target-directory compose.yml.before-restore compose.yml &&
  docker compose up --detach web
```

Then start the timer (step 9), and remove `$DATA.restored` when you no longer need it.

### Not enough room for both

The present data then goes to another disk, and a link to it stays in its place. Use these lines in step 4 instead of
the first `mv` line, before the Compose file is set aside:

```bash
ASIDE=/other-disk/forgejo-before-restore
rsync -aHAX --numeric-ids "$DATA/" "$ASIDE/" &&
  rm --recursive "$DATA" &&
  ln --symbolic "$ASIDE" "$DATA.before-restore"
```

Going back from there: copy it back with `rsync -aHAX --numeric-ids --delete "$ASIDE/" "$DATA/"` in place of the two
`mv` lines with `$DATA`.

## After an upgrade that went wrong

This is for a new version that runs, but badly, or that damaged something. When the upgrade itself failed, the role has
already started the old version again, and there is nothing to do here.

Forgejo changes its database for a newer version, and an older version then refuses it. So the old version needs an old
database, and there are two of them. Choose one way:

| | The role's own way back | A backup |
| --- | --- | --- |
| **Use it when** | repositories, packages and files are all there, and only the new version or its database is the trouble | files are missing or damaged too, or the role's own way did not work |
| **What comes back** | the database, as it was at the moment of the upgrade; all files stay as they are now | everything, as it was at the time of the backup |
| **What is lost** | what was recorded since the upgrade: issues, pull requests, comments, accounts, CI runs | everything since that backup, also what was pushed and written before the upgrade on that day |
| **How** | set `forgejo_image` to the old version and `forgejo_restore_database: true`, run the `server` entry point, then set it to `false` again ([Upgrading Forgejo](operations.md#upgrading-forgejo)) | [How to restore](#how-to-restore), all steps, with the newest backup that the **old** version made |

This shows which version made each backup:

```bash
grep --with-filename '"image"' /var/backups/cookscodeinc-forgejo/*/backup.json
```

**Never use the role's own way after a backup was restored.** It would lay the database from the moment of the upgrade
over the files of the night before: two times mixed, with files the database does not know and the other way round. The
other order is safe, because a backup replaces everything.

The nights after the upgrade are backups of the new version. Decide before `forgejo_backup_keep_days` is over: then the
last backup of the old version is removed.

## One repository only

A repository in a backup is a plain git repository, so one can be taken out without restoring anything. Names are in
lower case. It holds the code and its history; issues, pull requests and LFS files are not in it.

```bash
BACKUP=/var/backups/cookscodeinc-forgejo/20260131T043000Z
cp --archive "$BACKUP/data/git/repositories/OWNER/NAME.git" /root/NAME.git
chown --recursive root:root /root/NAME.git
git clone /root/NAME.git /root/NAME
```

Then push what you need back to Forgejo, and remove both folders.
