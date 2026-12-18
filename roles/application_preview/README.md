# Isolated application preview

Deploy an immutable, already loaded image on a dedicated approved KVM guest.
This role never provisions a VM, installs Docker, pulls images, exposes host
ports or accepts host mounts. The guest must have no default routes. Only a
guest-loopback TCP endpoint is created; workstation access requires an
authorized SSH forward through the existing guarded host-to-guest channel.
Use synthetic data only. Do not pass credentials in arguments.

The candidate must pass its HTTP probe before the active endpoint changes.
The previous container is retained stopped for rollback. Removal tears down
only exact labeled resources. Docker must already be installed and active
on the dedicated guest. The systemd relay survives guest service restarts,
not the loss of the host's transient network; host provisioning is separate.

## Role Variables

| Variable | Type | Default | Description |
| --- | --- | --- | --- |
| `application_preview_approved` | bool | `false` | Explicit dedicated guest deployment approval. |
| `application_preview_guest_uuid` | str | `""` | Exact approved guest product UUID. |
| `application_preview_alias` | str | `""` | Unique local application label. |
| `application_preview_image_id` | str | `""` | Immutable locally staged image ID. |
| `application_preview_revision` | str | `""` | Exact protected Forgejo source revision. |
| `application_preview_port` | int | `8080` | Container HTTP port. |
| `application_preview_relay_port` | int | `18080` | Guest loopback-only HTTP relay port. |
| `application_preview_health_path` | str | `"/"` | HTTP acceptance path. |
| `application_preview_health_status` | int | `200` | Expected health response status. |
| `application_preview_args` | list | `[]` | Non-secret application command arguments. |
| `application_preview_tmpfs` | list | `[]` | Private writable tmpfs directories (65534, 0700, 16 MiB, emptied on start) inside the read-only container. |
| `application_preview_state` | str | `"present"` | Present or absent managed runtime. |

