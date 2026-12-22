# forgejo role: ci_guest entry point

Creates the virtual machine a CI runner lives in, when it does not exist yet. `ci_runner` takes over and keeps an existing
guest; it never makes one. A second runner on a guest of its own adds CPU and memory for more jobs and keeps CI going
while the other guest is busy or down.

The guest is described once, by the `forgejo_ci_runner_*` settings the host part of `ci_runner` uses: name, guest and
network UUID, bridge, private `/28`, MAC, addresses, vCPUs, memory and disk. Choose both UUIDs yourself (for example with
`uuidgen`), so every setting that names the guest is known before it exists.

## What it does

It runs against the guest's inventory name. Host steps are delegated to `forgejo_ci_guest_kvm_host`, key steps to the
controller.

1. A guest with the name and UUID exists: nothing changes. Another guest with the name: the run stops.
2. `forgejo_ci_guest_create_approved` is not true: the run stops.
3. The disk at its full size must leave `forgejo_ci_guest_host_free_percent` of the host's image storage free.
4. The managed administrator key (`ci_guest_identity`) is made on the controller. The guest starts with only that key.
5. `cookscodeinc.utils` prepares the Ubuntu cloud image (checksum and Ubuntu's signature), the network without
   forwarding behind its own firewall guard, and the guest.
6. If a step fails, the network, guard and disk of this run are removed, so the next run starts clean. The same happens
   to what an interrupted run left. Anything that belongs to another guest or network stops the run unchanged.

The new network is not saved for host reboots by this entry point. Run the `ci_runner` host part next, in the host
lifecycle transaction: it adds the relay to Forgejo and keeps the network, guard and guest across reboots.

`ci_guest/engine` then installs the container engine on the guest (default `docker.io`) once its proxy works. The proxy is
used for that installation only. A guest that has the engine is not changed.

## Order for a new guest

1. `ci_guest`
2. `ci_runner`, host part (and the guest's package proxy, for example `cookscodeinc.utils.egress_proxy`)
3. `ci_guest_identity`
4. `ci_guest/engine`
5. `ci_image`, with `forgejo_ci_image_copy_from` when another guest has the images
6. `ci_runner`, guest part

## Example

```yaml
- name: "Create the second CI guest"
  hosts: "ci-runner-2"
  gather_facts: false
  tasks:
    - name: "Create the guest when it does not exist"
      ansible.builtin.include_role:
        name: "cookscodeinc.docker.forgejo"
        tasks_from: "ci_guest"
      vars:
        forgejo_ci_guest_kvm_host: "kvm.example.invalid"
        forgejo_ci_guest_create_approved: true
        forgejo_ci_guest_image_release: "20260101"
        forgejo_ci_guest_image_sha256: "<64 hex digits from Ubuntu's SHA256SUMS>"
        forgejo_ci_runner_guest_name: "agent-ci-2"
        forgejo_ci_runner_guest_uuid: "<uuid>"
        forgejo_ci_runner_network_uuid: "<another uuid>"
        forgejo_ci_runner_bridge: "virbr-ci2"
        forgejo_ci_runner_subnet: "192.168.100.32/28"
        forgejo_ci_runner_mac: "52:54:00:00:00:02"
        forgejo_ci_runner_guest_address: "192.168.100.34"
        forgejo_ci_runner_vcpus: 4
        forgejo_ci_runner_memory_mib: 8192
        forgejo_ci_runner_disk_gib: 40
```

## Role Variables

| Variable | Type | Description | Default |
| :--- | :--- | :--- | :--- |
| `forgejo_ci_guest_kvm_host` | str | Inventory name of the libvirt host (required). | `""` |
| `forgejo_ci_guest_create_approved` | bool | Create the guest when it does not exist. | `false` |
| `forgejo_ci_guest_ubuntu_version` | str | `22.04` or `24.04`. | `"22.04"` |
| `forgejo_ci_guest_image_release` | str | Release of the cloud image, `YYYYMMDD` (required). | `""` |
| `forgejo_ci_guest_image_sha256` | str | SHA-256 of that image (required). | `""` |
| `forgejo_ci_guest_host_free_percent` | int | Percent of the host's image storage that stays free with the disk at full size. | `15` |
| `forgejo_ci_guest_engine_packages` | list | `ci_guest/engine`: the container engine's packages. | `["docker.io"]` |
| `forgejo_ci_guest_package_proxy` | str | `ci_guest/engine`: proxy for them, `http://<address>:<port>`. | `""` |

The guest's own settings are in [ci_runner.md](ci_runner.md), the key's in [ci_guest_identity.md](ci_guest_identity.md).
