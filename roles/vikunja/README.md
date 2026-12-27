# vikunja

Deploy [Vikunja](https://vikunja.io), the self-hosted task and project board app, through the collection's
shared container engine. Docker Engine, Compose v2, `community.docker`, and `cookscodeinc.utils` are required.

Cook's Code, Inc. uses it for the company project boards that replace the work tracker spreadsheets: the owner works in
the browser (list, table, Kanban and Gantt views) and tools work through its API with their own tokens. Design:
"Project Boards: Design (Draft)" in the company Drive.

The default address is `http://127.0.0.1:3456/`, local to the host like Forgejo. Nothing is published beyond the
bind address. Data is SQLite plus uploaded files, both inside `vikunja_base_dir`; the role can back that directory up
every day ([Daily backup](#daily-backup-entry-points-backup-and-backup_accept)).

## Opened by a name, behind a proxy

```yaml
vikunja_public_url: "https://vikunja.example.com/"
vikunja_other_urls: ["http://127.0.0.1:3456/"] # as long as the old address is wanted
vikunja_transport_state: "present"
```

**The way in.** A proxy in a container cannot reach Vikunja on the host's loopback address. `vikunja_transport_state:
present` keeps a socket for it, `/run/cookscodeinc-vikunja/http.sock`: systemd listens there and passes connections on to
Vikunja's own port. Only root and the group `cookscodeinc-vikunja-proxy` may open it. In the `nginx` role of this
collection that is a socket route (`upstream_socket`, `upstream_socket_group`) with `websocket: true`. Vikunja's port, its
container and every other way to it stay as they are. `transport` is also an entry point of its own.

Run this role before the proxy's. `absent` leaves the empty directory until the next boot: a proxy's container has it
mounted, and finds the socket there again when it comes back.

**The sign-in.** Vikunja sends a person back to the address they opened. Forgejo accepts only return addresses it knows, so
list every other address in `vikunja_other_urls`. When the list changes, the role makes the application in Forgejo anew,
and each person confirms the sign-in once more.

**Two addresses at once.** Vikunja's page talks to one address, `vikunja_public_url`. A browser that used the other address
before keeps using that one alone. A browser that opens the other address for the first time talks to the public address
from there: it has to reach it and trust its certificate, and it is asked to sign in again about every ten minutes. So give
people the name, and keep the other address for programs and for old links.

After each start the role asks Vikunja which address it has and fails when it is not the wanted one.

## Accounts: sign in with Forgejo

Nobody signs up in the browser; registration stays off. With `vikunja_forgejo_login_enabled: true` the login page
gets a **Log in with Forgejo** button, and a person's Vikunja account is made from their Forgejo account the first
time they use it. Setup needs no manual step:

1. The caller opens a Forgejo administrator session (`cookscodeinc.docker.forgejo`, `tasks_from: admin_session`)
   and passes `vikunja_forgejo_admin_username` and `vikunja_forgejo_admin_password`. This role never opens one.
2. The role keeps one OAuth2 application in Forgejo, owned by that administrator and named
   `vikunja_forgejo_oauth_app_name`, with a return address `<address>auth/openid/forgejo` for every address the boards
   are opened by (`vikunja_public_url` and `vikunja_other_urls`). Forgejo shows a
   client secret only when an application is created, so when the host's record (`forgejo-client.json`, root, 0600)
   is missing or no longer matches, the application is deleted and created again.
3. The provider goes into Vikunja's own `config.yml` (owner uid 1000, 0400), mounted read-only at
   `/etc/vikunja/config.yml`; everything else stays in the Compose environment.
4. Every run then checks `/api/v1/info`: Vikunja lists a provider only after it has read Forgejo's OpenID
   configuration, so a passing run proves the address, the network and the issuer.

Two addresses of Forgejo are involved. `vikunja_forgejo_url` is where this role calls its API. `vikunja_forgejo_issuer` is
the address Forgejo gives itself (its `ROOT_URL` without the trailing slash); Vikunja reads the sign-in settings there and
requires an exact match. Empty, it is `vikunja_forgejo_url` without the slash. A Forgejo whose own address is the host's
loopback address (the default, `http://127.0.0.1:3300`) needs `vikunja_host_network: true`: the container then shares the
host's network and listens only on `vikunja_bind_ip:vikunja_external_port`.

### When Forgejo's address changes

Vikunja knows a person by Forgejo's address and their number there. With a new address it would make a second account,
without the boards. So give the role the new address and run it right after Forgejo's own run:

```yaml
vikunja_forgejo_url: "http://127.0.0.1:3300/"            # stays: the role calls Forgejo on the host
vikunja_forgejo_issuer: "https://forgejo.example.com"    # what people open
```

1. Before anything changes, the role asks Forgejo for its address and stops when it is another one.
2. It reads the former address from Vikunja's config file on the host. When accounts have it, Vikunja is stopped, the
   database is copied to `<vikunja_base_dir>/database-copies/` (root only, checked by SQLite), and the address is changed
   in the three places that hold it: the accounts, the linked accounts and the teams from Forgejo. Local accounts are not
   touched. When this fails, Vikunja is started again as it was.
3. A person whom both addresses already know has two accounts. The role names both and stops before any change, because
   only you can say which one stays.
4. Accounts of an address that is neither Forgejo's nor a known former one stop the run too, before any change: a restore
   into a new folder or a sign-in that was switched off leaves no trace of the former address. Name it in
   `vikunja_forgejo_former_issuers` and the accounts are moved, or in `vikunja_forgejo_ignored_issuers` and they stay.

A second run changes nothing. **The way back** is the same run with the old address, after Forgejo's own way back; it moves
the accounts made in the meantime too. The newest `vikunja_database_copies_keep` copies stay; each is as large as the
database, and the daily backup holds them too. A dry run (`--check`) says how many entries a real one would move.

The container trusts the public certificate authorities. When Forgejo's certificate comes from another one, name its PEM
file on the host in `vikunja_forgejo_ca_file`.

Service accounts get local accounts and API tokens made by an administrator;
`vikunja_local_login_enabled` keeps that sign-in available.

```yaml
- ansible.builtin.include_role:
    name: "cookscodeinc.docker.vikunja"
  vars:
    vikunja_host_network: true
    vikunja_forgejo_login_enabled: true
    vikunja_forgejo_admin_username: "{{ forgejo_admin_session_user }}"
    vikunja_forgejo_admin_password: "{{ forgejo_admin_session_password }}"
```

## Service accounts (entry point `service_accounts`)

Services that work on the boards without a person (a read-only mirror, a sync job) get local Vikunja accounts with
one scoped API token each. This role holds nothing about AI agents: an agent's own account and token are made by
`cookscodeinc.ai.vikunja_agent_access`. Nothing is done by hand:

1. Each account in `vikunja_service_accounts` (`{username, email}`) is looked up and, if missing, created with Vikunja's
   own command line in the running container (`vikunja user create`). Vikunja has no admin API for users.
2. The account gets a random password for this run only, signs in once through the API, and gets that password
   replaced by another unknown one at the end, like the forgejo role's `admin_session`.
3. The token: a saved one (`<vikunja_base_dir>/service-tokens/<username>.json`, root, 0600) that still works and is
   more than `vikunja_service_token_renew_days` from its end is kept, so a re-run changes nothing. Otherwise a new one
   is made (`vikunja_service_token_days` long), saved, and the account's older tokens of the same title are removed. A record an earlier setup left in
   `<vikunja_base_dir>/agent-tokens/` is taken over once (the same token stays in use) and the old file removed.
4. Permissions: every permission Vikunja offers (`/api/v1/routes`) in the groups starting with
   `vikunja_service_token_group_prefixes` (projects, tasks, labels), minus `vikunja_service_token_denied`: the accounts never
   delete boards, their views or their columns. Plus only the read permissions of the groups starting with
   `vikunja_service_token_read_group_prefixes` (teams): an account finds the company team and its people, to share a new
   board with the team and assign its tasks, but never changes a team.
5. The run proves each token reads the boards, then hands the tokens to the caller as the fact
   `vikunja_service_tokens` (`{username: token}`), never logged.

```yaml
- ansible.builtin.include_role:
    name: "cookscodeinc.docker.vikunja"
    tasks_from: "service_accounts"
  vars:
    vikunja_service_accounts:
      - {username: "cookscodeinc-board-mirror", email: "cookscodeinc-board-mirror@noreply.localhost", access: "read"}
# the token is then in vikunja_service_tokens['cookscodeinc-board-mirror']
```

The Vikunja command line receives the one-run password as an argument inside the container for a moment; it is
replaced before the run ends.

`access: read` on an account (the GitHub mirror, design D9) gives its token only the read permissions of those
groups. Each token record keeps its access and `vikunja_service_token_policy`; when either changes, the token is
replaced on the next run (policy 2, 2026-12-10: tokens also never take a board's sharing away; policy 3, 2026-12-10:
tokens also read the company team).

## The company team (entry point `team`)

One team in Vikunja (design D10): a board shared with it is visible to everyone on it, the owner and the listed
accounts (for example a read-only GitHub mirror). A dedicated service account, `vikunja_team_service_account` (`cookscodeinc-ansible`),
made with Vikunja's command line like the service accounts, creates the team and adds the people; it signs in with a
one-run password replaced at the end, so no other account ever administers the team. People are only ever added, never
removed. A person must have signed in to Vikunja once (Log in with Forgejo) before joining; service
accounts come from `service_accounts`, so run that first. `vikunja_team_optional_members` lists accounts that join
once they exist and are skipped, without failing, while they do not: accounts another role makes after this one has
run, such as an agent's own account. The run proves every listed person and admin is on the
team and sets the fact `vikunja_team_id`.

```yaml
- ansible.builtin.include_role:
    name: "cookscodeinc.docker.vikunja"
    tasks_from: "team"
  vars:
    vikunja_team:
      name: "Cook's Code"
      admins: ["admin"]
      members: ["cookscodeinc-board-mirror"]
    vikunja_team_optional_members: ["cookscodeinc-local-agent"]
```

## Board layout: groups, project boards and main boards (entry point `boards`)

A board that already exists and was made by somebody else (a person, an import) keeps its own columns and view:
the layout only shares it with the team and puts the project boards under it. The standard columns are for the
boards the layout's own account makes. The run's report lists such boards under `kept`.

Every project gets its own board, and each group of projects gets one **main board** that shows all of the group's
cards in one place. The layout comes from a list, so adding a project is one line and a normal run.

- A **group** (for example `Ansible`) is a board. Each listed **project** is a board under it. A card lives on exactly
  one project board.
- Every board has the same columns (`vikunja_board_columns`). New cards start in the first one; `Done` marks a card
  done.
- The group is shared with the company team, so its project boards are too.
- The **main board** is a saved filter over the group's boards, shown as a board with the same columns. It holds no
  cards of its own. An existing board with a group's name is kept and becomes the group; its cards stay where they are.
- Nothing is ever deleted: the program has no delete call. A board that is no longer listed stays as it is.

```yaml
- ansible.builtin.include_role:
    name: "cookscodeinc.docker.vikunja"
    tasks_from: "boards"
  vars:
    vikunja_team: {name: "Cook's Code"}
    vikunja_board_groups:
      - title: "Ansible"
        mode: "watch"
        projects:
          - {title: "cookscodeinc.docker"}
          - {title: "cookscodeinc.pkgs"}
```

`-e vikunja_board_plan=true` changes nothing and lists what a run would do.

### Keeping a main board in step: `watch` or `sync`

In Vikunja each board keeps its own columns: a card in `In progress` on its project board is not automatically in
`In progress` on the main board. Each group therefore says how its main board is kept in step.

| | `watch` | `sync` |
| :--- | :--- | :--- |
| Who it is for | Someone who watches while agents or a team move the cards | Someone who plans by moving cards on the main board |
| What you do | Open the main board and read it | Drag a card on the main board or on its project board |
| To change a card yourself | Change it on its project board | Drag it on either board |
| If both boards change at once | The project board is right | The project board wins, and it is logged |

The `mode` is recorded on the main board by this entry point. The service that copies column moves is not in this
role yet (Project Boards PB-26); until it is, a main board shows every card but new cards appear in its first column.

## GitHub Projects (`files/github_boards.py`)

The program that connects the company's GitHub Projects with the Vikunja boards (design "Project Boards", D8 to
D13). It runs on the owner's machine with the owner's own `gh` login, only through ansible-config's
`bin/example-boards`, never as an agent. The GitHub login needs the Projects permission once:
`gh auth refresh -s project` (finish the sign-in in the browser; `gh auth status` lists `project` among the scopes).

- `export` (PB-20): reads every open project of the organization (or the listed ones) with read-only GraphQL
  queries and writes one file per project, `<board inbox>/<owner>-<number>.json` (mode 0640), with the project,
  its Status options and its items (archived items left out). The board inbox is made by
  `cookscodeinc.ai.vikunja_agent_access`: the owner writes, the agent's group reads. The agent's `board-import
  --github` then makes or updates one Vikunja board per project, which from then on owns it (D13).
- The one-way mirror back to the same GitHub projects (plan and apply, PB-10 to PB-12) comes next in this program.

## Daily backup (entry points `backup` and `backup_accept`)

A full backup of Vikunja every day, on this host, made by a systemd timer. Off by default. Something is wrong right now?
[How to restore](#how-to-restore).

```yaml
- hosts: vikunja_hosts
  gather_facts: false
  tasks:
    - ansible.builtin.include_role: {name: cookscodeinc.docker.vikunja, tasks_from: backup}
      vars:
        vikunja_backup_state: "present"
        vikunja_backup_dir: "/mnt/backup-disk/vikunja"
        vikunja_backup_mount_point: "/mnt/backup-disk"
    - ansible.builtin.include_role: {name: cookscodeinc.docker.vikunja, tasks_from: backup_accept}
```

`backup` is cheap and safe to repeat: it keeps the timer installed. `backup_accept` makes a backup now and proves it, so
it stops Vikunja once and takes as long as copying everything: run it when you want that, not in every run.

Each backup is one folder, named for its time in UTC (`20260131T045000Z`), that is complete by itself: `deployment/` is
the whole `vikunja_base_dir` (boards, attached files, settings, the service secret, the tokens), and `backup.json` says
when it was made, by which image, and how long Vikunja was stopped. `vikunja_files_dir` and `vikunja_db_dir` are in
folders of their own (`files/`, `db/`) when a site moved them out of `vikunja_base_dir`. Unchanged files are shared
between the days (hard links). It holds secrets, so the folder is root's alone.

The shared helper `cookscodeinc.utils.container_app_backup` makes the backup; its README has every step. It copies
everything while Vikunja runs, stops Vikunja, copies what changed since then and the whole database, and starts it again
whatever happens. The boards and the tools that use them do not answer in that time. How long it is depends on the number
of attached files, the size of the database and the disks; every backup writes its own number down
(`sudo grep stopped_seconds /var/backups/cookscodeinc-vikunja/*/backup.json`). It never upgrades or replaces Vikunja: it
only stops and starts the container that exists.

What lies behind a link that leads out of the folders above is not in a backup. The nightly run does not fail for it, but
it prints a line for each, and `backup_accept` fails until it is settled: put the real folder back in the link's place
(or mount it there: a mounted folder is copied), or list the link in `vikunja_backup_accepted_links`.

`backup_accept` proves it: it makes a backup now, restores it into a stand-in folder, compares every file, lets the
image that runs now open the restored database in a container without network, and requires every attached file the
database names. When one is missing, the message says whether the live boards lack it too: then it was lost before the
backup. It does not prove that Vikunja serves the restored boards in a browser. At the end it fails when the last run
before it had failed or was more than 36 hours ago: the new backup is good, but the nightly ones were not being made. Run
it once more when you know why: the second one passes.

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| `vikunja_backup_state` | str | `present` installs the timer. `absent` and `teardown` remove it and the program. The backups stay in every case; delete them by hand. | `"absent"` |
| `vikunja_backup_dir` | path | Folder that holds the backups. A folder of its own: the role closes it to every account but root, so it refuses one that holds other things. Best on another disk than the boards. | `"/var/backups/cookscodeinc-vikunja"` |
| `vikunja_backup_mount_point` | str | Mount point of the backup disk. A run refuses while nothing is mounted there, so a missing disk never fills the system disk. Empty: no check. | `""` |
| `vikunja_backup_time` | str | Time of day of the run, `HH:MM`, by the host's own clock and time zone (`timedatectl` shows it). | `"04:50"` |
| `vikunja_backup_keep_days` | int | Days a backup is kept. The three newest always stay. | `14` |
| `vikunja_backup_min_free_gib` | int | GiB that must stay free on the backup disk after a run. | `20` |
| `vikunja_backup_longest_stop_minutes` | int | Longest time a backup may keep Vikunja stopped. After it the copy is ended, Vikunja is started and the run fails. | `30` |
| `vikunja_backup_accepted_links` | list | Links that lead to a place outside the backup and that you accept as a gap: full paths on the host, exactly as a run prints them, no patterns. Any other makes the proof fail. | `[]` |

**How to see that it worked:** `systemctl list-timers cookscodeinc-vikunja-backup.timer` shows the next and the last run,
and `sudo python3 -I /opt/cookscodeinc-vikunja-backup/backup.py status /etc/cookscodeinc-vikunja-backup/config.json`
begins with how old the newest finished backup is in hours (more than about 25 means that a night is missing) and whether
the last run failed. `null` in the first means that no finished backup is in the folder: none was made yet, or the backup
disk is not mounted. `last_run_failed` can still be `false` then, because it is about the last run and not about the disk.
`journalctl -u cookscodeinc-vikunja-backup` says why one failed. **Nobody is told by itself when the backups stop being
made:** look there from time to time, or run `backup_accept`, which fails then.

## How to restore

This brings back all boards as they were at the time of one backup, and with them the Vikunja version that made the
backup. So it is also the way back after an upgrade of Vikunja that went wrong: choose the newest backup that the old
version made.

You need one root shell on the host. The boards are down from step 4 to step 6. Nothing is deleted: what is there now is
kept beside the restored data until you remove it in the last step.

1. **On a new machine only:** set `vikunja_image` to the image named in the backup's `backup.json` and run this role once,
   so that the container exists. Copy the backup folder to the machine with `rsync -aHAX --numeric-ids`.
2. **Choose a backup.** `ls /var/backups/cookscodeinc-vikunja` lists them (your `vikunja_backup_dir`), newest last. Put its
   folder in the first line. All later steps need these lines: type them again whenever you have to open a new shell.

   ```bash
   BACKUP=/var/backups/cookscodeinc-vikunja/20260131T045000Z
   PROJECT=/opt/vikunja
   grep '"image"' "$BACKUP/backup.json"
   ```

   The last line shows the Vikunja image that made the backup. That version will run after the restore. (Vikunja changes
   its database when a newer version opens it, so an old database and an old version belong together.)
3. **Look for room.** The disk of `$PROJECT` needs room for the whole copy beside the present data. When it is too small for
   both, make room first.

   ```bash
   du -sh "$BACKUP/deployment"
   df -h "$PROJECT"
   ```

4. **Stop the daily backup and Vikunja, and set the present data aside:**

   ```bash
   systemctl stop cookscodeinc-vikunja-backup.timer cookscodeinc-vikunja-backup.service
   cd "$PROJECT" &&
     docker compose stop --timeout=120 vikunja &&
     cd / &&
     mv --no-target-directory "$PROJECT" "$PROJECT.before-restore"
   ```

   Stopping the backup's service matters too: a backup that runs at that moment would start Vikunja in the middle of this.
5. **Copy the backup in its place:**

   ```bash
   [ -d "$PROJECT.before-restore" ] &&
     rsync -aHAX --numeric-ids --delete "$BACKUP/deployment/" "$PROJECT/"
   ```

   When it stops half-way (a lost connection, a full disk), run these lines again; they go on where they were. Do not
   repeat step 4: what is in `$PROJECT.before-restore` is your only copy of the data from before.
   When the backup also has a folder `files/` or `db/`, see [below](#files-or-database-in-a-folder-of-their-own) now.
6. **Start Vikunja** and see it answer:

   ```bash
   cd "$PROJECT" && docker compose up --detach vikunja
   curl --fail --retry 30 --retry-all-errors --retry-delay 2 http://127.0.0.1:3456/api/v1/info
   ```

   It is `up`, not `start`: after an upgrade the container that exists is the newer version. `up` makes it again from the
   restored Compose file; with the same version it only starts it.
7. **Look at it in the browser**: sign in, open a board, a card and an attached file.
8. **Set `vikunja_image` to the version that runs now**, the one from step 2, when your settings name another one. Then run
   your play for this role once more, so that the settings are the ones you keep in Ansible, and start the daily backup:

   ```bash
   systemctl start cookscodeinc-vikunja-backup.timer
   ```

   When its time of day has passed since the last run, it makes a backup at once, and the boards stop once more for that.
9. **When you are sure**, remove what was set aside:

   ```bash
   rm --recursive "$PROJECT.before-restore"
   ```

**What is gone after a restore:** everything made since that backup, and that includes what other programs still
remember. An API token or an account that was made later is unknown to the restored Vikunja, also when a tool still holds
it. The tokens of `vikunja_service_accounts` are in the backup. Run your plays for `service_accounts`, `team` and
`boards` once more, and those of every tool that has its own account here; tokens that people made are made again by hand.

### Files or database in a folder of their own

Only when your site moved `vikunja_files_dir` or `vikunja_db_dir` out of `vikunja_base_dir`. The backup then has a folder
`files/` or `db/`, and `backup.json` says under `folders` where it was. After step 5, once for each (here `db`):

```bash
PART=db
PLACE=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["folders"][sys.argv[2]])' "$BACKUP/backup.json" "$PART")
mv --no-target-directory "$PLACE" "$PLACE.before-restore" &&
  rsync -aHAX --numeric-ids --delete "$BACKUP/$PART/" "$PLACE/"
```

When the copy stops half-way, run only the `rsync` line again.

### Going back

To what was there before the restore, in the same shell (or after the lines of step 2):

```bash
cd "$PROJECT" &&
  docker compose stop --timeout=120 vikunja &&
  cd / &&
  mv --no-target-directory "$PROJECT" "$PROJECT.restored" &&
  mv --no-target-directory "$PROJECT.before-restore" "$PROJECT" &&
  cd "$PROJECT" &&
  docker compose up --detach vikunja
```

Folders of their own are moved back the same way, before the last line. Then start the timer (step 8), and remove
`$PROJECT.restored` when you no longer need it.

## Service secret

The secret that signs sign-ins is generated once on the host into `secret.env` (mode 0600, root) and is never
rewritten, so re-running the role does not sign anyone out. It is not in the Compose file or the Ansible log.

## Lifecycle

- `present` configures and starts the stack.
- `absent` removes the Compose stack and the socket for a proxy, preserving boards, files and the secret.
- `teardown` also removes the Compose file. Image and data removal require explicit flags.

The data removal flag removes the entire role deployment directory, including every board. Keep this directory
dedicated to this role.

## Role Variables

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| `vikunja_container_engine` | str | Container engine. Choices: `docker`. | `docker` |
| `vikunja_state` | str | Deployment lifecycle. Choices: `present`, `absent`, `teardown`. | `present` |
| `vikunja_teardown_remove_data` | bool | Permanently remove the deployment directory: boards, uploaded files and the service secret. | `false` |
| `vikunja_teardown_remove_images` | bool | Remove the Compose service image during teardown. | `false` |
| `vikunja_image` | str | Container image reference, pinned to a release. | `vikunja/vikunja:2.8.0` |
| `vikunja_container_name` | str | Container name. | `vikunja` |
| `vikunja_pull_policy` | str | Compose pull policy. Choices: `missing`, `always`, `never`. | `missing` |
| `vikunja_pull_images` | bool | Ask the shared container engine to force image pulls. | `false` |
| `vikunja_restart_policy` | str | Container restart policy. Choices: `no`, `always`, `on-failure`, `unless-stopped`. | `unless-stopped` |
| `vikunja_base_dir` | path | Deployment directory for the Compose file, the service secret and the data directories. | `/opt/vikunja` |
| `vikunja_bind_ip` | str | Published host address. The default keeps Vikunja local to the host, like Forgejo. | `127.0.0.1` |
| `vikunja_external_port` | int | Published host port. | `3456` |
| `vikunja_internal_port` | int | Service port inside the container. | `3456` |
| `vikunja_files_dir` | path | Uploaded attachments and avatars. | `/opt/vikunja/files` |
| `vikunja_db_dir` | path | SQLite database directory (boards, tasks, users and API tokens). | `/opt/vikunja/db` |
| `vikunja_public_url` | str | Address people and tools use. Empty uses http://<bind address>:<external port>/. | `""` |
| `vikunja_other_urls` | list | Further addresses the boards are opened by, each with a slash at the end. Forgejo gets a return address for each. | `[]` |
| `vikunja_transport_state` | str | `present` keeps a socket for a proxy on this host. Choices: `present`, `absent`. | `absent` |
| `vikunja_transport_backend_dir` | str | Directory of that socket (`http.sock`), one level under `/run`. | `/run/cookscodeinc-vikunja` |
| `vikunja_transport_group` | str | System group that may open it, besides root. | `cookscodeinc-vikunja-proxy` |
| `vikunja_transport_unit` | str | Name of the systemd units. | `cookscodeinc-vikunja-http` |
| `vikunja_timezone` | str | Timezone for due dates and reminders. | `UTC` |
| `vikunja_enable_registration` | bool | Let anyone who can reach the page sign up with a local password. Off; accounts come from Forgejo sign-in. | `false` |
| `vikunja_local_login_enabled` | bool | Allow local username and password sign-in (accounts made by an administrator, for example agents). | `true` |
| `vikunja_host_network` | bool | Share the host's network instead of publishing a port, so Vikunja can reach a Forgejo on the host's loopback address. | `false` |
| `vikunja_forgejo_login_enabled` | bool | Add a Log in with Forgejo button (OAuth2 application registered in Forgejo, OpenID Connect provider in Vikunja). | `false` |
| `vikunja_forgejo_url` | str | Where this role calls Forgejo's API, ending in a slash. | `http://127.0.0.1:3300/` |
| `vikunja_forgejo_issuer` | str | Forgejo's own address exactly as it reports it (the OpenID Connect issuer). Empty uses `vikunja_forgejo_url` without its trailing slash. | `""` |
| `vikunja_forgejo_former_issuers` | list | More addresses Forgejo had before, whose accounts are moved to its present one. | `[]` |
| `vikunja_forgejo_ignored_issuers` | list | Addresses of other sign-in servers used before, whose accounts stay as they are. An address in neither list stops the run. | `[]` |
| `vikunja_database_copies_keep` | int | How many copies of the database the move of the accounts keeps (at least one). | `3` |
| `vikunja_forgejo_ca_file` | str | PEM file on the host with a certificate authority the container trusts besides the public ones. | `""` |
| `vikunja_forgejo_admin_username` | str | Administrator from the caller's Forgejo `admin_session`; owns the OAuth2 application. | `""` |
| `vikunja_forgejo_admin_password` | str | That session's one-run password. Never logged. | `""` |
| `vikunja_forgejo_login_name` | str | Provider name on the login button. | `Forgejo` |
| `vikunja_forgejo_oauth_app_name` | str | OAuth2 application name in Forgejo. Keep it dedicated: same-named applications are replaced. | `Vikunja project boards` |
| `vikunja_ready_retries` | int | How many times a run checks that Vikunja answers after it starts. | `30` |
| `vikunja_ready_delay` | int | Seconds between those checks. | `2` |

## Example

```yaml
---
- name: Deploy Vikunja
  hosts: "vikunja_hosts"
  become: true
  roles:
    - role: "cookscodeinc.docker.vikunja"
      vars:
        vikunja_timezone: "America/Los_Angeles"
```

## Author Information

Maintained by **Jared W. Cook**. Licensed under AGPL-3.0-or-later.

## GitHub Projects export (optional)

Entry point `github_boards` reads GitHub Projects (never writes to GitHub) and writes one file per project into a
folder, run as `vikunja_github_boards_writer` with that person's own `gh auth login`.

```yaml
- ansible.builtin.include_role:
    name: cookscodeinc.docker.vikunja
    tasks_from: github_boards
  vars:
    vikunja_github_boards_owner: example-org
    vikunja_github_boards_dest: /srv/board-inbox
    vikunja_github_boards_writer: owner
```

| Variable | Default | What it is |
| --- | --- | --- |
| `vikunja_github_boards_mode` | `"export"` | Entry point github_boards: export (reads GitHub only). |
| `vikunja_github_boards_owner` | `""` | GitHub organization or user whose Projects are read. |
| `vikunja_github_boards_projects` | `[]` | Project numbers; empty means every open project. |
| `vikunja_github_boards_dest` | `""` | Existing folder that gets one file per project. |
| `vikunja_github_boards_writer` | `""` | The account that may write into that folder and runs the export. |
| `vikunja_github_boards_program` | `"{{ role_path }}/files/github_boards.py"` | The program. |
