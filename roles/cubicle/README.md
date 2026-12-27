# Cubicle virtual office

Private status-only view of a trusted controller, using the static MIT-licensed
Cubicle 0.38.2 UI and themes from the exact SHA-256-pinned npm distribution.
The role does not install or execute the upstream Node.js server, CLI,
dispatch, update, GitHub, Telegram or Paperclip plugin code. The retained
upstream license is available at `/LICENSE`. The collection's renderer and
role are AGPL-3.0-or-later.

## Role Variables

| Variable | Default | Description |
| --- | --- | --- |
| `cubicle_container_engine` | `docker` | Container engine. |
| `cubicle_state` | `present` | Present, absent, or teardown. |
| `cubicle_debug_mode` | `false` | Non-sensitive diagnostics. |
| `cubicle_deploy_approved` | `false` | Explicit lifecycle approval; check mode never deploys. |
| `cubicle_replace_existing_approved` | `false` | Replace a Cubicle without this role's mark. See below. |
| `cubicle_base_dir` | `/opt/cubicle` | Dedicated root-owned deployment path. |
| `cubicle_external_port` | `3200` | Loopback-only host publication. |
| `cubicle_ingress_extra_networks` | `[]` | Networks besides the project's own two that acceptance lets the ingress be in, such as a TLS proxy's. |
| `cubicle_server_names` | `[]` | Names a TLS proxy passes to the front; the office server answers for them. See below. |
| `cubicle_image` | Pinned Python digest | Reviewed runtime. |
| `cubicle_ingress_image` | Pinned Nginx digest | Private ingress. |
| `cubicle_company` | `Agent office` | Approved display alias. |
| `cubicle_agents` | `{}` | Public IDs mapped to name and role. |
| `cubicle_pull_images` | `false` | Explicit image pull. |
| `cubicle_acceptance_approved` | `false` | Explicit read-only deployed office acceptance. |
| `cubicle_status_relay_approved` | `false` | Explicit independent relay lifecycle approval. |
| `cubicle_status_relay_state` | `absent` | Start or stop the optional host relay. |
| `cubicle_status_relay_source` | `""` | Existing private controller export directory under the source root. |
| `cubicle_status_relay_source_root` | `/var/lib` | The export directory has to be below this one. |
| `cubicle_status_relay_registry` | `false` | The source writes `registry.json` too and the relay copies it. |
| `cubicle_status_relay_uid` | `0` | Verified non-root controller UID. |

## Configuration

Set the following example variables in private inventory, then include
`cookscodeinc.docker.cubicle` on a Docker Engine 28 or newer host:

```yaml
cubicle_deploy_approved: true
cubicle_company: "Example office"
cubicle_agents:
  engineer:
    name: "Engineer"
    role: "engineering"
```

Open `http://localhost:3200`. The separate internal office service is
non-root, read-only, unprivileged and has no host sockets, worker mounts,
credentials or external network attachment. The Nginx ingress is published
only on IPv4 loopback. It is not a public authenticated service; do not expose
it through another proxy.

A trusted host-side controller may atomically replace
`/opt/cubicle/status/observations.json` (root-owned, mode 0644) using approved
public agent IDs, a Unix epoch seconds `observed_at` and a state such as
`queued`, `running`, `succeeded`, `failed` or `offline`. The renderer
does not read tasks, prompts, paths, repository data or secrets. Unknown,
missing, stale (more than 30 seconds), future, or invalid observations
are shown as paused. The registry is the only source of names and roles.
The optional relay below transfers only reviewed controller observations;
the role does not invent a running agent. Do not give worker processes access to the status
directory. Browser settings may remain local to the browser; no server
mutation endpoints exist. Runtime containers are not granted worker access.
Stop or teardown requires explicit approval and retains the downloaded
assets and status directory.


The Paperclip controller acceptance component includes a matching
status publisher for explicitly labeled synthetic probes. Its local
integration tests verify fresh and stale observations against this
renderer. It does not yet publish to the deployed root-owned office
status directory or report real worker activity.


## Deployed office acceptance

After deployment, run the independent read-only acceptance playbook
against the same dedicated host inventory and the same role settings:

```bash
ansible-playbook -i office-inventory.yml cookscodeinc.docker.cubicle_acceptance \
  -e '{"cubicle_acceptance_approved":true}'
```

The inventory must identify the intended host in the `docker_cubicle_servers`
group. The check inspects both running Compose containers and their
networks, verifying loopback publication, pinned image references,
read-only bind mounts, unprivileged users, capabilities, resource limits
and exact network peers. It checks the feed and verifies that a non-read
method is rejected, without writing status files or changing the stack.
The inspector suppresses raw container metadata. Run with the same
trusted local Docker context and role configuration used for deployment.
This acceptance does not prove immunity to runtime exploits or verify
the publisher of a real worker's status. Synthetic tests are not
evidence that the deployed stack has passed.


## Optional host status relay

The separate opt-in playbook installs a root-owned data-only relay and a
confined systemd service/timer on an existing accepted office host. It
does not change the Docker stack, open ports, create worker accounts or
enable inference. The operator must first verify the trusted controller
identity and its private export directory on the same host. The source
directory must be mode 0700, owned by the specified non-root UID, and
contain at most one expected observations file (mode 0600, regular,
single-link). Use the controller's actual host-visible path, not a
container-only path. The controller must atomically export only committed
job states; a shared worker UID is not an independent trust boundary.

Example private inventory variables for an existing controller:

```yaml
cubicle_status_relay_approved: false
cubicle_status_relay_state: "present"
cubicle_status_relay_source: "/var/lib/controller/office-export"
cubicle_status_relay_uid: 1001
```

Replace the source and UID with the verified values. Run the standalone
playbook against the dedicated office inventory. Review the target and
syntax first, then explicitly approve deployment:

```bash
ansible-playbook -i office-inventory.yml cookscodeinc.docker.cubicle_status_relay \
    --list-hosts
ansible-playbook -i office-inventory.yml cookscodeinc.docker.cubicle_status_relay \
    --syntax-check
ansible-playbook -i office-inventory.yml cookscodeinc.docker.cubicle_status_relay \
    -e '{"cubicle_status_relay_approved":true}'
```

The timer reads only observations.json from the approved directory and
publishes only registered IDs with state and original timestamp. The
destination remains root-owned. Symlinks, unexpected file ownership or
permissions, duplicate keys, oversize data, unknown identities and invalid
states or clocks are rejected. Malformed or missing source data clears
the view, and observations older than 30 seconds expire without being
renewed. An unchanged snapshot is not rewritten. The relay never runs
source-side code or passes task details, secrets or arbitrary worker
messages to the office. It trusts the approved controller as publisher;
it does not itself verify worker identity, actual model execution or
completion evidence.

Verify the timer and local feed:

```bash
systemctl is-active cookscodeinc-cubicle-status-relay.timer
sudo systemctl status cookscodeinc-cubicle-status-relay.service --no-pager
curl --noproxy '*' --fail --silent --show-error --max-time 5 \
    http://127.0.0.1:3200/api/feed/0
```

Use the configured port if different. A paused office is correct when the
controller is idle or has no fresh observations. Test live transitions
only with accepted jobs; do not fabricate running states. Service/timer
runtime acceptance on the actual host is required in addition to local
unit tests.

To stop the relay independently, use the same playbook with:

```bash
ansible-playbook -i office-inventory.yml cookscodeinc.docker.cubicle_status_relay \
    -e '{"cubicle_status_relay_approved":true,"cubicle_status_relay_state":"absent"}'
```

This disables the timer and stops the service without removing assets,
status files or controller data. Existing observations expire within
30 seconds. Stop the separate relay before stopping or retiring the office.
Do not relax ownership or systemd restrictions to troubleshoot the feed.

## Manual roster setup and recovery

1. Reserve the dedicated local office port and deployment directory. Confirm
   the reviewed Docker and Ansible prerequisites, exact collection artifacts
   and dependency closure. Keep the office on loopback.
2. Choose public display aliases and map them to the supported roles
   (`engineering`, `security`, `operations`) in private inventory. The
   registry contains names and roles only; never include credentials, task
   prompts, repository paths or provider keys. These aliases are not worker
   accounts or execution permissions.
3. Verify the dedicated inventory and playbook with syntax and host-list
   checks. Enable lifecycle and independent runtime acceptance only after
   approving the intended local deployment. A run that changes nothing leaves
   the office containers alone; a changed setting makes them new. Missing pinned
   assets or images are retrieved.
4. Open the configured loopback origin in a browser and inspect the local
   status feed. For the default port:

```bash
curl --noproxy '*' --fail --silent --show-error --max-time 5 \
    http://127.0.0.1:3200/api/feed/0
```

Compare the returned registry with the intended inventory. Missing or stale
observations must remain paused. A roster deployment is not worker enrollment,
and a static status display does not start any model or controller job.

If acceptance fails, inspect the precise failure before rerunning. Do not
expose the office, disable isolation checks, or change the root-owned status
directory to worker-writable. To revert a roster-only update, apply the previous
reviewed inventory using the same role. Preserve the existing assets and
status directory; teardown is not a routine troubleshooting action.

## The office shows a real Paperclip

```yaml
cubicle_paperclip_approved: true
cubicle_paperclip_state: "present"
cubicle_paperclip_owner_email: "owner@example.com"
cubicle_paperclip_owner_password: "{{ vault_paperclip_owner_password }}"
```

The role makes a Paperclip account with "viewer" membership (Paperclip lets a viewer read and not write): the owner
account invites it and approves it, and Paperclip's sign-up has to allow making it the first time. Its password and
key are generated on the server, root 0600. A timer runs the reader as `cubicle-reader`, an account without a login,
which writes only names, departments and states; the status relay copies them into the office. The seats are
Paperclip's agents, so `cubicle_agents` is not shown while this is on; with no agent the office says "No agents yet.".

| Paperclip | Office |
| --- | --- |
| a run queued, running, succeeded, failed, timed out, cancelled | waiting, running, idle, error, error, paused |
| agent paused | paused |
| agent waiting for approval | waiting |

When Paperclip cannot be read, the line with the company's name says so ("Paperclip cannot be reached", "Paperclip
refused the key") and every seat is paused: an old state is never shown as new. If the reader stops, the states run
out after 30 seconds. The viewer account can read more in Paperclip than the office shows.

`cubicle_paperclip_state: "absent"` (approved still true) revokes the key, ends the account's membership and removes
the timer and the secrets; the account itself stays in Paperclip without any company. Stopping the office
(`cubicle_state: absent`) does the same. If Paperclip does not answer then, the reader and its key go and a later run
ends the membership.

| Variable | Default | Description |
| --- | --- | --- |
| `cubicle_paperclip_approved` | `false` | Approve filling the office from a Paperclip. |
| `cubicle_paperclip_state` | `absent` | `present` or `absent`. |
| `cubicle_paperclip_url` | `http://localhost:3100` | Paperclip as this host reaches it. |
| `cubicle_paperclip_owner_email` | `""` | Owner who invites and approves the viewer. |
| `cubicle_paperclip_owner_password` | `""` | Used by Ansible only, not stored. |
| `cubicle_paperclip_reader_email` | `cubicle-reader@example.com` | The viewer account. |
| `cubicle_paperclip_company` | `""` | One company to show; empty: all. |

## A Cubicle that is here already

The role marks the folder it makes (`.cookscodeinc-cubicle`). Before `present` changes anything it looks for a
Cubicle without that mark: the folder `cubicle_base_dir`, containers of the project `cookscodeinc-cubicle`, and
any other container that holds `cubicle_external_port`. It names what it found and stops, with nothing changed.
With `cubicle_replace_existing_approved: true` it instead switches off an installed status relay, stops those
containers, renames the folder to `cubicle_base_dir.replaced-DATE` (root only) and makes a new office. Nothing of
the old data is removed. The project's own old containers are removed (they hold no data). Containers of another
project are stopped and kept, with their restart switched off; their folders and volumes stay where they are and
are named. A program that is no container and holds the port is never touched: the run stops and says so.
An office made by an earlier version of this role has no mark and is replaced once.

## Behind a TLS proxy by name

The role's own front stays on this host's loopback address. To open Cubicle by a name, a TLS proxy on the same host
reaches the front over a container network and passes the name on. List the name, and the office server answers for
them:

```yaml
cubicle_server_names:
  - "cubicle.example.com"
```

Empty (the default) changes nothing.
