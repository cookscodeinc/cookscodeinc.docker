# Docker MCP Gateway

Deploy Docker MCP Gateway through the collection's shared container engine.
Docker Engine, Compose v2, `community.docker`, and `cookscodeinc.utils` are required.

The default listener is `http://127.0.0.1:8811/mcp` and clients send the gateway's bearer token.
The role stores its generated token in a private deployment file. The gateway's writable
Docker socket grants host-level Docker access. Enable only trusted catalog servers.

With the optional relay enabled, join FreeLLMAPI and the gateway to the same Docker network.
In FreeLLMAPI, enable MCP under **Keys → Agent compatibility**, then set
`docker_mcp_gateway_freellmapi_api_key` from Vault using the unified `freellmapi-…` key.
The gateway launches the relay as a Docker MCP server on its own networks. The relay
exposes `ask_freellmapi`, `list_models`, and `healthcheck` to gateway clients.
The gateway keeps its default private-URL checks for remote catalog entries.

To expose LongMemory through the same gateway, start LongMemory with
`longmemory_enable_mcp: true` and join it to `docker_mcp_gateway_shared_network`
using `longmemory_shared_network`. Set `docker_mcp_gateway_enable_longmemory_relay: true`
and use an approved credential binding. On the same trusted Docker host,
`docker_mcp_gateway_longmemory_bind_local_key: true` binds the existing root-owned
LongMemory key automatically after installation. Alternatively, supply the same
approved secret-store key to both roles. The standalone AI stack enables local
binding by default; no manual key transfer is required. The stack also verifies
authenticated tool discovery, project context, and a non-secret canary in an
independent MCP session. The gateway exposes
`longmemory_recall`, `longmemory_ingest`, and the other supported LongMemory tools.

When migrating from Ollama, supply the existing gateway token as `docker_mcp_gateway_auth_token`
to keep client authentication working.

## Install the complete AI stack

The collection's `playbooks/ai_stack.yml` installs the standalone roles along with
Ollama, FreeLLMAPI, LongMemory, and Headroom. Add your Docker host to the
`ai_stack_hosts` inventory group, then run:

```bash
ansible-playbook -i inventory cookscodeinc.docker.ai_stack
```

The playbook creates the shared Docker network, configures Open WebUI to use
Ollama and SearXNG, and preloads LongMemory's embedding model. Set
`ai_stack_ollama_models` to preload additional models. When deploying the Ollama
role separately, rerun the stack playbook to restore the shared network connection
if Compose recreated the Ollama container.

For an existing bundled install, first back up its data and remove the bundled
service containers you are moving. The complete playbook checks for those containers
before installing. Migrate one service at a time by running its role separately.
Retain the old data and credentials until the new service is verified.

To enable the FreeLLMAPI relay after initializing FreeLLMAPI, set these inventory
variables and rerun the gateway role with the same shared network:

```yaml
docker_mcp_gateway_enable_freellmapi_relay: true
docker_mcp_gateway_shared_network: "ai-stack"
docker_mcp_gateway_freellmapi_api_key: "{{ vault_freellmapi_unified_api_key }}"
```

Add `http://127.0.0.1:8811/mcp` to a local MCP client using the gateway token.
Confirm the client lists `ask_freellmapi` after starting the relay.

## Additional native Docker MCP catalogs

Use the same existing gateway for additional trusted upstream MCP servers.
The role accepts native Docker MCP catalog documents, not provider-specific
server implementations or dynamically registered agent-supplied code.
Select the desired server IDs explicitly through `docker_mcp_gateway_servers`.
Use immutable, reviewed upstream images and the existing Vault-managed
secrets. Each active non-secret asset is mounted and allowlisted individually, not as a directory.
A catalog can refer to non-secret files in
`{{ docker_mcp_gateway_base_dir }}/catalog-assets` using a read-only bind.
Use distinct tool names and preserve existing server identities.

For example, in trusted inventory:

```yaml
docker_mcp_gateway_servers: ["duckduckgo", "inventory-api"]
docker_mcp_gateway_additional_catalogs:
  inventory:
    name: "inventory"
    registry:
      inventory-api:
        name: "inventory-api"
        type: "server"
        image: "{{ reviewed_inventory_mcp_image }}"
        secrets:
          - name: "inventory-api.token"
            env: "API_TOKEN"
docker_mcp_gateway_catalog_secrets:
  inventory-api.token: "{{ vault_inventory_mcp_read_token }}"
```

For a managed-only gateway, set `docker_mcp_gateway_managed_catalogs_only: true`
and select only server IDs declared in `docker_mcp_gateway_additional_catalogs`
(or enable the existing optional relays). The role supplies a local empty base
catalog rather than fetching Docker's public catalog at startup. The catalog
identifier `base` is reserved in this mode. The default remains unchanged.
This setting does not disable image signature checks or enforce network isolation.

These are generic native catalog configuration variables. Do not embed
credentials in catalog documents or catalog assets. Supply only approved
single-line scoped tokens. Catalog assets are non-secret data, not scripts
or credential files. Catalogs and the combined server credential file
are stored privately; existing FreeLLMAPI and LongMemory settings remain
unchanged when the new variables are empty. Retained inactive configuration
is not mounted by the gateway; explicit teardown follows the existing
lifecycle policy.

The existing inbound gateway token is a single trust boundary. Do not
give it or a broad provider token to independent/untrusted workers.
Use existing controller identity and isolation policy, separate scoped
instances as needed, and verify denied operations and cross-profile
isolation before connecting real accounts. Native catalog support alone
does not establish per-agent RBAC, upstream image trust or network egress
enforcement. Validate the pinned gateway version's runtime behavior
before promoting a new catalog.

## Lifecycle

- `present` configures and starts the stack.
- `absent` removes the Compose stack, preserving its data and configuration.
- `teardown` also removes the Compose file. Image and data removal require explicit flags.

The data removal flag removes the entire role deployment directory. Keep this directory
dedicated to this role. Data stored outside it is retained.

## Role Variables

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| `docker_mcp_gateway_container_engine` | str | Container engine. Choices: `docker`. | `docker` |
| `docker_mcp_gateway_state` | str | Deployment lifecycle. Choices: `present`, `absent`, `teardown`. | `present` |
| `docker_mcp_gateway_teardown_remove_data` | bool | Permanently remove role files and data within the deployment directory. | `false` |
| `docker_mcp_gateway_teardown_remove_images` | bool | Remove the Compose service images during teardown. | `false` |
| `docker_mcp_gateway_image` | str | Container image reference. | `docker/mcp-gateway@sha256:f5a679a05fc39022a046167bef92aeeb01bcd59485ad27843ae5227db7950688` |
| `docker_mcp_gateway_container_name` | str | Container name. | `docker-mcp-gateway` |
| `docker_mcp_gateway_pull_policy` | str | Compose pull policy. Choices: `missing`, `always`, `never`. | `missing` |
| `docker_mcp_gateway_pull_images` | bool | Ask the shared container engine to force image pulls. | `false` |
| `docker_mcp_gateway_restart_policy` | str | Container restart policy. Choices: `no`, `always`, `on-failure`, `unless-stopped`. | `unless-stopped` |
| `docker_mcp_gateway_base_dir` | path | Deployment directory for Compose files and managed state. | `/opt/docker-mcp-gateway` |
| `docker_mcp_gateway_bind_ip` | str | Published host address. | `127.0.0.1` |
| `docker_mcp_gateway_external_port` | int | Published host port. | `8811` |
| `docker_mcp_gateway_internal_port` | int | Service port inside the container. | `8811` |
| `docker_mcp_gateway_shared_network` | str | Optional existing Docker network for private service connections. | `""` |
| `docker_mcp_gateway_transport` | str | Gateway HTTP transport. Choices: `streaming`, `sse`. | `streaming` |
| `docker_mcp_gateway_servers` | list | Docker catalog servers to enable. | `["duckduckgo"]` |
| `docker_mcp_gateway_managed_catalogs_only` | bool | Use only explicitly managed local catalogs and enabled relays without fetching the public catalog. | `false` |
| `docker_mcp_gateway_additional_catalogs` | dict | Trusted native catalog documents keyed by identifier. | `{}` |
| `docker_mcp_gateway_catalog_assets` | dict | Non-secret read-only catalog data files, keyed by basename. | `{}` |
| `docker_mcp_gateway_catalog_secrets` | dict | Vault-managed server.secret scoped tokens. | `{}` |
| `docker_mcp_gateway_auth_token` | str | Inbound bearer token. Empty generates a persistent token. | `""` |
| `docker_mcp_gateway_enable_freellmapi_relay` | bool | Enable the optional FreeLLMAPI relay. | `false` |
| `docker_mcp_gateway_freellmapi_mcp_url` | str | FreeLLMAPI MCP endpoint reachable from the relay container. | `http://freellmapi:3001/mcp` |
| `docker_mcp_gateway_freellmapi_api_key` | str | FreeLLMAPI unified bearer key. Required when the relay is enabled. | `""` |
| `docker_mcp_gateway_enable_longmemory_relay` | bool | Enable the optional LongMemory relay. | `false` |
| `docker_mcp_gateway_longmemory_mcp_url` | str | LongMemory MCP endpoint reachable from the relay container. | `http://longmemory:7331/mcp` |
| `docker_mcp_gateway_longmemory_api_key` | str | Existing LongMemory bearer key for an external credential binding. | `""` |
| `docker_mcp_gateway_longmemory_bind_local_key` | bool | Bind the existing protected key on the co-located host. | `false` |
| `docker_mcp_gateway_longmemory_base_dir` | str | Root-owned LongMemory deployment directory. | `"/opt/longmemory"` |
| `docker_mcp_gateway_verify_longmemory` | bool | Run authenticated acceptance on the local gateway. | `false` |
| `docker_mcp_gateway_longmemory_acceptance_project` | str | Dedicated synthetic canary project. | `"ai-stack-acceptance"` |

## Example

```yaml
---
- name: Deploy Docker MCP Gateway
  hosts: "docker_mcp_gateway_hosts"
  become: true
  roles:
    - role: "cookscodeinc.docker.docker_mcp_gateway"
```

## Author Information

Maintained by **Jared W. Cook**. Licensed under AGPL-3.0-or-later.

## Shared network

With `docker_mcp_gateway_shared_network` set, `docker_mcp_gateway_state: present` makes that Docker network (if it is missing) before the
stack joins it.
