# live_site

Serve one branch of a Forgejo repository on the internet without opening a port: the role runs the repository's
compose file on loopback as a dedicated account, and a Cloudflare Tunnel connector publishes it. Put Cloudflare
Access in front of the public host name for sign-in or an allow list.

The role never contacts the Cloudflare API, never creates a tunnel, never changes DNS and never stores a token. You
create the Access application, the tunnel and its public hostname in the Cloudflare dashboard, and put the tunnel
token in a root-only file on the host.

## What it does

`live_site_state: present`

1. Installs `cloudflared` from Cloudflare's apt repository and a systemd unit for the connector (not started).
2. Creates the system account `live_site_user`, the root-only secrets directory `live_site_etc_dir` and the private
   state and data directories.
3. Reads the current revision of `live_site_branch` with a restricted read-only Forgejo account and unpacks it into
   `release-<commit>` (owner-only files). Then puts each of `live_site_extra_artifacts` into the release (below).
4. Writes `live_site_data_files` into the data directory once (never replaced), and waits for the files in
   `live_site_required_files` (a name in the data directory, or an absolute path; at least
   `live_site_required_files_min_size` bytes) that you create yourself (secrets such as a mail password). Until they exist the role
   stops here and says which are missing.
5. Runs `live_site_prepare_services` (for example a site build), then `live_site_init_service` once, then
   `docker compose up --build`, checks `live_site_probe_path` on loopback, and removes older releases (`live_site_remove_old_releases`).
6. With `live_site_tunnel_state: started`, checks the token file and starts the connector now and at boot.

`absent` stops the connector, then the compose project. `teardown` also removes the unit and the releases. The data
directory and the secrets directory always stay.

## Extra artifacts (built sites of other repositories)

`live_site_extra_artifacts` lists built sites to put into the release before it is built, each
`{repository: OWNER/REPO, branch: BRANCH, artifact: NAME, path: RELATIVE/PATH}`. For each, the role reads the named
artifact (one `site.zip`, like `pages`) of the newest successful `pages.yml` push run on that branch, with the same
read-only account (which must be able to read that repository), and unpacks it into `path` of the release
(`files/extra_artifact.py`: no absolute or parent paths, no links, bounded size). A newer run is fetched on the next
run of the role even when the source revision is the same; a repository with no such artifact yet is reported and
left out. At most 10.

The run is found with the search of the Forgejo pages publisher (`roles/forgejo/files/pages_client.py`): only the
successful push runs of `pages.yml` on that branch, eight at a time and the newest first, never the repository's
whole list of runs, which grows with every check. When the newest run cannot be told, the role stops and says so.
Both files are on the host only while they run, in a private folder. Forgejo's session cookie goes back to the server of
the API address only; one that is marked `Secure` goes over http only when that is a loopback address.

Example, a portal that serves client websites from `_clients/<name>/`:

```yaml
live_site_extra_artifacts:
  - {repository: "example-org/example-site", branch: "develop", artifact: "client-preview", path: "_clients/example-site"}
```

## Cut off from your networks

The compose file does the isolation (the service on an `internal` network only, a small proxy publishing it and passing
on the few connections it needs). With `live_site_isolation_service` set, the role proves it from inside the running
service after each start and before the tunnel: every blocked address must be unreachable (a refused connection counts
as reachable) and every open one must answer. If not, the tunnel and the site are stopped and the play fails. The proxy
itself has a way out: give it fixed destinations only.

```yaml
live_site_isolation_service: "portal"
live_site_isolation_inside_network: "private"
live_site_isolation_outside_network: "outside"
live_site_isolation_blocked:
  - {host: "192.0.2.10", port: 22}
  - {host: "169.254.169.254", port: 80}
live_site_isolation_open:
  - {host: "smtp.example.com", port: 587, expect: "220"}
```

Docker 28 or newer is required. While a release is started and probed, a running tunnel connector is stopped; it starts
again after the probe passed. With an address limit the connector is also allowed the subnet of
`live_site_isolation_outside_network`, which the role reads from Docker on every run: Docker rewrites calls to the
published loopback port to the container's address (userland proxy off) before the filter sees them.

`live_site_tunnel_ip_deny` fences the tunnel connector, which runs on the computer itself; `localhost` stays allowed,
so a route in the dashboard can still point at any loopback port.

## Entry points

- `tasks_from: tunnel` publishes the site that is running now: the token file is checked, the site must answer on
  loopback, then the connector starts. Nothing is fetched or built (`live_site_tunnel_state: started` does that first).
- `tasks_from: status` reports the tunnel unit, the containers and the loopback check, and changes nothing.

`live_site_host: localhost` is for a site whose public name is known only in the Cloudflare dashboard.

## The compose file

The repository's `live_site_compose_file` gets these environment variables: `LOCAL_UID`, `LOCAL_GID` (the site
account), `LIVE_DATA_DIR`, `LIVE_HOST`, `LIVE_PORT`, plus everything in `live_site_environment`. Bind
`LIVE_DATA_DIR` for private data and publish only on `127.0.0.1:${LIVE_PORT}`. Put one-shot services (a build, a
first-run setup) under a compose profile so `up` does not start them.

## Example

```yaml
- name: "Live site"
  hosts: "web"
  become: true
  roles:
    - role: "cookscodeinc.docker.live_site"
      vars:
        live_site_name: "example"
        live_site_host: "www.example.com"
        live_site_port: 4103
        live_site_forgejo_api: "http://127.0.0.1:3000/api/v1/repos/example/site"
        live_site_forgejo_user: "site-reader"
        live_site_forgejo_password_file: "/etc/site-reader/password"
        live_site_prepare_services: ["build"]
        live_site_tunnel_state: "started"
```

Then, once:

```bash
sudo install -m 0600 -o root -g root /dev/null /etc/example-live/tunnel.env
sudoedit /etc/example-live/tunnel.env   # one line: TUNNEL_TOKEN=<token from the dashboard>
```

In the dashboard, point the tunnel's public hostname at `http://127.0.0.1:<live_site_port>`.

## Role Variables

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| `live_site_state` | str | present starts the site; absent stops the tunnel and site; teardown also removes the unit and releases. Data and secrets always stay. Choices: `present`, `absent`, `teardown`. | `present` |
| `live_site_tunnel_state` | str | Tunnel connector state when live_site_state is present. Choices: `started`, `stopped`, `unchanged`. | `unchanged` |
| `live_site_debug` | bool | Report the derived names and paths (never a secret). | `false` |
| `live_site_name` | str | Short name (lower-case letters, digits, dashes) for the account, directories, project and unit. | `""` |
| `live_site_host` | str | Public host name; passed to compose as LIVE_HOST. | `""` |
| `live_site_port` | int | Loopback port of the site; passed to compose as LIVE_PORT. | `0` |
| `live_site_forgejo_api` | str | Repository API URL (http(s)://HOST/api/v1/repos/OWNER/REPOSITORY). | `""` |
| `live_site_branch` | str | Branch whose current revision is served. | `main` |
| `live_site_forgejo_user` | str | Restricted Forgejo account with read access to the repository. | `""` |
| `live_site_forgejo_password_file` | str | Root-only file holding that account's password. | `""` |
| `live_site_extra_artifacts` | list | Built sites of other repositories put into the release: {repository, branch, artifact, path}. Each is the named artifact (one site.zip) of the newest successful pages.yml push run on that branch, read with live_site_forgejo_user and unpacked into path (relative, outside _site) of the release. | `[]` |
| `live_site_compose_file` | str | Compose file in the repository that runs the site. | `compose.live.yml` |
| `live_site_prepare_services` | list | One-shot compose services run in order before the site starts. | `[]` |
| `live_site_init_service` | str | One-shot compose service run once, while live_site_init_creates is missing. | `""` |
| `live_site_init_creates` | str | File name in the data directory whose presence means the init service already ran. | `""` |
| `live_site_environment` | dict | Extra non-secret environment for compose. | `{}` |
| `live_site_data_files` | list | Files written once into the data directory when missing, as {name, content}; never secrets. | `[]` |
| `live_site_required_files` | list | Files the owner must create before the site starts: a name in the data directory, or an absolute path. | `[]` |
| `live_site_probe_path` | str | Path requested (with Host set to live_site_host) to check the site. | `/` |
| `live_site_probe_status` | list | Accepted status codes of the probe. | `[200]` |
| `live_site_isolation_service` | str | Compose service with python3 to probe for isolation after each start (empty: no check). | `""` |
| `live_site_isolation_inside_network` | str | Compose network key of the internal network the probed service sits on. | `""` |
| `live_site_isolation_outside_network` | str | Compose network key of the network with a way out. | `""` |
| `live_site_isolation_blocked` | list | Addresses the probed service must not reach, each {host, port}. | `[]` |
| `live_site_isolation_open` | list | Addresses the probed service must reach, each {host, port, expect}. | `[]` |
| `live_site_tunnel_ip_deny` | list | systemd IPAddressDeny of the tunnel connector (empty: no limit). | `[]` |
| `live_site_tunnel_ip_allow` | list | systemd IPAddressAllow of the tunnel connector, used with live_site_tunnel_ip_deny. | `["localhost"]` |
| `live_site_user` | str | System account that owns the releases and data and runs the site. | `{{ live_site_name }}-live` |
| `live_site_etc_dir` | str | Root-only directory for the tunnel token file. | `/etc/{{ live_site_name }}-live` |
| `live_site_state_dir` | str | Private directory for releases and data. | `/var/lib/{{ live_site_name }}-live` |
| `live_site_data_dir` | str | Private data directory bound into the site (LIVE_DATA_DIR). | `{{ live_site_state_dir }}/data` |
| `live_site_tunnel_env` | str | Root-only 0600 file with one TUNNEL_TOKEN= line, created by the owner. | `{{ live_site_etc_dir }}/tunnel.env` |
| `live_site_tunnel_unit` | str | systemd unit of the tunnel connector. | `{{ live_site_name }}-tunnel.service` |
| `live_site_compose_project` | str | Compose project name. | `{{ live_site_name }}-live` |
| `live_site_cloudflared_key_url` | str | Cloudflare package signing key. | `https://pkg.cloudflare.com/cloudflare-main.gpg` |
| `live_site_cloudflared_keyring` | str | Where the signing key is stored. | `/usr/share/keyrings/cloudflare-main.gpg` |
| `live_site_cloudflared_repository` | str | Cloudflare's cloudflared apt repository. | `https://pkg.cloudflare.com/cloudflared` |
| `live_site_required_files_min_size` | int | Smallest size in bytes each required file must have (0: any). | `0` |
| `live_site_remove_old_releases` | bool | Remove older unpacked releases after a start. | `true` |

See `meta/argument_specs.yml` for every option.
