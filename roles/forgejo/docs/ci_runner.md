# forgejo role: ci_runner entry point

The Forgejo Actions runners on a CI guest: one or more runner services, each with its own registration, labels and job
capacity.

The entry point runs on the guest over its Ansible-managed key (`ci_guest_identity`, entry point `connect`). It keeps the
pinned runner binary, the runner account, and each runner's configuration, service and registration; then it proves
every present runner registered and online in Forgejo. Registration and the proof run on
`forgejo_ci_runner_forgejo_host` with a one-run administrator session (the `admin_session` entry point), closed in every
case.

The guest can be any machine with a container engine. This role does not make, start, resize or remove one, and does not
touch its network. When the guest is a virtual machine, whatever makes it also gives it its network, its way to the
package sources (for example `cookscodeinc.utils.egress_proxy`) and its way to Forgejo: this role's
[guest relay](guest-relay.md).

## Takeover

The role takes over the runners of an existing guest in place. It never registers a runner that already has a
configuration on the guest: an existing configuration keeps its registration (UUID and token). A runner with no
configuration is registered once; if Forgejo already has that name, the run stops.

One case is finished instead of stopped: a run that ended between the registration and the first write of the
configuration leaves a registration whose token nobody has. The role removes a registration, and registers the runner
again, only when all of these hold: the name is one of this guest's `forgejo_ci_runner_runners`, exactly one registration
in Forgejo has that name, the guest has no configuration for it, and that registration was never used. "Never used" is
read from three fields of `GET /api/v1/admin/actions/runners`: `status` is `offline`, `version` is empty and `labels` is
empty. The runner program sends its version and labels when it first connects, and Forgejo keeps both while the runner is
switched off, so a runner that ran before and is only off still stops the run.

When the run stops there and the registration is an old one of this guest (the guest was made again, for example), run the
entry point once with `forgejo_ci_runner_state: absent` for this guest, then again with `present`. The first run removes
this guest's runners and their registrations, the second registers them anew.

`forgejo_ci_runner_change_guard` makes a takeover provable: when it lists settings (for example `runner.capacity`),
the run stops before any change if anything else in an existing runner's configuration or a runner unit would change.
The run prints the names (never the values) of the settings that change.

## Capacity and runner count

`forgejo_ci_runner_capacity` is the number of jobs each runner runs at the same time; `forgejo_ci_runner_runners`
lists the runners, each with its own registration and optionally its own `capacity`, `labels`, `privileged`, `unit`,
`config` and `home`. Size the capacity to the guest: every job runs in its own container on the guest's container engine and
shares its vCPUs and memory.

A changed configuration restarts that runner; running jobs get `forgejo_ci_runner_shutdown_timeout` to finish.

## Privileged runners

Job containers are unprivileged. A runner with `privileged: true` runs its jobs in privileged containers, for
builds that need their own sandbox, such as `flatpak-builder` (bubblewrap needs user namespaces). Such a job can
take over the CI guest, never the host: the guest stays behind its network guard. Give a privileged runner labels
of its own, used only by the workflows that need it; the role stops when a privileged and an unprivileged runner
share a label, so an ordinary job can never land in a privileged container.

## Daily cleanup on the guest

The entry point installs the timer `cookscodeinc-forgejo-ci-cleanup` (every `forgejo_ci_runner_cleanup_interval`,
default `1d`). It removes what finished jobs leave behind and nothing else:

| Step | Command | Removes |
| --- | --- | --- |
| 1 | `docker container prune --force --filter until=<forgejo_ci_runner_cleanup_container_age>` | Stopped containers older than the age (default `24h`) |
| 2 | `docker image prune --force` | Dangling (untagged) images only |
| 3 | `docker builder prune --force --filter until=<forgejo_ci_runner_cleanup_build_cache_age>` | Build cache older than the age (default `72h`) |
| 4 | `fstrim --all --verbose --quiet-unsupported` (when `forgejo_ci_runner_cleanup_trim`) | Nothing; tells the disk which blocks are free |

Running containers, tagged images (the runner label images and `ci_image` builds, which the `ci_image` entry point
keeps to the listed plus one previous version) and volumes are never touched. Step 4 gives the space back to the host
only when the guest disk has discard enabled; without it, the space stays reusable inside the guest.
`forgejo_ci_runner_cleanup: false` removes the timer; `absent` and `teardown` remove it with the runners.

## Removal

`absent` removes every listed runner (service, configuration, state and
Forgejo registration), the daily cleanup timer, the runner binary and the account. `teardown` does the same. The guest itself is
kept: it has its administrator key and its CI images from other entry points, and belongs to whoever made it.

What is not there is passed over: `absent` also works on a guest that never got a runner service, where it removes the
registrations Forgejo still has, and a second run changes nothing. A service that is there but cannot be stopped stops
the run before anything of it is removed.

### A guest that is off, gone or broken inside

`absent` works in the guest, so it stops when the guest cannot be used. With
`forgejo_ci_runner_registrations_only: true` it takes only the registrations out of Forgejo: every task runs on
`forgejo_ci_runner_forgejo_host` and none in the guest. It removes the registrations whose name is in this guest's
`forgejo_ci_runner_runners` and no other. A name Forgejo does not have is fine. When Forgejo has two registrations of one
name, the run stops before it removes any and says which name. Use it before you delete a guest: what is left inside it
would only try to connect with a registration that is gone. State `present` refuses the setting.

## Example

```yaml
- hosts: ci_runner_guests
  tasks:
    - ansible.builtin.include_role:
        name: cookscodeinc.docker.forgejo
        tasks_from: ci_guest_identity/connect
    - ansible.builtin.include_role:
        name: cookscodeinc.docker.forgejo
        tasks_from: ci_runner
      vars:
        forgejo_ci_runner_capacity: 2
        forgejo_ci_runner_runners:
          - name: ci-runner-1
```

## Role Variables

The settings this page does not name above:

| Variable | Type | Description | Default |
| :--- | :--- | :--- | :--- |
| `forgejo_ci_runner_labels` | list | Labels every runner declares (name or name:docker://image), unless a runner sets its own. | `[]` |
| `forgejo_ci_runner_server_url` | str | Forgejo's URL as the guest reaches it (the relay), ending in /. | `""` |
| `forgejo_ci_runner_connection` | str | Name of the server connection in each runner's configuration. | `forgejo` |
| `forgejo_ci_runner_timeout` | str | Longest a job may run. | `3h` |
| `forgejo_ci_runner_log_level` | str | Runner log level. | `info` |
| `forgejo_ci_runner_job_env` | dict | Environment variables handed to every job (runner.envs), for site values such as Forgejo's URL as jobs reach it, the package proxy or a CLA account map, so workflow files carry no address or account of their own. Names are capitals, digits and underscores; values are strings. Empty: runner.envs is left out of the configuration. A change on an existing runner needs runner.envs in forgejo_ci_runner_change_guard. | `{}` |
| `forgejo_ci_runner_user` | str | Account the runners run as (no login). | `forgejo-runner` |
| `forgejo_ci_runner_group` | str | Group of that account; it may read the runner configurations. | `forgejo-runner` |
| `forgejo_ci_runner_container_group` | str | Group that may use the container engine (supplementary group of the runner account). | `docker` |
| `forgejo_ci_runner_container_service` | str | Container engine unit the runners need. | `docker.service` |
| `forgejo_ci_runner_docker_host` | str | Container engine socket the runners use. | `unix:///var/run/docker.sock` |
| `forgejo_ci_runner_binary_path` | str | Where the runner binary is installed. | `/usr/local/bin/forgejo-runner` |
| `forgejo_ci_runner_binary_url` | str | HTTPS URL of the runner binary, downloaded on the controller only when the guest's copy is missing or different. | `""` |
| `forgejo_ci_runner_binary_checksum` | str | `sha256:<hex>` of the runner binary; the run stops when the installed binary differs and cannot be replaced. | `""` |
| `forgejo_ci_runner_online_retries` | int | Attempts (2 s apart) to see every present runner online in Forgejo. | `30` |
| `forgejo_ci_runner_cleanup_docker_cli` | str | Docker CLI the cleanup service runs. | `/usr/bin/docker` |
| `forgejo_ci_runner_cleanup_fstrim_cli` | str | fstrim the cleanup service runs. | `/usr/sbin/fstrim` |
| `forgejo_ci_runner_unit_dir` | str | Directory of the clean-up timer's unit files on the guest. Only the tests change it. | `/etc/systemd/system` |
| `forgejo_ci_runner_forgejo_url` | str | Forgejo's URL on that host (for example http://127.0.0.1:3000). | `""` |
| `forgejo_ci_runner_admin_cli` | list | Command that runs the Forgejo CLI on that host (with become), for the administrator session. | `[]` |
| `forgejo_ci_runner_admin_cli_options` | list | Options passed to the Forgejo CLI. | `[]` |
| `forgejo_ci_runner_admin_user` | str | Forgejo account reserved for Ansible (entry point admin_session). | `""` |
| `forgejo_ci_runner_admin_email` | str | E-mail address of that account. | `""` |
| `forgejo_ci_runner_render_dir` | str | Entry point render: absolute controller directory the files are written to. | `""` |
| `forgejo_ci_runner_render_connection` | dict | Entry point render: placeholder uuid and token written instead of a registration. | `{"uuid": "00000000-0000-0000-0000-000000000000", "token": "render-placeholder"}` |

Every option is in `meta/argument_specs.yml`.
