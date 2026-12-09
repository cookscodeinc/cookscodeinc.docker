# vikunja

Deploy [Vikunja](https://vikunja.io), the self-hosted task and project board app, through the collection's
shared container engine. Docker Engine, Compose v2, `community.docker`, and `cookscodeinc.utils` are required.

Cook's Code uses it for the company project boards that replace the work tracker spreadsheets: the owner works in
the browser (list, table, Kanban and Gantt views) and agents work through its API with their own tokens. Design:
"Project Boards: Design (Draft)" in the company Drive.

The default address is `http://127.0.0.1:3456/`, local to the host like Forgejo. Nothing is published beyond the
bind address. Data is SQLite plus uploaded files, both inside `vikunja_base_dir`, so backing up that directory
backs up every board.

## First account

Registration is off. To create the first account, run once with `vikunja_enable_registration: true`, sign up in
the browser, then run again with it off. Agents get their own accounts and API tokens (Settings > API Tokens).

## Service secret

The secret that signs sign-ins is generated once on the host into `secret.env` (mode 0600, root) and is never
rewritten, so re-running the role does not sign anyone out. It is not in the Compose file or the Ansible log.

## Lifecycle

- `present` configures and starts the stack.
- `absent` removes the Compose stack, preserving boards, files and the secret.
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
| `vikunja_public_url` | str | Address people and agents use. Empty uses http://<bind address>:<external port>/. | `""` |
| `vikunja_timezone` | str | Timezone for due dates and reminders. | `UTC` |
| `vikunja_enable_registration` | bool | Let anyone who can reach the page sign up. Off; turn on once to create the first account. | `false` |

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
