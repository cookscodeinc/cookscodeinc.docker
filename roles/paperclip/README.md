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

## First administrator and application configuration

The Ansible role deploys the infrastructure, initializes stable application
secrets and checks the health endpoint. It does not create user accounts,
companies, API keys, agents or execution integrations.

For the default authenticated private deployment, open
`http://localhost:3100` in a browser on the target host, sign in or create
an account, and choose **Claim this instance**. Verify authenticated access
and denial of protected data to a signed-out browser. Do not expose the
unclaimed instance to other users. Use the configured canonical origin;
if the host is remote, use a separately authorized private access path.

The pinned upstream release also documents a command-line bootstrap invite
flow. See its [Docker deployment instructions](https://github.com/paperclipai/paperclip/blob/v2026.1117.0/doc/DOCKER.md#authenticated-compose-single-public-url).
That flow creates an administrator invitation, not an already authenticated
operator session. The collection does not implement or verify unattended
account provisioning. Treat invite URLs, session cookies and API keys as
credentials; do not log them or commit them to source control.

After claiming the instance, configure application settings through its UI.
A separate authenticated API reconciliation workflow is a future integration,
not part of this role. Do not enable local execution adapters, connect worker
tools, or import agent definitions before accepting the external controller
and its worker isolation.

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
| `paperclip_server_names` | list | `[]` | Names a TLS proxy passes to the front; the front proxy tells the app the request came by https. See below. |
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
ownership and a tested backup. Do not use teardown to repair a failed startup.
Inspect the application and healthcheck logs first.

Existing deployments can rerun the role with the same base path and secrets
to add the ingress; the application container is recreated without removing
its persistent data. Do not attach a worker or an untrusted network.

The default management ingress has passed live startup and a state-preserving
migration test on a supported Docker host. Repeat the acceptance checks on
your own deployment. Administrator authentication, backup restoration,
restart behavior, optional external proxy access and worker isolation require
separate acceptance.
The role does not deploy the VM controller or the optional virtual offices.

![Private management architecture](docs/architecture.svg)


## Controller acceptance

The packaged Python 3.11 controller component implements registered
agent scope, authenticated local probes, durable run transitions,
immutable terminal results, duplicate handling and restart recovery.
The independent acceptance playbook uses private temporary SQLite
state and an ephemeral test token without opening a network listener
or connecting to Paperclip:

```bash
ansible-playbook cookscodeinc.docker.paperclip_controller_acceptance \
  -e '{"paperclip_controller_acceptance_approved":true}'
```

Run as an unprivileged local controller user. Approval defaults to false;
check mode also skips the acceptance. No real database, VM, worker,
provider credentials or application deployment is touched. The separate
HTTP service module has loopback-only probe integration tests in CI.
It is a development component, not a production worker adapter.
Do not expose it through a proxy or configure real assignments against
it. The fixed integrity probe checks the controller's own SQLite state,
not successful completion of a worker task. The worker executor,
per-worker authorization and actual Paperclip adapter acceptance remain
required before integration with the deployed service.


### Controller probe status publication

The local acceptance playbook also verifies the packaged office-status
publisher. It writes only explicitly mapped `probe-` aliases, committed
probe states and observation timestamps using atomic replacement and
an exclusive publisher lock. Replaying a terminal result does not renew
its display freshness, and starting a new publisher clears its old
observations. The output includes no private agent or project identifiers,
run identifiers, task data or evidence digests. The tests exercise the
same feed transformation as the Cubicle renderer.

This is a local integration test, not a deployed worker status feed.
The publisher requires a dedicated directory owned by the trusted
controller user. Do not run the controller as root, change the deployed
Cubicle status directory ownership, or grant a worker write access.
Production publication across those separate trust boundaries requires
a separately reviewed deployment integration.

## Behind a TLS proxy by name

The role's own front stays on this host's loopback address. To open Paperclip by a name, a TLS proxy on the same host
reaches the front over a container network and passes the name on. List the name, and the front proxy tells the app
the request came by https:

```yaml
paperclip_server_names:
  - "paperclip.example.com"
```

Empty (the default) changes nothing.
