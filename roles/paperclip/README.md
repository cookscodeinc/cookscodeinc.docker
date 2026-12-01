# Paperclip

Private, authenticated Paperclip management interface for a controller-managed
agent fleet. The official release image is pinned by immutable digest
(version 2026.1117.0). The role uses the shared container engine and preserves
the embedded database and two independent application secrets.

## Role Variables

| Variable | Type | Description | Default |
| --- | --- | --- | --- |
| `paperclip_container_engine` | str | Supported engine. | `docker` |
| `paperclip_state` | str | Present deploys, absent stops, teardown removes configuration. | `present` |
| `paperclip_debug_mode` | bool | Non-sensitive diagnostics. | `false` |
| `paperclip_teardown_remove_data` | bool | Explicitly remove persistent data and secrets. | `false` |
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
| `paperclip_public_url` | str | Canonical browser origin. | `http://localhost:3100` |
| `paperclip_allowed_hostnames` | list | Additional accepted hostnames. | `[]` |
| `paperclip_shared_network` | str | Optional existing trusted proxy network. | `""` |
| `paperclip_memory_limit` | str | Container memory ceiling. | `4g` |
| `paperclip_cpu_limit` | str | Container CPU ceiling. | `2.0` |
| `paperclip_pids_limit` | int | Container process ceiling. | `512` |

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
home, agent SSH keys or provider credentials are mounted. An explicitly configured external
proxy network changes network reachability; review its membership and
network policy before connecting it. Use HTTPS at the proxy, and specify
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
application, teardown retains data by default. Only explicit destructive
teardown removes persistent state. Do not use teardown to repair a failed
startup. Inspect the application and healthcheck logs first.

Existing deployments can rerun the role with the same base path and secrets
to add the ingress; the application container is recreated without removing
its persistent data. Do not attach a worker or an untrusted network.

Source-level image metadata, entrypoint and configuration were reviewed
against the upstream release. Live container startup, authentication,
restart, proxy access and recovery remain runtime acceptance gates.
The role does not deploy the VM controller or the optional virtual offices.

![Private management architecture](docs/architecture.svg)
