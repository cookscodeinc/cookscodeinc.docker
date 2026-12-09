# forgejo role: ci_runner entry point

The Forgejo Actions CI runner guest: an isolated libvirt guest, its network and guard, the relay that lets the guest
reach Forgejo, the package proxy listener, and one or more runner services on the guest, each with its own
registration, labels and job capacity.

The role has two parts, run in this order (`forgejo_ci_runner_part`):

- `host`, on the libvirt host, with become: checks Forgejo, the guest's libvirt, host and network identities and the
  guest's size; starts what a host reboot stopped; keeps the relay units (a listener bound to the bridge and a
  sandboxed, loopback-only backend) and the relay's two tagged accept rules in the guest's guard; re-applies the
  package proxy's rules with its own helper; restarts a listener that is missing; saves the network, guard and guest
  autostart for host reboots; and proves both listeners and the guest's SSH port.
- `guest`, on the guest over its Ansible-managed key (`cookscodeinc.ai.ci_guest_identity`, entry point `connect`):
  keeps the pinned runner binary, the runner account, and each runner's configuration, service and registration;
  then proves every present runner registered and online in Forgejo. Registration and the proof run on
  `forgejo_ci_runner_forgejo_host` with a one-run administrator session (`the admin_session entry point`),
  closed in every case.

## Takeover

The role takes over an existing guest in place. It never creates, re-keys, replaces or resizes a guest, and never
registers a runner that already has a configuration on the guest: an existing configuration keeps its registration
(UUID and token). A runner with no configuration is registered once; if Forgejo already has that name, the run stops.

`forgejo_ci_runner_change_guard` makes a takeover provable: when it lists settings (for example `runner.capacity`),
the run stops before any change if anything else in an existing runner's configuration, a runner unit or the relay
units would change. The run prints the names (never the values) of the settings that change.

## Capacity and runner count

`forgejo_ci_runner_capacity` is the number of jobs each runner runs at the same time; `forgejo_ci_runner_runners`
lists the runners, each with its own registration and optionally its own `capacity`, `labels`, `privileged`, `unit`,
`config` and `home`. Size the capacity to the guest: every job runs in its own container on the guest's container engine and
shares its vCPUs and memory. `forgejo_ci_runner_vcpus` and `forgejo_ci_runner_memory_mib` record the size the capacity
was planned for; the run stops when the guest has another size.

A changed configuration restarts that runner; running jobs get `forgejo_ci_runner_shutdown_timeout` to finish.

## Privileged runners

Job containers are unprivileged. A runner with `privileged: true` runs its jobs in privileged containers, for
builds that need their own sandbox, such as `flatpak-builder` (bubblewrap needs user namespaces). Such a job can
take over the CI guest, never the host: the guest stays behind its network guard. Give a privileged runner labels
of its own, used only by the workflows that need it; the role stops when a privileged and an unprivileged runner
share a label, so an ordinary job can never land in a privileged container.

## Host lifecycle transaction

Starting the guest, recovering its network and saving the network and guard for reboots go through
`cookscodeinc.utils.libvirt_network` and `cookscodeinc.utils.libvirt_guest`, which act only when the caller holds the
host's libvirt lifecycle lock (`/run/cookscodeinc-libvirt-lifecycle/host.lock`), as a boot-time VM recovery does.
A plain run against a running, saved guest needs none of these steps. When one is needed and the lock is not held,
the run stops before any change and says so.

## Removal

`absent` removes the relay (units and its two guard rules), every listed runner (service, configuration, state and
Forgejo registration), the runner binary and the account. `teardown` does the same. The guest, its disk and its
network are kept: other packages run on the same guest (its administrator key, its CI images), and
`cookscodeinc.utils.libvirt_guest` retires only disposable network-less guests.

## Example

```yaml
- hosts: ci_runner_hosts
  tasks:
    - ansible.builtin.include_role:
        name: cookscodeinc.docker.forgejo (ci_runner entry point)
      vars:
        forgejo_ci_runner_part: host
- hosts: ci_runner_guests
  tasks:
    - ansible.builtin.include_role:
        name: cookscodeinc.ai.ci_guest_identity
        tasks_from: connect
    - ansible.builtin.include_role:
        name: cookscodeinc.docker.forgejo (ci_runner entry point)
      vars:
        forgejo_ci_runner_part: guest
        forgejo_ci_runner_capacity: 2
        forgejo_ci_runner_runners:
          - name: ci-runner-1
```

Every option is in `meta/argument_specs.yml`.
