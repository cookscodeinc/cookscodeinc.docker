# Guest relay (entry point `guest_relay`)

Forgejo for guarded guest networks. A guarded network (`cookscodeinc.utils.libvirt_network`) lets nothing through
but SSH from the host, and Forgejo listens on loopback only, so a guest on such a network cannot reach the package
registry, the container registry or the mirrors. The guest relay is the controlled way in: one listener per network,
on the host's address on that network's bridge, that can only reach Forgejo's loopback front.

It adds no way around Forgejo's sign-in: every call still needs an account. Give a guest the restricted read-only
account of the [file mirror](file-mirror.md) and [image mirror](image-mirror.md), never an
administrator's.

The CI guests use it too, with one unit prefix per guest (`forgejo_guest_relay_unit_prefix`).

## Settings

```yaml
forgejo_guest_relays:
  - name: build_guest                          # a-z, 0-9, _
    bridge: virbr-build                        # the network's bridge
    guard_table: guard_virbr_build             # the network's nftables table, as whatever made the network names it
    listen_address: 192.0.2.33                 # the host's address on the bridge
    client: 192.0.2.34/32                      # the one guest
    port: 13300                                # above 1024
```

| Variable | Default | Meaning |
| :--- | :--- | :--- |
| `forgejo_guest_relay_state` | `present` | `absent` removes the units and the guard rules, and the helper only when no other installed unit calls it. |
| `forgejo_guest_relays` | `[]` | The networks, as above. |
| `forgejo_guest_relay_upstream` | `forgejo_bind_ip:forgejo_http_port` | Forgejo's loopback front, or the SSH of another guest, see below. |
| `forgejo_guest_relay_upstream_container` | `""` | The Docker container that publishes the upstream's port, see below. |
| `forgejo_guest_relay_unit_prefix` | `cookscodeinc-forgejo-guest-relay` | Prefix of the unit names. |
| `forgejo_guest_relay_guard_service` | `""` | The systemd service that loads the networks' guards at boot. |
| `forgejo_guest_relay_guard_helper` | `/opt/cookscodeinc-forgejo-guest-relay/guest_relay_guard.py` | The guard helper. |

## What it keeps, per network

| Piece | Where |
| :--- | :--- |
| Listener bound to the bridge (`BindToDevice`) | `<prefix>-<name>.socket` |
| Backend: `systemd-socket-proxyd` to the loopback front, dynamic user, no capabilities, read-only system, IP filter admitting only the guest and loopback | `<prefix>-<name>.service` |
| Two tagged rules in the network's guard: guest to `listen_address:port`, and the replies | tags `guest-relay-<name>-request` and `guest-relay-<name>-reply` |

and once per host: `<prefix>-guards.service`, which adds the rules again at boot after the saved guards are loaded
(`forgejo_guest_relay_guard_service`), and `<prefix>-listeners.service`, which starts each listener at boot once
its bridge has its address (a bridge that is not up does not stop the others).

List both tags in the network's `libvirt_network_guard_extra_comments`, so its guard checks accept them (the same
as for `cookscodeinc.utils.egress_proxy`).

Several sets of relays can be installed side by side, each with its own `forgejo_guest_relay_unit_prefix`; they
share the guard helper. `absent` removes one set and keeps the helper while another set's `-guards.service` in
`forgejo_guest_relay_unit_dir` still calls it. The last set removed takes the helper and its empty folder with it.

**Name the guard service.** When a service loads the networks' guards at boot, set `forgejo_guest_relay_guard_service`
to it. Otherwise the relays' rules can be added too early, and a guest finds its relay closed after a restart.

The helper refuses any table that does not have the bridge's drop rules, and never touches a
rule that is not its own. The listener is confirmed by its socket (`ss`); the run makes no test connection from the
host.

## A container behind the upstream

Forgejo's own front is a program on the host, so the loopback address is all a relay needs. A port that Docker publishes
itself can be different: with Docker's `userland-proxy` off no program answers on `127.0.0.1:<port>`; the kernel turns
the connection to the container's address, and the relay's IP filter drops it. The relay listens, and every connection through it
times out.

`forgejo_guest_relay_upstream_container` names that container. Each run asks Docker for its networks and lets the backend reach their
IPv4 subnets too, so a container that is made anew with another address keeps working. When the container gets other networks,
run it again. The backend still opens the one upstream only. The run stops when the container does not run. Without the setting
nothing is asked, and the units stay as they are.

## From one guest into another, by SSH

Guests on guarded networks do not see each other. A relay whose upstream is the other guest's private address and port 22 is the one way
between them: `forgejo_guest_relay_upstream: "192.168.100.98:22"`. The backend may then reach that guest and no longer the loopback
address. It goes one way only, and the other guest still asks for a key. From the network only the relay's own guest gets in;
programs on the host reach the listener too, as they reach the other guest's port 22 already.

## In the guest

Forgejo is `http://<listen_address>:<port>/`: git over HTTP, the API and package downloads work at that address
with a sign-in.

**The container registry needs one more step.** Forgejo's registry answers every client with "get a token at
`<Forgejo's ROOT_URL>/v2/token`". With Forgejo on loopback that is `http://127.0.0.1:<forgejo port>/v2/token`, an
address inside the guest (with a name, [addresses.md](addresses.md), it is `https://<name>/v2/token`, which the guest has
to reach and trust), so a pull through the relay's address fails before the sign-in, whatever the credentials.
The guest therefore has to answer Forgejo's own address itself and forward it to
the relay, for example with a systemd socket on `127.0.0.1:<forgejo port>` and `systemd-socket-proxyd
<listen_address>:<port>`. The guest then uses

```
127.0.0.1:<forgejo port>/<owner>/<name>:<tag>
```

the same image name as on the Forgejo host. It is plain HTTP, so a container client has to allow that for this
address (a `registries.conf.d` entry with `insecure = true`, or `--tls-verify=false` with Podman and skopeo), and
it signs in with an account of its own ([package-reader.md](package-reader.md)).

## Not covered

Machines on the LAN: see [packages.md](packages.md), "Still to design".
