# Paperclip

Private, authenticated Paperclip management interface for a controller-managed
agent fleet. The official release image is pinned by immutable digest
(version 2026.1117.0). The role uses the shared container engine and preserves
the embedded database and two independent application secrets.

## Requirements and deployment

- Docker Engine 28 or newer and Docker Compose v2 on the target host.
- Compatible reviewed versions of the Docker and Utils collections and
  the `community.docker` collection.
- Local image availability or registry access for the pinned images.
- A dedicated deployment directory and an unused loopback port.

Docker Engine versions before 28 have a known localhost port publication
exposure issue. The role checks the engine version before deployment; this
minimum version is not a substitute for network isolation tests.
See [Docker port publishing](https://docs.docker.com/engine/network/port-publishing/).

Use a dedicated inventory group and the standard role interface:

```yaml
---
- name: Deploy private Paperclip management
  hosts: "paperclip_hosts"
  become: true
  roles:
    - role: "cookscodeinc.docker.paperclip"
      vars:
        paperclip_state: "present"
        paperclip_bind_ip: "127.0.0.1"
        paperclip_external_port: 3100
        paperclip_public_url: "http://localhost:3100"
        paperclip_shared_network: ""
```

Save the playbook as `paperclip.yml` and run
`ansible-playbook -i inventory.yml paperclip.yml -K` after reviewing the
inventory and dependencies. The role does not install Docker. Use the
`cookscodeinc.pkgs.docker_ce` role or an existing reviewed installation
for that prerequisite.

## The owner's account and the company

Paperclip gives the administration to the first account that claims it. Give the role the owner's account and it does
that right after the first start, through Paperclip's own web interface:

```yaml
paperclip_owner_email: "owner@example.com"
paperclip_owner_name: "Owner"
paperclip_owner_password: "{{ vault_paperclip_owner_password }}"
paperclip_company_name: "Example Company"
```

A second run signs in, finds all of it and changes nothing. It never changes a password: when Paperclip refuses the
sign-in, the run stops and says so. Without `paperclip_owner_email` open Paperclip in a browser on the host, make an
account and choose **Claim this instance** before anybody else can reach it.

## An installation that is there already

The role marks an installation that it made from nothing (`.cookscodeinc-paperclip` in `paperclip_base_dir`) and never
sets such a one aside. For one without the mark:

| `paperclip_replace_existing_approved` | A plain one, as an older version of this role made it | One with more: other compose files, mounts, containers, networks |
| :--- | :--- | :--- |
| `false` (default) | goes on as it is | the run names what it has and stops; nothing is changed |
| `true` | is set aside, a new one is made | is set aside, a new one is made |

Setting aside stops the containers, moves the whole folder to `paperclip_base_dir` with `.replaced-` and the date behind
it (root only), and then removes the containers. The units in `paperclip_replace_units` and the folders in
`paperclip_replace_folders` go with it. Volumes stay under their names. **Nothing is deleted;** the run says where all of
it is. **The new Paperclip starts empty:** no account, company or key of the old one is in it.

## Workers in Kubernetes

`paperclip_cluster_socket_dir` names the folder with the socket that leads to the cluster's API: Paperclip then reaches it
at `https://127.0.0.1:6443`, and nothing else of the network the cluster is in. It also puts Paperclip's provider,
`@paperclipai/plugin-kubernetes`, beside Paperclip, exactly the versions in
`files/plugins/package-lock.json`; they belong to the release of `paperclip_image`, so change both together. The host
fetches them from registry.npmjs.org, because Paperclip's container has no way out. The role changes one thing in the
provider: it names the work folder of its boxes, `/workspace`, which Paperclip 2026.1117.0 needs and it leaves out;
without that every task stops. A release where those lines look different stops the run. The socket, and switching the
provider on in Paperclip, are the work of whoever makes the cluster.

## The model gateway

With `paperclip_model_socket_dir` a small Nginx container joins Paperclip's own network and passes three addresses
(`/v1/models`, `/v1/responses`, `/v1/chat/completions`) to the gateway's Unix socket on the host. It listens on
`127.0.0.1:3188` inside that network, so only Paperclip reaches it. The gateway itself is not part of this role.

## Role Variables

| Variable | Type | Description | Default |
| --- | --- | --- | --- |
| `paperclip_container_engine` | str | Supported engine. | `docker` |
| `paperclip_state` | str | Present deploys, absent stops, teardown removes configuration. | `present` |
| `paperclip_debug_mode` | bool | Non-sensitive diagnostics. | `false` |
| `paperclip_teardown_remove_data` | bool | Reserved compatibility flag; true is rejected. | `false` |
| `paperclip_teardown_remove_images` | bool | Explicitly request image removal. | `false` |
| `paperclip_image` | str | Immutable official image digest. | See defaults |
| `paperclip_ingress_image` | str | Immutable official Nginx image digest. | See defaults |
| `paperclip_pull_images` | bool | Pull the selected image. | `false` |
| `paperclip_restart_policy` | str | Container restart policy. | `unless-stopped` |
| `paperclip_base_dir` | path | Dedicated deployment path. | `/opt/paperclip` |
| `paperclip_auth_secret` | str | Initial authentication secret, generated when empty. | `""` |
| `paperclip_tool_signing_secret` | str | Independent initial signing secret, generated when empty. | `""` |
| `paperclip_bind_ip` | str | Host loopback binding. | `127.0.0.1` |
| `paperclip_external_port` | int | Host port. | `3100` |
| `paperclip_server_names` | list | Names a TLS proxy passes to the front; the front proxy tells the app the request came by https. See below. | `[]` |
| `paperclip_public_url` | str | Canonical browser origin. | `http://localhost:3100` |
| `paperclip_allowed_hostnames` | list | Additional accepted hostnames. | `[]` |
| `paperclip_shared_network` | str | Optional existing trusted proxy network. | `""` |
| `paperclip_replace_existing_approved` | bool | Set an installation without this role's mark aside, whole, and make a new one from nothing. false: a changed one is named and the run stops. | `false` |
| `paperclip_replace_units` | list | Systemd units of the old installation that are stopped and set aside with it. | `[]` |
| `paperclip_replace_folders` | list | Further folders of the old installation that are set aside with it. | `[]` |
| `paperclip_ingress_extra_networks` | list | Networks besides the project's own two that the front may be in, such as a TLS proxy's. | `[]` |
| `paperclip_model_socket_dir` | str | Folder below /run with the model gateway's gateway.sock; a proxy in Paperclip's network then answers for it. Empty: none. | `""` |
| `paperclip_model_port` | int | Loopback port of that proxy inside Paperclip's network. | `3188` |
| `paperclip_cluster_socket_dir` | str | Workers in Kubernetes: folder below /run with cluster.sock, a socket that leads to the cluster's API; the provider is then mounted at /plugins. Empty: none. | `""` |
| `paperclip_cluster_port` | int | Loopback port of the cluster inside Paperclip's network. | `6443` |
| `paperclip_owner_email` | str | Address of the owner's account, which becomes the first administrator. Empty: done in the browser. | `""` |
| `paperclip_owner_name` | str | Name shown for the owner; empty takes the address. | `""` |
| `paperclip_owner_password` | str | Password of the owner's account, at least 12 characters, from a vault. | `""` |
| `paperclip_company_name` | str | Company that is made when it is not there yet. | `""` |
| `paperclip_memory_limit` | str | Container memory ceiling. | `4g` |
| `paperclip_cpu_limit` | str | Container CPU ceiling. | `2.0` |
| `paperclip_pids_limit` | int | Container process ceiling. | `512` |
| `paperclip_backup_dir` | path | Folder of the backups, root only. | `/var/backups/cookscodeinc-paperclip` |
| `paperclip_backup_mount_point` | str | Mount point of the backup disk; empty turns the check off. | `""` |
| `paperclip_backup_min_free_gib` | int | GiB that must stay free on the backup disk. | `20` |
| `paperclip_backup_longest_stop_minutes` | int | Longest time a backup may keep Paperclip stopped. | `30` |
| `paperclip_backup_accepted_links` | list | Links out of the backup that are accepted as a gap (full paths). | `[]` |

## Daily backup

Off by default (`paperclip_backup_state`). `tasks_from: backup` installs it, `tasks_from: backup_accept` proves it, and
[docs/backup.md](docs/backup.md) says what is in it, what is not, and how to restore. It needs
`cookscodeinc.utils.container_app_backup` with PostgreSQL data folders.

`tasks_from: restore` puts a backup back: `paperclip_restore_backup` names it, a folder's name in
`paperclip_backup_dir`. `paperclip_secrets_master_key` is the key stored secrets are encrypted with; it is not in the
backup, so keep it in a vault.

## Security and lifecycle

Use a dedicated Docker host and the existing shared container-engine role.
The application starts with a non-root UID and no Linux capabilities.
The default deployment keeps Paperclip on an internal bridge with no
published application ports. A dedicated non-root Nginx ingress publishes
only the loopback port and forwards to the fixed Paperclip service over
the internal bridge. The ingress has a separate bridge for publication,
a read-only root filesystem and no credentials or host sockets. Docker
does not reliably publish ports from an internal-only network. The role
now verifies HTTP health through the actual published endpoint. No host
home, agent SSH keys or provider credentials are mounted. An explicitly
configured external proxy network changes network reachability; review its
membership and network policy before connecting it. Use HTTPS at the proxy, and specify
its canonical origin and accepted hostnames. Claim the initial administrator
through the trusted browser flow; do not expose an unclaimed instance.

Do not configure local execution adapters or import agents until the
external controller has passed its own acceptance tests. This role does not
disable every built-in execution feature or constitute an agent sandbox.
The upstream image contains local coding tools. No agent credentials,
workspaces or hypervisor access are provisioned by the role.

The database, uploads and instance data live under the dedicated data path.
The root-owned secret file stores independent authentication and signing
keys. Back up both with consistent application state; restore matching
secrets before reusing existing data. Existing secret mismatches are
rejected; normal redeployment does not rotate keys. Absent stops the
application, and teardown retains data and authentication secrets. The
legacy data removal flag is rejected before any lifecycle action. Retire
persistent state only through a separately reviewed procedure with verified
ownership and a tested backup (docs/backup.md). Do not use teardown to repair a failed startup.
Inspect the application and healthcheck logs first.

Existing deployments can rerun the role with the same base path and secrets
to add the ingress; the application container is recreated without removing
its persistent data. Do not attach a worker or an untrusted network.

The default management ingress has passed live startup and a state-preserving
migration test on a supported Docker host. Repeat the acceptance checks on
your own deployment. Administrator authentication, backup restoration,
restart behavior, optional external proxy access and worker isolation require
separate acceptance.
The role does not deploy workers or the optional virtual offices.

![Private management architecture](docs/architecture.svg)


## Behind a TLS proxy by name

The role's own front stays on this host's loopback address. To open Paperclip by a name, a TLS proxy on the same host
reaches the front over a container network and passes the name on. List the name, and the front proxy tells the app
the request came by https:

```yaml
paperclip_server_names:
  - "paperclip.example.com"
```

Empty (the default) changes nothing.
