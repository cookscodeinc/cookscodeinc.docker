# Isolated application preview

Deploy an immutable, already loaded image on a dedicated approved KVM guest.
This role never provisions a VM, installs Docker, pulls images, exposes host
ports or accepts host mounts other than the secret files below. The guest must have no default routes. Only a
guest-loopback TCP endpoint is created; workstation access requires an
authorized SSH forward through the existing guarded host-to-guest channel.
Use synthetic data only. Do not pass credentials in arguments: a password goes into
`application_preview_secret_files`. Each entry is written on the guest into a folder that only
root can open, and mounted read only at its path. That file is the only place where the value is:
it is in no image, log, state file, temporary file or command line. A changed value starts a new
container, as every other changed setting does.

```yaml
application_preview_args: ["--password-file", "/run/app/password"]
application_preview_secret_files:
  - path: "/run/app/password"
    value: "{{ vault_example_app_password }}"
```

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
| `application_preview_secret_files` | list | `[]` | Files with a secret, each `{path, value}`: mounted read only at `path` in the container. |
| `application_preview_state` | str | `"present"` | Present or absent managed runtime. |

## Building a preview from source

`files/app_preview/stage_guest.py` builds an application's image from a source archive inside the guest and promotes it
with the same runtime manager this role installs. Nothing is pulled: each application's Dockerfile must build `FROM`
exactly the pinned base image already loaded in the guest. It keeps the last three revisions for a rollback.

It works on any isolated guest with Docker. Install it as root with the runtime manager, from this role's `files/`, and
list the applications in `/etc/cookscodeinc-app-preview/stage.json`:

```sh
install -d -m 0755 /opt/cookscodeinc-application-preview /opt/cookscodeinc-app-preview /etc/cookscodeinc-app-preview
install -d -m 0700 /etc/cookscodeinc-application-preview /var/lib/cookscodeinc-app-preview
install -m 0755 application_preview.py /opt/cookscodeinc-application-preview/
install -m 0755 app_preview/stage_guest.py /opt/cookscodeinc-app-preview/
```

```json
{
  "base_reference": "python:3.11-slim@sha256:<digest>",
  "base_tag": "python:3.11-slim",
  "base_layers": ["sha256:<layer>"],
  "apps": [
    {"alias": "example-app", "image": "example-org/example-app", "port": 8080, "relay_port": 18080,
     "health_path": "/", "health_status": 200, "args": []}
  ]
}
```

Send it one JSON line and then the source archive (`tar.gz` with one top folder) on standard input:

```sh
{ echo "{\"action\": \"deploy\", \"alias\": \"example-app\", \"revision\": \"$REVISION\", \"size\": $(stat -c %s source.tar.gz)}"
  cat source.tar.gz; } | python3 -I /opt/cookscodeinc-app-preview/stage_guest.py
```

`{"action": "status"}` and `{"action": "rollback"}` take the same `alias`. An application may also set `dockerfile`
(default `docker/Dockerfile`), `tmpfs`, `site_artifact: "pages"` (a built site sent after the source, unpacked to
`_site/`), `extra_paths` (more built sites, each unpacked to its own path), `data` (a folder of the source archive, or
samples when a revision has none, read only at a path in the container) and `secret_files` (the paths of the secret
files; the files themselves are on the guest, as above). The program's own header describes the input.

This role does not make the guest, its network or a timer that sends it every green revision: that is the work of
whatever makes the machine.

`tests/test_app_preview.py` tests the build program, `tests/test_application_preview.py` the runtime manager.

## Example

```yaml
- name: "Deploy an application preview"
  ansible.builtin.include_role:
    name: "cookscodeinc.docker.application_preview"
```

Set `application_preview_approved`, `application_preview_guest_uuid` and `application_preview_alias` in the
inventory first: the role deploys an already loaded image on a dedicated approved KVM guest and stops on any
other machine.

The collection ships a play for this role. Run it, and remove the role's work again:

```shell
ansible-playbook cookscodeinc.docker.application_preview -K
ansible-playbook cookscodeinc.docker.application_preview -K -e "application_preview_state=absent"
```
