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
