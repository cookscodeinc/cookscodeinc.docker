# FreeLLMAPI

[FreeLLMAPI](https://github.com/tashfeenahmed/freellmapi) is a single-user
OpenAI-compatible gateway and dashboard for routing requests across local and
hosted model providers. The `cookscodeinc.docker.freellmapi` role deploys its
official container through the collection's established
`cookscodeinc.utils.container_engine` lifecycle integration.

FreeLLMAPI is intentionally a separate role from `ollama`. It owns a dashboard,
unified client keys, encrypted provider credentials, a SQLite database, and a
stable encryption key. Ollama is only one optional upstream provider, so either
service can be installed, upgraded, stopped, or torn down independently.

## Requirements

- Docker Engine and Docker Compose v2 on the target host.
- The `cookscodeinc.utils.container_engine` role and `community.docker` collection.
- Network access to GHCR for the pinned image on first deployment.
- Network access from FreeLLMAPI to the selected model providers.

The role does not install or reconfigure Docker.

## Security model

The default publication is `127.0.0.1:3001` because upstream describes
FreeLLMAPI as a single-user service. The dashboard stores provider credentials
encrypted at rest with AES-256-GCM, but the running gateway necessarily
decrypts those credentials in memory and sends requests to the configured
providers. Docker administrators can also inspect container configuration and
processes. Do not treat the gateway as a multi-tenant security boundary.

On first deployment, `freellmapi_encryption_key` may contain a Vault-managed
64-character hexadecimal key. When it is empty, the role securely generates a
key and stores it in the root-owned `/opt/freellmapi/.env` file with mode
`0600`. The key is never rotated automatically. If a supplied key later differs
from the persistent value, the role fails instead of making stored provider
credentials unreadable.

Back up both `/opt/freellmapi/data` and `/opt/freellmapi/.env`. Losing or
changing the encryption key prevents recovery of encrypted provider keys. A
separate encrypted database backup can be configured with either
`freellmapi_db_backup_path` or `freellmapi_db_backup_url`.

Remote publication exposes both the dashboard and API. If
`freellmapi_bind_ip` is changed from loopback, use only a trusted private
network or an authenticated TLS reverse proxy. While no account exists,
creating the first account remotely also requires the one-time setup code
printed in the container logs.

The role does not deploy upstream's optional Watchtower service. That service
requires the root-equivalent Docker socket; image upgrades remain explicit and
Ansible-managed through `freellmapi_image`.

## Data lifecycle

- `present`: create private persistent storage and an encryption key, render
  Compose configuration, and deploy the gateway.
- `absent`: stop and remove the container while preserving configuration,
  SQLite data, encryption key, and image.
- `teardown`: stop the stack and remove the Compose file while preserving the
  database and encryption key by default.
- `freellmapi_teardown_remove_images: true`: explicitly ask the shared engine
  role to remove the stack image during teardown.
- `freellmapi_teardown_remove_data: true`: permanently remove the entire
  `freellmapi_base_dir`, including the database, encryption key, unified keys,
  provider credentials, settings, analytics, and local backups.

Back up the persistent data and encryption key before enabling destructive
teardown.

External shared Docker networks are not owned or removed by this role.

## Role Variables

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| `freellmapi_container_engine` | str | Container engine. Choice: `docker`. | `docker` |
| `freellmapi_state` | str | Lifecycle. Choices: `present`, `absent`, `teardown`. | `present` |
| `freellmapi_debug_mode` | bool | Display additional non-sensitive diagnostics. | `false` |
| `freellmapi_teardown_remove_data` | bool | Permanently delete the database, key, and state. | `false` |
| `freellmapi_teardown_remove_images` | bool | Remove the image during teardown. | `false` |
| `freellmapi_image` | str | Version-pinned official image. | `ghcr.io/tashfeenahmed/freellmapi:v0.16.42` |
| `freellmapi_container_name` | str | Gateway container name. | `freellmapi` |
| `freellmapi_pull_policy` | str | Compose pull policy. Choices: `always`, `missing`, `never`. | `missing` |
| `freellmapi_pull_images` | bool | Force image pulls through the shared engine role. | `false` |
| `freellmapi_restart_policy` | str | Restart policy; standard Compose choices. | `unless-stopped` |
| `freellmapi_base_dir` | path | Compose, secret, and persistent data root. | `/opt/freellmapi` |
| `freellmapi_container_uid` | int | Persistent data owner UID for the official image. | `1000` |
| `freellmapi_container_gid` | int | Persistent data owner GID for the official image. | `1000` |
| `freellmapi_encryption_key` | str | Initial Vault-managed 64-character hex key; empty generates one. | `` |
| `freellmapi_admin_email` | str | E-mail of the single account. | `""` |
| `freellmapi_admin_password` | str | Its password itself (not a hash), from a vault; without both nothing is managed. | `""` |
| `freellmapi_provider_keys` | list | Provider keys, see "Managed by Ansible". | `[]` |
| `freellmapi_model_chains` | list | Model chains, see "Managed by Ansible". | `[]` |
| `freellmapi_client_profiles` | list | Client profile names. | `[]` |
| `freellmapi_unified_api_key` | str | Compared with FreeLLMAPI's own unified key. | `""` |
| `freellmapi_bind_ip` | str | Published host address; loopback is strongly recommended. | `127.0.0.1` |
| `freellmapi_external_port` | int | Published host port. | `3001` |
| `freellmapi_internal_port` | int | Application port inside the container. | `3001` |
| `freellmapi_shared_network` | str | Optional existing Docker network for private service connections. | `""` |
| `freellmapi_agent_network` | str | Optional existing dedicated network for trusted AI agents. | `""` |
| `freellmapi_proxy_rate_limit_rpm` | int | Per-IP proxy requests per minute; zero disables. | `120` |
| `freellmapi_admin_rate_limit_rpm` | int | Per-IP dashboard requests per minute; zero disables. | `600` |
| `freellmapi_stream_keepalive_ms` | int | SSE heartbeat interval; zero disables, otherwise minimum `1000`. | `0` |
| `freellmapi_request_analytics_retention_days` | int | Analytics retention days; zero removes age limit. | `90` |
| `freellmapi_request_analytics_max_rows` | int | Analytics row limit; zero removes row limit. | `100000` |
| `freellmapi_db_backup_path` | str | Encrypted backup below `/app/server/data`; exclusive with URL. | `` |
| `freellmapi_db_backup_url` | str | HTTP(S) encrypted backup endpoint; exclusive with path. | `` |
| `freellmapi_db_backup_token` | str | Optional Vault-managed bearer token for the backup URL. | `` |
| `freellmapi_db_backup_key` | str | Optional separate Vault-managed 64-character backup key. | `` |
| `freellmapi_db_backup_interval_ms` | int | Milliseconds between encrypted backups. | `300000` |
| `freellmapi_extra_environment` | dict | Extra string environment values; managed keys are rejected. | `{}` |
| `freellmapi_memory_limit` | str | Container memory limit. | `2g` |
| `freellmapi_cpu_limit` | str | Container CPU limit. | `2.0` |
| `freellmapi_pids_limit` | int | Maximum container process count. | `256` |
| `freellmapi_stop_grace_period` | str | Graceful shutdown period. | `30s` |

When changing `freellmapi_image`, verify the image's runtime UID/GID and update
`freellmapi_container_uid` and `freellmapi_container_gid` together.

## Managed by Ansible

```yaml
freellmapi_admin_email: "owner@example.com"
freellmapi_admin_password: "{{ vault_freellmapi_admin_password }}"
freellmapi_provider_keys:
  - {platform: "groq", label: "vault", key: "{{ vault_freellmapi_groq | default('') }}"}
  - platform: "cloudflare"
    label: "vault"
    key: "{{ vault_freellmapi_cloudflare | default('') }}"
    account_id: "0123456789abcdef0123456789abcdef"
  - {platform: "cohere", label: "vault", state: "absent"}
freellmapi_model_chains:
  - {name: "strong", sizes: ["Frontier", "Large"], strategy: "smartest"}
freellmapi_client_profiles: ["controller"]
```

With `freellmapi_state: present` the role talks to FreeLLMAPI's own API after the deployment (never in check mode).

- **Account:** the settings win, also over a password changed by hand on FreeLLMAPI's page. A new FreeLLMAPI gets
  the account (the one-time setup code is read from the container log). An existing one is signed in to once; when that
  is refused, FreeLLMAPI's own password reset (its code read from the log) sets the password of the settings, and the
  address too when it differs. A locked sign-in (five wrong tries) stops the run.
- **The password itself** goes into `freellmapi_admin_password`, from a vault, never a hash of it: FreeLLMAPI makes its
  own hash. It needs 8 characters or more.
- **Provider keys:** an entry is known by platform and label. A missing one is added, a changed value replaces the
  old one (FreeLLMAPI then enables that key again), `state: absent` removes it. A key typed in by hand with the same
  value is taken over and gets the label. Keys that no entry names are left alone and counted in the output. An empty
  value is skipped.
- **Model chains:** a client that asks for the model `auto` or `auto:smart` can get any model that is switched on, also a
  small one when the others are at their limits. `auto:NAME` keeps to one chain and answers with an error when none of
  its models has room. An entry names the classes (`sizes`: Frontier, Large, Medium, Small, as FreeLLMAPI rates its
  models) and the order (`strategy`). Each run fills the chain with the models of these classes that are switched on and
  can use tools; the settings win over changes by hand. For each request FreeLLMAPI itself leaves out a model without a
  key, at its limits, or too small for the request. When no provider with a key has such a model, the run stops and says
  so. Chains that no entry names are left alone.
- **Client profiles:** FreeLLMAPI shows a profile's key once. The role stores it in
  `/opt/freellmapi/client-keys/NAME.key` (root, 0600). A profile whose key this host does not have stops the run:
  remove it in FreeLLMAPI (Keys, Client Profiles) and run again. Unlisted profiles are left alone.
- **Unified key:** FreeLLMAPI makes it itself; the run says when it differs from `freellmapi_unified_api_key`.

No value is printed; the output names platforms, labels and counts.

## Example playbook

```yaml
---
- name: Deploy FreeLLMAPI
  hosts: "freellmapi_hosts"
  become: true
  roles:
    - role: "cookscodeinc.docker.freellmapi"
      vars:
        freellmapi_state: "present"
        freellmapi_encryption_key: "{{ vault_freellmapi_encryption_key }}"
```

Generate a suitable Vault value with `openssl rand -hex 32`. It is an
infrastructure encryption key rather than a password you type regularly.

For an encrypted local database backup stored with the main data:

```yaml
freellmapi_db_backup_path: "/app/server/data/freellmapi.db.backup"
freellmapi_db_backup_key: "{{ vault_freellmapi_db_backup_key }}"
```

## Shared Docker networking

The gateway can optionally join two existing external Docker networks.

Use `freellmapi_shared_network` for reverse proxy or other trusted service
connections.

Use `freellmapi_agent_network` for a separate network dedicated to trusted
AI agents.

```yaml
freellmapi_shared_network: "shared_proxy"
freellmapi_agent_network: "desktop_commander_ai"
```

Each configured external network must exist before deployment.

When both network variables reference the same network, the Compose
template attaches the network only once. Use distinct network names to
maintain the intended separation between agents and proxy services.

The default private Compose network remains attached for upstream provider
connectivity.

Joining a shared network does not change the host's published interface or
port.

## Desktop Commander integration

Configure Desktop Commander to create the dedicated agent network:

```yaml
desktop_commander_shared_network: "desktop_commander_ai"
```

Deploy Desktop Commander before FreeLLMAPI.

Configure FreeLLMAPI to join the same network:

```yaml
freellmapi_agent_network: "desktop_commander_ai"
```

Desktop Commander can then reach the gateway at:

```text
http://freellmapi:3001/v1
```

The internal container port is used instead of the published host port.

Verify connectivity from the Desktop Commander development container:

```bash
sudo docker exec desktop-commander \
    curl --fail --silent http://freellmapi:3001/api/ping
```

The shared network provides connectivity to the application, including its
dashboard. Application authentication is still required for protected
endpoints.

Do not grant agents access to the FreeLLMAPI encryption key, database, or
provider credentials.

For reviewed controller requests, use a dedicated client-profile key as
described below, not the unified key. Administrative operations require the
application's appropriate administrative credentials.

## Ollama integration

The Compose stack maps `host.docker.internal` to the Docker host gateway on
Linux. In the FreeLLMAPI dashboard, add a custom provider with:

- Label: `Ollama`
- Base URL: `http://host.docker.internal:11434/v1`
- Models: the Ollama models available on the host

Ollama must publish its OpenAI-compatible endpoint on an address reachable
from Docker containers. Keep Ollama and FreeLLMAPI in separate roles even when
they run on the same host.

## Client configuration and verification

The account and the provider keys come from the settings above ("Managed by Ansible"). The unified `freellmapi-...`
key is on the dashboard's Keys page. OpenAI-compatible clients use `http://127.0.0.1:3001/v1` as the base URL.

Verify readiness locally:

```bash
curl --fail --silent http://127.0.0.1:3001/api/ping
sudo docker compose -f /opt/freellmapi/compose.yml ps
```

Upstream describes this project as personal experimentation and learning, not
production infrastructure. Each provider's own account, free-tier, licensing,
and acceptable-use terms still apply when FreeLLMAPI proxies requests.

## Helpful links

- [FreeLLMAPI repository](https://github.com/tashfeenahmed/freellmapi)
- [Docker deployment guide](https://github.com/tashfeenahmed/freellmapi/blob/main/docs/en/deployment/01-docker.md)
- [Installation and backup guide](https://github.com/tashfeenahmed/freellmapi/blob/main/docs/en/install/01-install.md)
- [Encryption keys](https://github.com/tashfeenahmed/freellmapi/blob/main/docs/en/env/02-security-and-keys.md)

## Author Information

Maintained as part of the core infrastructure and container management
ecosystem. Licensed under AGPL-3.0-or-later.

### Manual controller credential setup

The account, the provider keys and the client profile can be managed by the role (above). Obtaining provider
accounts and reviewing their billing stays with the operator. By hand:

1. Open the gateway's configured local dashboard and sign in. The default port is 3001.
2. Add API keys of each authorized provider. Review each account's billing settings, free allowance, usage limits and
   data-use terms. A payment method or enabled paid fallback requires separate review.
3. In the v0.16.42 dashboard, open **Keys**, expand **Client Profiles**, enter
   a unique controller name, leave the optional system prompt empty, enable
   the profile, and create it. Save the generated `sk-cp-` key when shown;
   the secret is displayed only once. If lost, rotate that profile rather
   than unrelated provider keys.
4. Store the dedicated key using the private inventory's Ansible Vault or
   equivalent secret-management workflow. For example, from the private
   inventory repository, use `ansible-vault edit group_vars/all/vault.yml`
   if that is its configured encrypted variables file. Map the secret to
   `agent_environment_gateway_client_key`. Never put the key on a command
   line, in a public inventory, or in logs.
5. Verify the exact collection archives and dependency closure. Review
   `--list-hosts` and `--syntax-check` before provisioning the dedicated
   existing account. The credential-only playbook is opt-in and does not
   deploy or restart services.

Example from a configured private inventory controller; replace the inventory
file and limit with the intended existing host:

```bash
ansible-playbook -i inventory.yml cookscodeinc.docker.freellmapi_agent_client_key \
    --limit controller.example --list-hosts
ansible-playbook -i inventory.yml cookscodeinc.docker.freellmapi_agent_client_key \
    --limit controller.example \
    -e '{"freellmapi_agent_client_key_approved":true}'
```

Use the inventory's normal Vault authentication. If the playbook rejects
directory ownership or permissions, inspect the reported metadata and resolve
only the identified issue; do not recursively change ownership, grant worker
access, or relax validation. The credential must be a regular owner-only file
(mode 0600) in the private controller environment. Verify metadata without
printing the secret. For key rotation, verify the replacement before revoking
the old key.

Client profiles do not provide independent provider allowlists or billing
limits in the pinned version. Provider-key monthly usage caps are not exact
spending limits. Keep the client credential with the trusted controller,
not with independent workers. Use reviewed provider-qualified selectors
rather than automatic, fusion, or bare unified-model routing for bounded
acceptance. Disable or exclude routes whose cost policy is not established.

### Agent model discovery

Run the collection playbook `cookscodeinc.docker.freellmapi_agent_discovery`
inside the existing unprivileged engineering agent environment on the private
gateway network. It defaults to no action. Set
`freellmapi_agent_discovery_approved: true` for read-only discovery.
It uses the existing dedicated client-profile key installed by the
`agent_environment` playbook at
`~/.config/cookscodeinc/agent-worker/freellmapi.key` (owner-only mode 0600).
For credential-only provisioning on an existing agent host, use
`cookscodeinc.docker.freellmapi_agent_client_key` with the same Vault variable
`agent_environment_gateway_client_key` and explicit
`freellmapi_agent_client_key_approved: true`. This playbook checks the
existing account and path metadata, writes the key as the agent user without
logging it, and does not redeploy any services. Review the client profile and
provider free-tier policy before installing the key.

Discovery does not deploy or restart services, accept a caller-defined endpoint,
follow redirects, use a proxy, read upstream provider credentials, or perform
inference. Discovery excludes automatic and fusion routing aliases. Ready
models do not establish a free-only billing policy or authorize an agent;
verify the provider account, route policy, quotas, and applicable data-use
terms before any inference.

### Synthetic gateway acceptance

The optional `cookscodeinc.docker.freellmapi_agent_acceptance` playbook
runs one fixed arithmetic task through a provider-qualified model selector.
Run only in the existing trusted, unprivileged controller environment,
as the account in `freellmapi_controller_account` (default `agent`),
not inside an independent worker. It never accepts arbitrary prompts,
executes model output, or authorizes unrestricted workers. It requires the
dedicated client-profile credential and a controller-owned review manifest
`~/.config/cookscodeinc/agent-worker/freellmapi-pilot-review.json` (mode 0600
in a mode 0700 directory). The operator must independently verify **all**
eligible upstream keys on the reviewed route are free-only, provider data
terms, and current gateway configuration before creating the manifest.
The fingerprint is an operator attestation, not live gateway inspection.
A review expires within one hour. Install the reviewed attestation via
`cookscodeinc.docker.freellmapi_agent_review`, with
`freellmapi_agent_review_approved: true`, the review mapping in
`freellmapi_agent_review`, and the reviewed configuration fingerprint.
The review playbook does not read the key, make inference calls, or reset
the request ledger. Review fields are `schema` (1),
`model` (provider:model), `route` (provider/model), `reviewed_at` and
`expires_at` (Unix seconds), `provider_policy_sha256`,
`gateway_configuration_sha256`, and three explicit booleans:
`all_reachable_routes_free_only`, `provider_data_use_approved`,
`synthetic_request_approved`.

Set `freellmapi_agent_acceptance_approved: true`, a unique
`freellmapi_agent_acceptance_run_id`, and the freshly reviewed
`freellmapi_agent_acceptance_configuration_sha256` to run the pilot.
Without approval or in check mode it does nothing. The pilot has a
two-request lifetime budget in a private durable ledger; failures and
interruption consume a reservation. Each invocation permits one request
with a 128-token output limit. It rejects unexpected routes, fallback
evidence, cache hits, invalid results and tool calls. These response
checks cannot undo provider usage or enforce billing limits. The local
acceptance command reports fixed rejection categories for rate limits,
HTTP errors, routing, cache, malformed responses, usage and evidence.
It never prints provider response bodies or credentials. The Ansible
playbook retains its protected output. Do not
reset the ledger or retry automatically. Keep existing workers isolated
from the controller credential and state.

## Shared network

With `freellmapi_shared_network` set, `freellmapi_state: present` makes that Docker network (if it is missing) before the
stack joins it.
