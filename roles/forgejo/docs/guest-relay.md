# Guest relay (entry point `guest_relay`)

Forgejo for guarded guest networks. A guarded network (`cookscodeinc.utils.libvirt_network`) lets nothing through
but SSH from the host, and Forgejo listens on loopback only, so a guest on such a network cannot reach the package
registry, the container registry or the mirrors. The guest relay is the controlled way in: one listener per network,
on the host's address on that network's bridge, that can only reach Forgejo's loopback front.

It adds no way around Forgejo's sign-in: every call still needs an account. Give a guest the restricted read-only
account of the [file mirror](file-mirror.md) and [image mirror](image-mirror.md), never an agent's or an
administrator's.

The CI guest has its own relay, kept by the [`ci_runner`](ci_runner.md) entry point. This entry point does not
touch it; do not list the CI network here.

## Settings

```yaml
forgejo_guest_relays:
  - name: agent_mcp_test                       # a-z, 0-9, _
    bridge: virbr-mcptest                      # the network's bridge
    guard_table: cookscodeinc_agent_guard_mcptest   # its guard table (cookscodeinc.utils.libvirt_network)
    listen_address: 192.0.2.33             # the host's address on the bridge
    client: 192.0.2.34/32                  # the one guest
    port: 13300                                # above 1024
```

| Variable | Default | Meaning |
| :--- | :--- | :--- |
| `forgejo_guest_relay_state` | `present` | `absent` removes the units, the guard rules and the helper. |
| `forgejo_guest_relays` | `[]` | The networks, as above. |
| `forgejo_guest_relay_upstream` | `forgejo_bind_ip:forgejo_http_port` | Forgejo's loopback front. |
| `forgejo_guest_relay_unit_prefix` | `cookscodeinc-forgejo-guest-relay` | Prefix of the unit names. |
| `forgejo_guest_relay_guard_helper` | `/opt/cookscodeinc-forgejo-guest-relay/guest_relay_guard.py` | The guard helper. |

## What it keeps, per network

| Piece | Where |
| :--- | :--- |
| Listener bound to the bridge (`BindToDevice`) | `<prefix>-<name>.socket` |
| Backend: `systemd-socket-proxyd` to the loopback front, dynamic user, no capabilities, read-only system, IP filter admitting only the guest and loopback | `<prefix>-<name>.service` |
| Two tagged rules in the network's guard: guest to `listen_address:port`, and the replies | tags `guest-relay-<name>-request` and `guest-relay-<name>-reply` |

and once per host: `<prefix>-guards.service`, which adds the rules again at boot after the saved guards are loaded
(`cookscodeinc-agent-guards.service`), and `<prefix>-listeners.service`, which starts each listener at boot once
its bridge has its address (a bridge that is not up does not stop the others).

List both tags in the network's `libvirt_network_guard_extra_comments`, so its guard checks accept them (the same
as for `cookscodeinc.utils.egress_proxy`).

The helper refuses any table that is not an agent guard table with the bridge's drop rules, and never touches a
rule that is not its own. The listener is confirmed by its socket (`ss`): the backend's IP filter refuses the host
itself, so a test connection from the host would fail by design.

## In the guest

Forgejo is `http://<listen_address>:<port>/`. It is plain HTTP on a private bridge, so a container client has to
allow that for this address (for example `--tls-verify=false` with Podman and skopeo), and sign in as the reader.

## Not covered

Machines on the LAN: see [packages.md](packages.md), "Still to design".
