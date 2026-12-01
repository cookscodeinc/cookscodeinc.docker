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
| `cubicle_base_dir` | `/opt/cubicle` | Dedicated root-owned deployment path. |
| `cubicle_external_port` | `3200` | Loopback-only host publication. |
| `cubicle_image` | Pinned Python digest | Reviewed runtime. |
| `cubicle_ingress_image` | Pinned Nginx digest | Private ingress. |
| `cubicle_company` | `Agent office` | Approved display alias. |
| `cubicle_agents` | `{}` | Public IDs mapped to name and role. |
| `cubicle_pull_images` | `false` | Explicit image pull. |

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
Actual controller publication is a separate integration; the role does not
invent a running agent. Do not give worker processes access to the status
directory. Browser settings may remain local to the browser; no server
mutation endpoints exist. Runtime containers are not granted worker access.
Stop or teardown requires explicit approval and retains the downloaded
assets and status directory.


The Paperclip controller acceptance component includes a matching
status publisher for explicitly labeled synthetic probes. Its local
integration tests verify fresh and stale observations against this
renderer. It does not yet publish to the deployed root-owned office
status directory or report real worker activity.
