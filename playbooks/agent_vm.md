# Disposable Agent VM

Use the collection entry point with an explicit one-host inventory group
named agent_vm_hypervisors:

    ansible-playbook -i fixture.yml cookscodeinc.docker.agent_vm -K

Install the reviewed collection candidates before using this entry point.
Published collections of the same version may not contain these roles.
The inventory must supply the reviewed private IPv4 /28, a dated Ubuntu
image release and SHA-256 digest, and a dedicated fixture Ed25519 public
key without a comment. Keep its private key on the operator's controller.
Do not load production inventory or provider credentials.

The default execution validates the inputs and KVM device, then stops
without changing the host. Check mode also stops at this boundary.
Set agent_vm_create_approved to true explicitly for actual fixture
creation. The play installs host prerequisites, checks virt-install
support, verifies the image, checks guest collisions before creating a
guarded temporary network, and creates one fixture guest.

This is not an agent deployment. Verify SSH host identity via console,
host and LAN isolation, the live firewall policy and its behavior across
reloads, and guest addressing before installing anything else. The
fixture has no package-download egress. Offline packages or a separately
reviewed restricted route are required for the next stage. Do not attach
a second guest or use an untrusted workload. The network and guard are
temporary; do not restart or reuse the guest without re-verification.
Existing network and guest collisions fail closed. No automatic cleanup
or adoption is performed after partial failure.

## Trusted lifecycle lab

The default Ubuntu guest remains 24.04. The matching utility collection
candidate must support the selected release and explicit CPU policy.
Use a dedicated inventory and set these variables for a trusted nested
hypervisor lab:

```yaml
agent_vm_ubuntu_version: "22.04"
agent_vm_nested_virtualization: true
agent_vm_vcpus: 4
agent_vm_memory_mib: 16384
agent_vm_disk_gib: 64
```

Select the matching dated Canonical image release and reviewed digest.
The role verifies the signed manifest before use. Nested KVM requires
the physical host to expose hardware virtualization and have nesting
already enabled; the playbook never changes kernel module settings.
Ordinary worker fixtures default to nested virtualization disabled.
Verify the effective guest CPU features, clean cloud initialization,
and actual nested KVM execution before testing the lifecycle. The lab
has no package egress; stage verified prerequisites separately.
A nested lab is not production isolation approval.

## Automated offline lab bootstrap

After the outer fixture has passed host identity, cloud initialization
and isolation acceptance, use the separate entry point
`cookscodeinc.docker.agent_vm_lab` with one host in
`agent_vm_labs`. Supply the verified guest product UUID and the
controller-staged authenticated package manifest, baseline and archives.

```yaml
agent_vm_lab_install_approved: false
agent_vm_lab_uuid: "<reviewed guest UUID>"
agent_vm_lab_bundle_dir: "<controller offline bundle directory>"
agent_vm_lab_baseline: "<controller baseline package database>"
agent_vm_lab_manifest_sha256: "<trusted manifest SHA-256>"
```

Use the dedicated fixture SSH key and an independently verified
known-hosts file. Keep strict host-key checking enabled. Do not enable
agent forwarding, use the production inventory, or target the physical
hypervisor. Set the installation approval explicitly only after
reviewing the fixture. The playbook verifies the KVM guest identity,
hardware and absence of default routes, then invokes the Pkgs Libvirt
role's offline installation path. It starts the lab's Libvirt daemon,
checks the local connection, executes a small networkless KVM-only boot
probe with a temporary read-only boot image, and reports versions.
No emulation fallback or persistent inner disk is used. An exit from
the boot probe demonstrates execution of inner guest instructions; it
does not establish a full inner Linux boot or firewall lifecycle
acceptance. Package maintainer scripts may start lab services and create
a default internal network. Do not weaken the outer firewall or give
the lab package-download egress.

### One-command connected-controller preparation

For a new isolated lab, the combined lifecycle can verify the signed image,
extract its package baseline read-only, resolve authenticated offline
packages and define the disconnected guest. Add a local controller to the
private inventory and opt in to each authorized stage:

```yaml
all:
  children:
    agent_vm_image_controllers:
      hosts:
        localhost:
          ansible_connection: "local"
          agent_vm_prepare_offline_approved: false
          agent_vm_prepare_workspace: "/path/to/private/workspace"
          agent_vm_prepare_image_release: "<reviewed YYYYMMDD>"
          agent_vm_prepare_image_sha256: "<reviewed signed SHA-256>"
    agent_vm_labs:
      hosts:
        example-lab:
          ansible_host: "<private isolated lab address>"
          ansible_connection: "ssh"
          agent_vm_lab_uuid: "<reviewed lab product UUID>"
          agent_vm_use_prepared_image: true
          agent_vm_lab_install_approved: false
          agent_vm_inner_action: "present"
          agent_vm_inner_approved: false
          agent_vm_inner_ssh_public_key: "<dedicated Ed25519 public key>"
```

Use verified SSH host keys, a trusted local Ubuntu controller and authorized
privilege escalation. The image preparation stage is disabled by default.
When approved it installs the optional image inspection tools via Pkgs,
verifies the signed release through Utils and exports the exact image and
package baseline to the private normal-user workspace. When selected, the
subsequent lab and inner guest stages consume the same-run export.
No internet access is granted to the isolated lab. A mismatched existing
package baseline stops rather than upgrading packages; use the retained
accepted bundle for repeat installations or disable installation on an
already prepared lab. No existing fixture is destroyed unless a separately
approved, UUID-bound rebuild or teardown is requested. The outer lab and
its network isolation must already have been accepted.

### Optional automatic offline package preparation

The lab playbook can prepare the authenticated offline archives using the
public Pkgs role on the connected controller. Set:

```yaml
agent_vm_lab_auto_prepare: true
agent_vm_lab_workspace: "/path/to/private/controller-workspace"
agent_vm_lab_baseline: "/path/to/verified-dpkg-status"
agent_vm_lab_baseline_sha256: "<independently reviewed baseline SHA-256>"
```

The workspace must already exist with mode 0700, and the baseline must be
the private, independently verified Ubuntu 22.04 amd64 image package
database. The controller needs APT, dpkg tools, gpgv and the official
Ubuntu archive keyring. No private agent scripts or package egress
from the isolated guest are needed. The role reports the retained bundle
and manifest digest; disable automatic preparation and use those values
for subsequent runs against the same baseline. An incompatible or stale
baseline stops without permitting upgrades or removals.

## Disconnected inner fixture lifecycle

For an already isolated lab, the combined entry point optionally
installs the authenticated offline prerequisites and then manages the
inner fixture using the same private inventory:

```shell
ansible-playbook -i inventory.yml cookscodeinc.docker.agent_vm_lifecycle
```

Lab package installation and fixture changes have separate approval
variables and default to disabled. First establish trusted outer lab
isolation and SSH host identity; this entry point never creates or
replaces the outer lab or its firewall.

For fixture management without a package installation stage, use:

```shell
ansible-playbook -i inventory.yml cookscodeinc.docker.agent_vm_inner
```

Set the following in your own private inventory (example values are
placeholders; use your independently verified lab and image identity).
No files from an AI agent workspace are needed by this entry point.

```yaml
agent_vm_lab_uuid: "<reviewed lab product UUID>"
agent_vm_inner_action: "present"
agent_vm_inner_approved: false
agent_vm_inner_name: "agent-disposable"
agent_vm_inner_image_file: "/path/to/verified-ubuntu-image.img"
agent_vm_inner_image_sha256: "<reviewed signed SHA-256>"
agent_vm_inner_ssh_public_key: "<dedicated Ed25519 public key without comment>"
agent_vm_inner_vcpus: 2
agent_vm_inner_memory_mib: 2048
agent_vm_inner_disk_gib: 16
agent_vm_inner_uuid: "<reviewed existing domain UUID for inspect or retirement>"
```

Prepare the image using the Utils cloud image role on a connected
trusted system; this entry point checks the supplied signed-image digest
and copies the verified bytes into a dedicated cache without replacement.
The isolated lab never downloads packages or images. Use its existing
strict SSH host-key verification and authorized privilege escalation.

The default action is inspect. Supply the expected existing guest UUID
for inspection, teardown, or rebuild. Inspection is read-only. Present,
teardown, and rebuild require explicit approval and do nothing in check
mode. Rebuild verifies source and tooling first, retires the exact stopped
fixture, then creates a fresh inactive definition. It never restarts the
outer lab, attaches a network, boots a guest, or removes shared source
images. Existing foreign or incomplete fixtures fail closed; only
exclusive management of the isolated lab is supported. A new UUID is
reported after successful creation. Record it in private inventory.
The package and utility collections must contain the corresponding
offline prerequisites and lifecycle interfaces. Existing published
1.0.0 releases may not contain them; use matching reviewed candidates.

### Bounded boot acceptance

After the inactive definition is accepted, record its exact UUID in the
private inventory. Run the public inner lifecycle with
`agent_vm_inner_action: "boot"` and separately set
`agent_vm_inner_boot_approved: true`. Creation or rebuild approval does
not authorize boot. Match the existing CPU, memory and disk sizes and
keep the lab's pinned host identity and isolated network settings.
The role performs fresh stopped-domain and standalone disk checks,
observes bounded serial cloud-init completion and the expected login
prompt without sending input, requests graceful ACPI shutdown and
verifies the stopped state. The optional observation and shutdown
timeouts default to 300 and 90 seconds, respectively
(`agent_vm_inner_boot_timeout`, `agent_vm_inner_shutdown_timeout`).
A missing marker or shutdown timeout fails acceptance, with no forced
stop or worker execution. A timeout may leave the isolated guest
running; preserve it for explicitly reviewed recovery. No provider
credentials, host mounts, network attachment or agent login are added.


### Fixed offline worker acceptance

On an empty isolated lab, use `agent_vm_inner_action: "worker_probe"`
with `agent_vm_inner_worker_probe_approved: true` and a fresh unique
64-character lowercase hexadecimal `agent_vm_inner_worker_probe_nonce`.
Supply the same verified source and bounded guest sizing inputs as for
normal preparation. This action refuses an occupied lab before copying
the source or preparing storage. It does not retire any guest. The
public role defines a new standalone disconnected guest, then observes
the fixed unprivileged computation and graceful shutdown of that exact
new domain. It reports `fixed_worker_probe_verified` only after matching
the expected run-specific serial marker, boot and shutdown evidence.
The stopped fixture is retained for inspection. Do not automatically
rerun or retire failed fixtures; use separate scoped retirement approval.
The existing accepted boot fixture remains untouched. This is a fixed
trusted-image test, not a general execution adapter or proof against
malicious guests. No provider credentials or real project code are used.
