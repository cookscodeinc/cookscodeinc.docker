# Nginx

[Nginx](https://nginx.org/) is a web server and reverse proxy. This role deploys
one Nginx container for independently managed Docker applications, with
configurable HTTP/HTTPS listeners, virtual hosts, and optional UniFi inform traffic.

Applications opt in to proxy routing by joining the shared Docker network and
being explicitly enabled under `nginx_proxy_sites`. **No backend routes or UniFi
inform forwarding are enabled by default.**

## Role Variables

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| **Runtime Orchestration Engine and Service State** | | | |
| `nginx_container_engine` | `str` | Container engine used by the shared lifecycle role. Choices: `docker`. | `docker` |
| `nginx_state` | `str` | Desired lifecycle state. Choices: `present`, `absent`, `teardown`. | `present` |
| `nginx_debug_mode` | `bool` | Enable role debug output. | `false` |
| **Service Container Image and Identity** | | | |
| `nginx_image` | `str` | Official Nginx container image. | `docker.io/library/nginx:1.30.7-alpine3.24` |
| `nginx_container_name` | `str` | Nginx service container name. | `nginx` |
| `nginx_pull_policy` | `str` | Docker Compose image pull policy. Choices: `always`, `missing`, `never`. | `missing` |
| `nginx_pull_images` | `bool` | Enable image pulls during deployment. | `false` |
| `nginx_restart_policy` | `str` | Docker Compose restart policy. Choices: `no`, `always`, `on-failure`, `unless-stopped`. | `unless-stopped` |
| **Infrastructure Storage and Path Routing** | | | |
| `nginx_base_dir` | `path` | Root directory for the Compose deployment and configuration. | `/opt/nginx` |
| **Networking Configuration** | | | |
| `nginx_host_bind_ip` | `str` | Host address on which Nginx publishes its listeners. | `0.0.0.0` |
| `nginx_http_external_port` | `int` | Host HTTP listener port. | `8080` |
| `nginx_http_internal_port` | `int` | Container HTTP listener port. | `8080` |
| `nginx_https_external_port` | `int` | Host HTTPS listener port. | `8443` |
| `nginx_https_internal_port` | `int` | Container HTTPS listener port. | `8443` |
| `nginx_proxy_network_name` | `str` | Shared external Docker bridge network for proxied services. | `proxy` |
| **TLS Configuration** | | | |
| `nginx_tls_bootstrap_self_signed` | `bool` | Generate a bootstrap self-signed certificate when absent. | `true` |
| `nginx_tls_bootstrap_days` | `int` | Validity in days for newly generated bootstrap certificates. | `365` |
| `nginx_tls_bootstrap_subject_alt_names` | `list[str]` | Optional DNS: and IP: entries for a new bootstrap certificate. | `[]` |
| **Entry point `self_signed_certificate`** | | | |
| `nginx_self_signed_key_file` | `path` | Absolute path of the private key the self_signed_certificate entry point makes. | `""` |
| `nginx_self_signed_certificate_file` | `path` | Absolute path of the certificate that entry point makes. | `""` |
| `nginx_self_signed_key_algorithm` | `str` | Key algorithm for openssl genpkey, e.g. RSA or EC. | `RSA` |
| `nginx_self_signed_key_option` | `str` | Key size or curve for openssl genpkey, e.g. ec_paramgen_curve:P-256. | `rsa_keygen_bits:3072` |
| `nginx_self_signed_common_name` | `str` | Name in the certificate. | `localhost` |
| `nginx_self_signed_days` | `int` | Validity of a new certificate, in days. | `365` |
| `nginx_self_signed_subject_alt_names` | `list[str]` | Optional DNS: and IP: entries for a new certificate. | `[]` |
| `nginx_self_signed_renew_days` | `int` | Remake a certificate that ends within this many days or has other names; 0 never replaces one. | `0` |
| **Reverse Proxy Routing** | | | |
| `nginx_proxy_sites` | `dict` | Mapping of explicitly enabled virtual hosts to upstream targets. | `{}` |
| **Public Listener** | | | |
| `nginx_public_enabled` | `bool` | Enable the separate listener meant to be forwarded from the internet. | `false` |
| `nginx_public_bind_ip` | `str` | Host address the public listener binds to. | `nginx_host_bind_ip` |
| `nginx_public_external_port` | `int` | Host TCP port of the public listener. | `443` |
| `nginx_public_internal_port` | `int` | Container TCP port of the public listener. | `9443` |
| `nginx_public_rate` | `str` | Requests allowed per client address. | `10r/s` |
| `nginx_public_burst` | `int` | Requests a client may queue above the rate before 429. | `20` |
| `nginx_public_connections_per_client` | `int` | Open connections allowed per client address. | `20` |
| `nginx_public_client_max_body_size` | `str` | Largest request body accepted. | `1m` |
| `nginx_public_sites` | `dict` | Public names and the only paths each one serves. | `{}` |
| `nginx_unifi_inform_enabled` | `bool` | Enable forwarding of UniFi device /inform requests. | `false` |
| `nginx_unifi_inform_upstream_host` | `str` | Docker DNS host of the UniFi inform endpoint. | `unifi-network` |
| `nginx_unifi_inform_upstream_port` | `int` | Internal TCP port of the UniFi inform endpoint. | `8080` |
| `nginx_unifi_inform_external_port` | `int` | Host TCP port on which UniFi devices reach `/inform`. | `nginx_http_external_port` |
| **Loopback Listener** | | | |
| `nginx_loopback_enabled` | `bool` | Also serve the enabled sites to programs on this host itself. | `false` |
| `nginx_loopback_bind_ip` | `str` | Loopback address (127.0.0.0/8) the loopback listener is published on. | `127.0.0.1` |
| `nginx_loopback_https_internal_port` | `int` | Container HTTPS port of the loopback listener. | `8444` |
| `nginx_loopback_manage_host_entries` | `bool` | Point the enabled sites' names at that listener in this host's `/etc/hosts`. | `false` |
| **Proxy Connection Handling** | | | |
| `nginx_client_max_body_size` | `str` | Maximum permitted client request body size. | `100m` |
| `nginx_proxy_connect_timeout` | `str` | Timeout while connecting to backend services. | `10s` |
| `nginx_proxy_read_timeout` | `str` | Timeout while reading from backend services. | `3600s` |
| `nginx_proxy_send_timeout` | `str` | Timeout while sending requests to backend services. | `3600s` |

## Installation

Use the same role lifecycle convention as other `cookscodeinc.docker` roles:

```yaml
---
- name: "Deploy the shared Nginx reverse proxy"
  hosts: "proxy_hosts"
  roles:
    - role: "cookscodeinc.docker.nginx"
      vars:
        nginx_state: "present"
```

The role creates `/opt/nginx`, renders `config/nginx.conf` and `compose.yml`,
creates the `nginx_proxy_network_name` Docker bridge network (default `proxy`), and uses
`cookscodeinc.utils.container_engine` to deploy the Nginx Compose service.

The default ports are **HTTP 8080** and **HTTPS 8443**, not 80 and 443. To open
every site by its name alone, without a port, publish the standard ports; the
redirect to HTTPS then names no port either. They must be free on
`nginx_host_bind_ip`:

```yaml
nginx_http_external_port: 80
nginx_https_external_port: 443
```

Two listeners that want the same host port are refused before anything changes.
So is a host port that another program holds, or an address the host does not
have: the run stops with the address, the port and the setting that moves it,
and the running Nginx stays up. The ports of this role's own container do not
count; it is known by the Compose folder it was started from, `nginx_base_dir`.
The role does not install or configure a host-level Nginx service.
OpenSSL must be installed on the managed host for bootstrap certificate generation.

### HTTPS Certificates

By default, Ansible generates a **self-signed bootstrap certificate** in
`/opt/nginx/certs/` if the certificate and key do not already exist. This lets
both listeners start without requiring an external certificate service.
Browsers will not trust this certificate. Before exposing services to users,
replace `/opt/nginx/certs/server.crt` and `/opt/nginx/certs/server.key` with a
matching trusted certificate and private key, then set:

```yaml
nginx_tls_bootstrap_self_signed: false
```

Make the private key readable by root only. The Nginx container mounts the
certificate directory read-only. Certificate renewal is not managed by this
role. Restart/recreate the proxy after replacing certificate files.

### A self-signed certificate for another role

A role that ships its own small proxy does not need its own copy of the certificate tasks. It calls this role's entry
point, which only makes the key and the certificate; nothing of this role is deployed:

```yaml
- name: "Make or renew the self-signed certificate"
  ansible.builtin.include_role:
    name: "cookscodeinc.docker.nginx"
    tasks_from: "self_signed_certificate"
  vars:
    nginx_self_signed_key_file: "/opt/example/ssl/example.key"
    nginx_self_signed_certificate_file: "/opt/example/ssl/example.crt"
    nginx_self_signed_common_name: "app.example.com"
    nginx_self_signed_subject_alt_names: ["DNS:app.example.com"]
    nginx_self_signed_renew_days: 30
```

An existing key is never replaced. An existing certificate stays too, unless `nginx_self_signed_renew_days` is above
0: then it is made again when it ends within that many days, carries another name, or does not have exactly the
alternative names that are given. Browsers look only at the alternative names. The folder must exist.

## Configuring Proxy Routes

Routes are **opt-in**. Use a dictionary keyed by an administrative route name:

```yaml
nginx_proxy_sites:
  open_webui:
    enabled: true
    server_name: "ai.example.com"
    upstream_host: "ollama-webui"
    upstream_port: 8080
    upstream_scheme: "http"
    websocket: true

  n8n:
    enabled: false
    server_name: "n8n.example.com"
    upstream_host: "ollama-n8n"
    upstream_port: 5678
    upstream_scheme: "http"
    websocket: true

  unifi:
    enabled: false
    server_name: "unifi.example.com"
    upstream_host: "unifi-network"
    upstream_port: 8443
    upstream_scheme: "https"
    proxy_ssl_verify: false
```

- Enabled routes receive an HTTPS virtual host on port 8443 and an HTTP-to-HTTPS
  redirect on 8080. Disabled routes are omitted from the generated configuration.
- Route targets must be reachable by Docker DNS over the shared proxy network.
- `websocket` enables Upgrade and Connection forwarding for applications needing
  WebSocket connections.
- `allowed_clients` optionally restricts HTTPS requests to a list of IP
  addresses or CIDRs. Omit the option to use Nginx's default access policy.
- Set `proxy_buffering: false` for routes that should deliver streamed responses
  as the backend sends them.
- `proxy_ssl_verify: false` is useful for self-signed internal HTTPS backends;
  it disables verification of that backend's certificate. Avoid disabling
  verification for untrusted upstream networks.
- Nginx resolves backend names dynamically; a temporarily absent backend does
  not prevent the Nginx container from starting, but requests may return 502.

### Socket Routes

A route can reach an application that listens on a Unix socket on the same
host, with no network port between the two. Set `upstream_socket` and
`upstream_socket_group` in place of `upstream_host` and `upstream_port`:

```yaml
nginx_proxy_sites:
  app:
    enabled: true
    server_name: "app.example.com"
    upstream_socket: "/run/example-app/http.sock"
    upstream_socket_group: "example-app-proxy"
    allowed_clients:
      - "192.0.2.0/24"
```

- `upstream_socket` is the socket's path on the host, at least three levels
  deep. Its directory is mounted read-only into the Nginx container at the same
  path, so the socket keeps working when the application recreates it.
- `upstream_socket_group` is the host group the application shares the socket
  with. The group must already exist; this role never creates or changes it,
  and never changes the socket or its directory.
- Nginx's worker processes are given that group through a small group file
  (`<nginx_base_dir>/config/upstream-socket-group`) mounted read-only as the
  container's `/etc/group`. The file is only mounted when a socket route is
  enabled.
- The application must be deployed first: the play stops, before changing
  anything, when the directory or the group is missing.
- Socket routes speak plain HTTP over the socket. `websocket`,
  `allowed_clients` and `proxy_buffering` work as for other routes. Socket
  routes are not available on the public listener.
- The application still builds its own links from its own configured address.
  Point that address at the route's name if its pages should link to it.

### Public Listener (internet-facing)

`nginx_proxy_sites` are for the LAN. The public listener is a second, separate port (default host port 443) meant to
be the **only** thing the router forwards from the internet. It is off by default.

What it does:

- Answers only for the exact names in `nginx_public_sites`. For any other name, or none, the TLS handshake is refused.
- Proxies only the paths you list (`exact_paths`, `prefix_paths`). Every other path is dropped with no reply (444).
  Publishing a whole site (`/`) is refused.
- Limits requests and connections per client address (429 above the limit).
- Writes its own access log, `/opt/nginx/logs/public-access.log` (rotated weekly), for a fail2ban jail.
- Reads each site's certificate from `/opt/nginx/public-certs/<name>/fullchain.pem` and `privkey.pem`. A self-signed
  placeholder is made when they are missing so nginx can start; put the real certificate there and reload nginx.

```yaml
nginx_public_enabled: true
nginx_public_sites:
  headscale:
    enabled: true
    server_name: "headscale.cookscodehq.com"
    upstream_host: "headscale"
    upstream_port: 8080
    websocket: true
    exact_paths:
      - "/key"
      - "/ts2021"
```

Admin pages (Headscale's API, Headplane, metrics) are not listed, so they stay reachable only on the LAN.

### Loopback Listener (this host itself)

Docker shows Nginx a browser on the host that runs it and a container of another network under one and the same
address, the gateway of the proxy network. So a site whose `allowed_clients` leaves that address out, to keep
containers away, is closed to the host's own browser too. The loopback listener is a second door for the host alone:

```yaml
nginx_host_bind_ip: "192.0.2.10"
nginx_loopback_enabled: true
nginx_loopback_manage_host_entries: true
```

- It serves the same enabled sites on `nginx_loopback_bind_ip`, at the same host ports as for the network, so the same
  address works on the host and on every other machine. `nginx_host_bind_ip` must be one address, not `0.0.0.0`.
- It lets in only the proxy network's gateway address, which the role reads from Docker. A site's `allowed_clients`
  does not apply there.
- `nginx_loopback_manage_host_entries` keeps one marked block in the host's `/etc/hosts` with the names of the enabled
  sites (addresses, wildcards and patterns in `server_name` are left out). It is written after the container is up and
  taken away when the option is off and on `absent` and `teardown`.
- A container cannot use this door: its own loopback address is not the host's, the listener is published on no other
  address, and Docker keeps its bridge networks apart. **That separation is Docker's**, because a container of another
  network that reached the container port would look like the host. Do not turn it off (`iptables: false` in the
  Docker daemon, or gateway mode `nat-unprotected` or `routed` on the proxy network). On Docker 28 and newer it rests on
  one rule in the raw table, which three more switches take away: the environment variable
  `DOCKER_INSECURE_NO_IPTABLES_RAW=1` and the option `allow-direct-routing` of the Docker daemon, and the network option
  `com.docker.network.bridge.trusted_host_interfaces`. A container on the proxy network itself has its own address and
  gets 403.
- **Not tested with Docker's userland proxy switched off** (`userland-proxy: false`); with it on, the listener was
  tested. Expected is the same: Docker's rules then rewrite a connection to the loopback address and give it the
  gateway's address. If that were not so, every site would answer 403, or not at all, on the host itself and work from
  every other machine. Then turn `nginx_loopback_enabled` off; the names in `/etc/hosts` go with it.
- Every program on the host may use it, and a container with `network_mode: host` is such a program.
- Containers on the host that look one of these names up get the loopback address too when Docker asks the host's
  resolver. They reach an application by its container name instead.

### Attaching Other Docker Applications

Each application remains owned by its **own Ansible role and Compose project**.
Connect just the applications you intend to proxy to the externally created
network, while preserving their existing application-specific networks:

```yaml
services:
  example-app:
    networks:
      - "default"
      - "proxy"

networks:
  proxy:
    external: true
    name: "proxy"  # nginx_proxy_network_name
```

This is an example of the additional network connection needed in an
application's Compose template; it is **not** a replacement for the application's
existing network or its own Ansible role.

If an application's host port conflicts with Nginx port 8080 or 8443, change the
application's published host port or remove that publishing after confirming
its Docker-network connection. Internal application ports do not need to change.

### UniFi Device Inform Traffic

Device communication over `/inform` is independent of the UniFi management UI.
It is **disabled by default** until UniFi is connected to the shared proxy network
and its original 8080 host-port publishing has been released:

```yaml
nginx_unifi_inform_enabled: true
nginx_unifi_inform_upstream_host: "unifi-network"
nginx_unifi_inform_upstream_port: 8080
```

The HTTP listener on Nginx's host port 8080 forwards `/inform` requests
when enabled. When `nginx_http_external_port` moves, for example to 80, keep the
port the devices report to with `nginx_unifi_inform_external_port: 8080`: the
HTTP listener is then published on both ports and the devices notice nothing. HTTPS management can be exposed as a separate virtual host using
`nginx_proxy_sites`. Keep UniFi's other required TCP/UDP ports configured in
its own role. Do not change existing device inform addresses until the replacement
route is reachable and tested. This Nginx role does not reconfigure UniFi devices.

## Persistent Storage

```text
/opt/nginx/
├── compose.yml
├── config/
│   └── nginx.conf
└── certs/
    ├── server.crt
    └── server.key
```

`certs/server.key` uses root-only file permissions. On teardown, the entire
role-managed directory, including locally generated certificates, is deleted.
The shared proxy network is left in place because other Compose projects may
still be attached to it.

## Container Management

Validate the rendered Compose model:

```shell
docker compose -f /opt/nginx/compose.yml config --quiet
```

Inspect the service:

```shell
docker compose -f /opt/nginx/compose.yml ps
docker compose -f /opt/nginx/compose.yml logs --tail 100 nginx
```

Check the Nginx configuration inside the container:

```shell
docker compose -f /opt/nginx/compose.yml exec nginx nginx -t
```

Test the HTTP health endpoint:

```shell
curl -fsS http://127.0.0.1:8080/nginx-health
```

The default TLS virtual host rejects unmatched hostnames. Add an enabled
virtual host and matching DNS before expecting a response on HTTPS 8443.

To stop Nginx while keeping the configuration and certificate files:

```yaml
nginx_state: "absent"
```

To remove the container and **delete `/opt/nginx`** (including certificates):

```yaml
nginx_state: "teardown"
```

## Authors Notes

### Integration

This role follows the same Compose-based directory structure and
`present`/`absent`/`teardown` lifecycle as other `cookscodeinc.docker` roles. It
uses `cookscodeinc.utils.container_engine` for Compose lifecycle operations.

The role does not automatically modify or proxy any other application's Compose
configuration, and never enables routes merely because a backend is installed.

### Helpful Links

1. [Nginx documentation](https://nginx.org/en/docs/)
2. [Docker Compose networking](https://docs.docker.com/compose/how-tos/networking/)
3. [Docker Official Nginx image](https://hub.docker.com/_/nginx)

## Author Information

Maintained as part of the `cookscodeinc.docker` Ansible collection.
