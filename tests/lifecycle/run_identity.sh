#!/usr/bin/env bash
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
# Exercise cookscodeinc.docker.forgejo (ci_guest_identity entry point) against fake guests (fake ssh enforcing
# authorized_keys). Four runs of the play; in each, every machine makes its own next step (machines.sh):
#   by-key        bootstrap with a key file, repeat, rotate, absent
#   by-inventory  bootstrap through the previous inventory, previous access refused, extra keys and host key, connect
#   old-access    a previous access that still logs in: refused, revoked, proven refused, also after a connection that broke off
#   the others    one refusal each
set -euo pipefail
umask 077
REPO=${1:?collection checkout}
T=$(mktemp -d "${TMPDIR:-/tmp}/identity.XXXXXX")
trap 'rm -rf "$T"' EXIT
# shellcheck source=tests/lifecycle/machines.sh
. "$(dirname "$0")/machines.sh"
mkdir -p "$T/old"
ssh-keygen -q -t ed25519 -N '' -C bootstrap -f "$T/old/bootstrap"
ssh-keygen -q -t ed25519 -N '' -C stranger -f "$T/stranger"
machine by-key 192.0.2.10
machine by-inventory 192.0.2.11
machine no-access 192.0.2.12
machine old-access 192.0.2.13
machine key-gone 192.0.2.14
machine no-host 192.0.2.15
authorized_keys() { echo "$T/guests/${ADDRESS[$1]}/home/.ssh/authorized_keys"; }
for name in by-key by-inventory no-access; do cat "$T/old/bootstrap.pub" "$T/stranger.pub" > "$(authorized_keys $name)"; done
# The previous inventory of a machine (address), as the guest was reached before.
previous_inventory() {
  cat > "$T/old/$1.json" <<EOF
{"ci": {"hosts": {"forgejo-ci-runner": {"ansible_host": "${ADDRESS[$1]}", "ansible_user": "fixture-admin",
 "ansible_python_interpreter": "$(command -v python3)", "ansible_ssh_private_key_file": "$T/old/bootstrap",
 "ansible_become": true}}}}
EOF
}
previous_inventory by-inventory
previous_inventory old-access
previous_inventory key-gone
printf '[defaults]\nhost_key_checking = False\n' > "$T/old/ansible.cfg"
# One include per entry point: a tasks_from with a variable in it is worked out once for all machines of a run.
cat > "$T/play.yml" <<'EOF'
- hosts: guests
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: cookscodeinc.docker.forgejo
        tasks_from: ci_guest_identity
      when: entry is not defined
    - ansible.builtin.include_role:
        name: cookscodeinc.docker.forgejo
        tasks_from: "ci_guest_identity/connect"
      when: entry | default('') == 'connect'
EOF
# Imported with a condition, as ansible-config's site.yml imports apps.yml (`when: apps | bool`): that condition
# reaches every task, so a meta: reset_connection anywhere in the roles would warn.
printf -- '- name: "Entry point"\n  ansible.builtin.import_playbook: play.yml\n  when: true\n' > "$T/site.yml"
fp() { ssh-keygen -lf "$1" | cut -d' ' -f2; }
# The fingerprints of the keys a machine's user accepts, and of the given public key files, in the same form.
ak() { while read -r t k _; do printf '%s %s\n' "$t" "$k" > "$T/x.pub"; fp "$T/x.pub"; done < "$(authorized_keys "$1")" | sort | tr '\n' ' '; }
fps() { for file; do fp "$file"; done | sort | tr '\n' ' '; }
managed() { echo "$T/ctl/$1/admin_ed25519"; }
only_managed() { [[ "$(ak "$1")" == "$(fps "$(managed "$1").pub")" ]] || fail "$1, authorized_keys: $(ak "$1")"; }
refused_access() {  # the previous access as a key file and as an inventory
  echo "\"forgejo_ci_guest_identity_refused_access\": [{\"key_file\": \"$T/old/bootstrap\"},
    {\"inventory\": \"$T/old/$1.json\", \"host\": \"forgejo-ci-runner\", \"config\": \"$T/old/ansible.cfg\"}]"
}
by_key="{\"forgejo_ci_guest_identity_bootstrap_key_file\": \"$T/old/bootstrap\"}"

echo "== run 1: new guests"
ask by-key "$by_key"
ask by-inventory "{\"forgejo_ci_guest_identity_bootstrap_inventory\": \"$T/old/by-inventory.json\",
  \"forgejo_ci_guest_identity_bootstrap_host\": \"forgejo-ci-runner\",
  \"forgejo_ci_guest_identity_bootstrap_config\": \"$T/old/ansible.cfg\"}"
ask no-access
run
echo "= bootstrap with a key file: managed key authorized, every other key revoked"
ok by-key
only_managed by-key
[[ $(stat -c %a "$T/ctl/by-key") == 700 && $(stat -c %a "$(managed by-key)") == 600 ]] || fail "modes"
grep -q '^192.0.2.10 ssh-ed25519 ' "$T/ctl/by-key/known_hosts" || fail "known_hosts"
echo "= bootstrap through the previous inventory (+ansible.cfg), become in it is ignored"
ok by-inventory
only_managed by-inventory
echo "= no bootstrap configured: stops with the instruction"
failed no-access
said no-access 'Set forgejo_ci_guest_identity_bootstrap_inventory and'
[[ "$(ak no-access)" == "$(fps "$T/old/bootstrap.pub" "$T/stranger.pub")" ]] || fail "guest changed"

echo "== run 2: guests that have their managed key"
copy_machine by-key old-access
cat "$T/old/bootstrap.pub" "$T/stranger.pub" "$(managed old-access).pub" > "$(authorized_keys old-access)"
copy_machine by-key key-gone
ask by-key "$by_key"
ask by-inventory "{$(refused_access by-inventory)}"
ask old-access "{\"entry\": \"connect\", $(refused_access old-access)}"
ask key-gone "{\"forgejo_ci_guest_identity_refused_access\": [{\"key_file\": \"$T/old/missing\"}]}"
ask no-host '{"forgejo_ci_guest_identity_refused_access": [{"inventory": "/x"}]}'
run
echo "= repeat: no change, no bootstrap"
unchanged by-key
echo "= present proves the previous access refused: key file and inventory"
unchanged by-inventory
said by-inventory 'The previous administrator access is refused'
echo "= a previous access that still logs in fails the run"
failed old-access
said old-access 'was not refused by old-access'
echo "= a previous access whose key file is gone cannot be proven refused"
failed key-gone
said key-gone 'cannot be proven refused'
echo "= a refused access needs a key file or an inventory with its host"
failed no-host
said no-host 'each refused access'

echo "== run 3: another managed key, other settings"
old=$(fp "$(managed by-key).pub")
sed -i 's/ssh-ed25519 .*/ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB/' \
  "$T/ctl/by-inventory/known_hosts"
ask by-key '{"forgejo_ci_guest_identity_rotate": true}'
ask by-inventory "{\"forgejo_ci_guest_identity_extra_authorized_keys\": [\"$(cat "$T/stranger.pub")\"],
  \"forgejo_ci_guest_identity_host_key\": \"$(cut -d' ' -f1,2 "$T/hostkey.pub")\"}"
ask old-access "{$(refused_access old-access)}"
run
echo "= rotate: new key, old key revoked"
ok by-key
[[ $(fp "$(managed by-key).pub") != "$old" ]] || fail "key not rotated"
only_managed by-key
[[ ! -e "$(managed by-key).next" ]] || fail "next key left"
echo "= extra authorized keys stay"
ok by-inventory
[[ "$(ak by-inventory)" == "$(fps "$(managed by-inventory).pub" "$T/stranger.pub")" ]] || fail "extras: $(ak by-inventory)"
echo "= a wrong pinned host key is replaced by the one in the settings"
grep -q "$(cut -d' ' -f2 "$T/hostkey.pub")" "$T/ctl/by-inventory/known_hosts" || fail "repin"
echo "= present revokes a previous access that still logged in, then proves it refused"
ok old-access
only_managed old-access

echo "== run 4: connect, and the end"
ask by-inventory '{"entry": "connect"}'
# Ansible whose connection breaks off before the guest has answered: the first time, or every time.
printf '#!/bin/sh\n[ -e "%s" ] || { : > "%s"; echo "Broken pipe" >&2; exit 4; }\nexec "%s" "$@"\n' \
  "$T/lost" "$T/lost" "$(command -v ansible)" > "$T/lost-once"
printf '#!/bin/sh\necho "Broken pipe" >&2\nexit 4\n' > "$T/lost-always"
chmod +x "$T/lost-once" "$T/lost-always"
ask old-access "{\"entry\": \"connect\", \"forgejo_ci_guest_identity_ansible_command\": \"$T/lost-once\", $(refused_access old-access)}"
ask key-gone "{\"entry\": \"connect\", \"forgejo_ci_guest_identity_ansible_command\": \"$T/lost-always\", $(refused_access key-gone)}"
ask by-key '{"forgejo_ci_guest_identity_state": "absent", "ansible_pipelining": false}'
run
echo "= connect entry point"
unchanged by-inventory
echo "= connect proves the previous access refused, too: key file and inventory"
unchanged old-access
[[ $(said_times old-access 'The previous administrator access is refused') == 2 ]] || fail "connect did not check both"
echo "= a connection that broke off is no answer: asked again, and judged when it never comes"
[[ -e "$T/lost" ]] || fail "the connection did not break off"
failed key-gone
said key-gone 'was not refused by key-gone'
echo "= absent without pipelining: revoked on the guest, files removed"
ok by-key
[[ ! -s "$(authorized_keys by-key)" ]] || fail "still authorized: $(ak by-key)"
[[ ! -e "$T/ctl/by-key" ]] || fail "identity dir left"

echo "== no reset_connection warning in any run (the roles use no meta: reset_connection)"
! grep -q 'does not support when conditional' "$T/all.log" || fail "reset_connection warning"
echo "ALL IDENTITY CHECKS PASSED"
