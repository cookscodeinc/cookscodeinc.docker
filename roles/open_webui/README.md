# Open WebUI

Deploy Open WebUI through the collection's shared container engine.
Docker Engine, Compose v2, `community.docker`, and `cookscodeinc.utils` are required.

The default web endpoint is `http://127.0.0.1:3000`. Configure a reachable Ollama URL.
Enable web search and supply a reachable SearXNG query URL together to use SearXNG.
For a migration, stop the bundled WebUI first, point `open_webui_data_dir` to its old data,
and supply its existing WebUI secret from Vault.

## Its own address

Behind a proxy with a name:

```yaml
open_webui_url: "https://ai.example.com"
open_webui_allowed_origins: ["https://ai.example.com"]
open_webui_cookie_secure: true
open_webui_bind_ip: "127.0.0.1"   # other machines come in through the proxy only
```

Open WebUI stores its settings in its database at its first start, and from then on the stored address wins over
`open_webui_url`. So after a start the role asks the application for its address (`/opensearch.xml`, no sign-in) and ends
with an error when it is another one. With `open_webui_replace_saved_url: true` it stops Open WebUI, copies the database to
`<open_webui_base_dir>/database-copies/`, replaces that one stored setting the way Open WebUI's documentation does, and
starts it again. An older version with another table is never written to. The way back is the
same run with the old values: with `open_webui_replace_saved_url` still true an empty `open_webui_url` is stored too.

List every address people open it by in `open_webui_allowed_origins`; pages from others lose their WebSocket.

## Lifecycle

- `present` configures and starts the stack.
- `absent` removes the Compose stack, preserving its data and configuration.
- `teardown` also removes the Compose file. Image and data removal require explicit flags.

The data removal flag removes the entire role deployment directory. Keep this directory
dedicated to this role. Data stored outside it is retained.

## Role Variables

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| `open_webui_container_engine` | str | Container engine. Choices: `docker`. | `docker` |
| `open_webui_state` | str | Deployment lifecycle. Choices: `present`, `absent`, `teardown`. | `present` |
| `open_webui_teardown_remove_data` | bool | Permanently remove role files and data within the deployment directory. | `false` |
| `open_webui_teardown_remove_images` | bool | Remove the Compose service images during teardown. | `false` |
| `open_webui_image` | str | Container image reference. | `ghcr.io/open-webui/open-webui:main` |
| `open_webui_container_name` | str | Container name. | `open-webui` |
| `open_webui_pull_policy` | str | Compose pull policy. Choices: `missing`, `always`, `never`. | `missing` |
| `open_webui_pull_images` | bool | Ask the shared container engine to force image pulls. | `false` |
| `open_webui_restart_policy` | str | Container restart policy. Choices: `no`, `always`, `on-failure`, `unless-stopped`. | `unless-stopped` |
| `open_webui_base_dir` | path | Deployment directory for Compose files and managed state. | `/opt/open-webui` |
| `open_webui_bind_ip` | str | Published host address: who may reach the port. `127.0.0.1` is this host only, `0.0.0.0` every machine. | `127.0.0.1` |
| `open_webui_external_port` | int | Published host port. | `3000` |
| `open_webui_internal_port` | int | Service port inside the container. | `8080` |
| `open_webui_shared_network` | str | Optional existing Docker network for private service connections. | `""` |
| `open_webui_data_dir` | path | Persistent application data directory. | `/opt/open-webui/data` |
| `open_webui_name` | str | Display name for the web interface. | `Open WebUI` |
| `open_webui_url` | str | Address people use, without a slash at the end. Empty: not managed. | `""` |
| `open_webui_replace_saved_url` | bool | Replace the address stored in Open WebUI's database, which wins over `open_webui_url`. | `false` |
| `open_webui_database_copies_keep` | int | How many copies of the database that replacement keeps (at least one). | `3` |
| `open_webui_allowed_origins` | list | Addresses whose pages may call Open WebUI. Empty: its own default, every page. | `[]` |
| `open_webui_cookie_secure` | bool | Mark Open WebUI's cookies `Secure`. Needs an https `open_webui_url`. | `false` |
| `open_webui_ready_retries` | int | How many times a run looks whether it answers before it asks for its address. | `60` |
| `open_webui_ready_delay` | int | Seconds between those looks. | `5` |
| `open_webui_ollama_url` | str | Ollama API endpoint reachable from the container. | `http://host.docker.internal:11434` |
| `open_webui_secret_key` | str | WebUI secret. Empty generates a persistent secret. | `""` |
| `open_webui_enable_signup` | bool | Allow new users to register. | `false` |
| `open_webui_enable_web_search` | bool | Enable web search through SearXNG. | `false` |
| `open_webui_searxng_query_url` | str | SearXNG query URL reachable from the container. Required for web search. | `""` |
| `open_webui_searxng_language` | str | SearXNG search language. | `all` |

## Example

```yaml
---
- name: Deploy Open WebUI
  hosts: "open_webui_hosts"
  become: true
  roles:
    - role: "cookscodeinc.docker.open_webui"
```

## Author Information

Maintained by **Jared W. Cook**. Licensed under AGPL-3.0-or-later.

## Shared network

With `open_webui_shared_network` set, `open_webui_state: present` makes that Docker network (if it is missing) before the
stack joins it.

## Reaching the other app by name

`open_webui_ollama_container` (default empty): Name of an Ollama container on this host to join to open_webui_shared_network (empty: none).
