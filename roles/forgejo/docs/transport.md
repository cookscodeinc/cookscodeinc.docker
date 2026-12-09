# Forgejo HTTP transport (entry point `transport`)

With `forgejo_http_transport: unix`, Forgejo does not publish an HTTP port. It listens on a Unix socket,
`<forgejo_transport_backend_dir>/http.sock` (in the container `/run/forgejo-backend/http.sock`, mode 660), and the
host reaches it in two ways:

- the **loopback front**: `<forgejo_transport_unit>.socket` listens on `forgejo_bind_ip:forgejo_http_port`
  (127.0.0.1:3300) and starts `<forgejo_transport_unit>.service`, a `systemd-socket-proxyd` that can only open that
  Unix socket (DynamicUser, AF_UNIX only, no IP);
- other local proxies in the group `forgejo_transport_group`, for example cookscodeinc.ai's agent API socket.

Forgejo requires a sign-in for every call, so neither path adds or bypasses authentication.

The entry point keeps:

| Piece | Where |
| --- | --- |
| Backend directory, recreated at boot (setgid, owner `forgejo_transport_owner_uid`, group `forgejo_transport_group`, 2750) | `/etc/tmpfiles.d/<backend dir name>.conf` |
| Proxy group | `forgejo_transport_group` (system group) |
| Loopback front | `/etc/systemd/system/<forgejo_transport_unit>.socket` and `.service` |

It reloads systemd only when one of the unit files changed, and proves Forgejo answers `/api/healthz` through the
front. `forgejo_transport_state: absent` stops and removes the front and the boot entry; the socket file inside the
backend directory belongs to the container.

The compose template carries the matching container settings (`PROTOCOL http+unix`, `HTTP_ADDR`,
`UNIX_SOCKET_PERMISSION`, the bind mount, and no published HTTP port) when `forgejo_http_transport` is `unix`. The
default stays `tcp`.

```yaml
- ansible.builtin.include_role:
    name: "cookscodeinc.docker.forgejo"
    tasks_from: "transport"
  vars:
    forgejo_http_transport: "unix"
```
