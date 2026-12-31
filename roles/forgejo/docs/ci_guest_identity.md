# forgejo role: ci_guest_identity entry point

Ansible owns a CI guest's administrator SSH key from start to end: it generates the key, authorizes it, rotates it
and revokes it. Nobody copies a key by hand.

The role runs against the guest host. The key and the guest's pinned host key stay on the controller, in an
operator-owned directory (default `~/.ssh/cookscodeinc/<guest>/`, mode 0700). Only `ssh-keygen` and `ansible.builtin`
modules are used.

## Lifecycle

- `present`
  1. pins the guest host key (`forgejo_ci_guest_identity_host_key`, or read once over the network);
  2. generates `admin_ed25519` if it is missing;
  3. when that key cannot log in yet, authorizes it once through the guest's previous administrator access
     (`forgejo_ci_guest_identity_bootstrap_*`) and proves it;
  4. checks the guest UUID (when set) and rotates when asked (`forgejo_ci_guest_identity_rotate`) or when the key is
     older than `forgejo_ci_guest_identity_max_age_days`. A rotated key is authorized next to the old one and proven
     before the old one goes;
  5. writes the guest user's `authorized_keys` as exactly this key plus `forgejo_ci_guest_identity_extra_authorized_keys`.
     That revokes the bootstrap access and every other key.
- `absent` (and `teardown`, which is the same) revokes the key on the guest (if it can still log in) and removes the key files, the pinned host
  key and the directory when it is empty. Afterwards only the extra keys can administer the guest.
- Entry point `connect` (`tasks_from: connect`) sets the guest's connection to the managed key without changes.
  Run it before other roles on the guest (for example the entry point `ci_image`), also when uninstalling.

The bootstrap is used only while the managed key is not yet authorized. Point it at the inventory that reached
the guest before (`forgejo_ci_guest_identity_bootstrap_inventory` + `_host`, optionally `_config`, `_vars_file`,
`_vault_password_file`) or at a private key (`forgejo_ci_guest_identity_bootstrap_key_file`). It must log in as
`forgejo_ci_guest_identity_guest_user`; `become` from that inventory is ignored. After the first successful run the
bootstrap settings can be removed.

Acceptance check on every run (also `connect` and `absent`): after the managed key works, each previous
administrator access in `forgejo_ci_guest_identity_refused_access` (and the bootstrap access, when set) is tried and must
be refused with "Permission denied". Each item is `{key_file: ...}` or `{inventory: ..., host: ...}` with
optional `config`, `vars_file` and `vault_password_file`. The run fails if a previous access still logs in, if
its key file or inventory no longer exists (nothing to prove), or if ssh cannot load the key.

## Example

```yaml
- name: "Manage the CI guest administrator key"
  hosts: "ci_runner_guests"
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: "cookscodeinc.docker.forgejo"
        tasks_from: "ci_guest_identity"
      vars:
        forgejo_ci_guest_identity_guest_uuid: "00000000-0000-0000-0000-000000000000"
```

## Role Variables

| Variable | Type | Description | Default |
| :--- | :--- | :--- | :--- |
| `forgejo_ci_guest_identity_state` | str | `present`, `absent` or `teardown` (same as `absent`). | `present` |
| `forgejo_ci_guest_identity_rotate` | bool | Rotate the key on this run. | `false` |
| `forgejo_ci_guest_identity_max_age_days` | int | Rotate when the key is older than this (0 = never). | `0` |
| `forgejo_ci_guest_identity_guest_name` | str | Guest name (key directory and comment). | `inventory_hostname` |
| `forgejo_ci_guest_identity_guest_address` | str | Address the controller uses. | `ansible_host` |
| `forgejo_ci_guest_identity_guest_port` | int | SSH port. | `22` |
| `forgejo_ci_guest_identity_guest_user` | str | Administrator account on the guest. | `fixture-admin` |
| `forgejo_ci_guest_identity_guest_uuid` | str | Expected hypervisor UUID; checked when set. | `""` |
| `forgejo_ci_guest_identity_host_key` | str | Known host key `ssh-ed25519 AAAA…`; empty reads it once. | `""` |
| `forgejo_ci_guest_identity_dir` | str | Operator-owned key directory on the controller. | `~/.ssh/cookscodeinc/<guest>` |
| `forgejo_ci_guest_identity_key_name` | str | Private key file name. | `admin_ed25519` |
| `forgejo_ci_guest_identity_key_comment` | str | Comment on the guest. | `cookscodeinc-<guest>-admin` |
| `forgejo_ci_guest_identity_extra_authorized_keys` | list | Other public keys that stay authorized. | `[]` |
| `forgejo_ci_guest_identity_ssh_extra_args` | list | Extra ssh arguments (for example a ProxyJump option). | `[]` |
| `forgejo_ci_guest_identity_connect_timeout` | int | SSH connect timeout in seconds. | `10` |
| `forgejo_ci_guest_identity_bootstrap_inventory` | str | Inventory that reached the guest before. | `""` |
| `forgejo_ci_guest_identity_bootstrap_host` | str | The guest's name in that inventory. | `""` |
| `forgejo_ci_guest_identity_bootstrap_config` | str | Its ansible.cfg. | `""` |
| `forgejo_ci_guest_identity_bootstrap_vars_file` | str | Its extra vars file. | `""` |
| `forgejo_ci_guest_identity_bootstrap_vault_password_file` | str | Vault password file for it. | `""` |
| `forgejo_ci_guest_identity_bootstrap_key_file` | str | Or a private key that logs in as the guest user. | `""` |
| `forgejo_ci_guest_identity_refused_access` | list | Previous accesses every run must prove refused (`key_file`, or `inventory` + `host` with optional `config`, `vars_file`, `vault_password_file`). | `[]` |
| `forgejo_ci_guest_identity_ansible_command` | str | `ansible` for the bootstrap. | next to the running Python, else PATH |
