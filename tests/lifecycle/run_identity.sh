#!/usr/bin/env bash
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
# Exercise cookscodeinc.docker.forgejo (ci_guest_identity entry point) against a fake guest (fake ssh enforcing authorized_keys).
set -euo pipefail
umask 077
REPO=${1:?collection checkout}
H=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d "${TMPDIR:-/tmp}/identity.XXXXXX")
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/coll/ansible_collections/cookscodeinc" "$T/guest/.ssh" "$T/ctl" "$T/old"
ln -s "$REPO" "$T/coll/ansible_collections/cookscodeinc/docker"
export PATH="$H/bin:$PATH" FAKE_GUEST_HOME="$T/guest" FAKE_GUEST_ADDR=192.0.2.10 FAKE_SSH_LOG="$T/ssh.log"
export ANSIBLE_COLLECTIONS_PATH="$T/coll" ANSIBLE_PIPELINING=1 ANSIBLE_SSH_TRANSFER_METHOD=piped
export ANSIBLE_NOCOLOR=1 ANSIBLE_RETRY_FILES_ENABLED=0 ANSIBLE_LOCAL_TEMP="$T/atmp" ANSIBLE_SSH_CONTROL_PATH_DIR="$T/cp"
ssh-keygen -q -t ed25519 -N '' -C hostkey -f "$T/hostkey"; export FAKE_HOST_KEY="$T/hostkey.pub"
ssh-keygen -q -t ed25519 -N '' -C bootstrap -f "$T/old/bootstrap"
ssh-keygen -q -t ed25519 -N '' -C stranger -f "$T/stranger"
reset_guest() { cat "$T/old/bootstrap.pub" "$T/stranger.pub" > "$T/guest/.ssh/authorized_keys"; }
reset_guest
cat > "$T/inv.yml" <<EOF
all:
  children:
    guests:
      hosts:
        fake-ci-guest:
          ansible_host: 192.0.2.10
          ansible_python_interpreter: $(command -v python3)
          forgejo_ci_guest_identity_dir: $T/ctl/fake-ci-guest
          forgejo_ci_guest_identity_ansible_command: $(command -v ansible)
EOF
cat > "$T/old/inventory.json" <<EOF
{"ci": {"hosts": {"forgejo-ci-runner": {"ansible_host": "192.0.2.10", "ansible_user": "fixture-admin",
 "ansible_python_interpreter": "$(command -v python3)", "ansible_ssh_private_key_file": "$T/old/bootstrap",
 "ansible_become": true}}}}
EOF
printf '[defaults]\nhost_key_checking = False\n' > "$T/old/ansible.cfg"
cat > "$T/play.yml" <<'EOF'
- hosts: guests
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: cookscodeinc.docker.forgejo
        tasks_from: "{{ 'ci_guest_identity' if (entry | default('main')) == 'main' else 'ci_guest_identity/' ~ entry }}"
EOF
# Imported with a condition, as ansible-config's site.yml imports apps.yml (`when: apps | bool`): that condition
# reaches every task, so a meta: reset_connection anywhere in the roles would warn.
printf -- '- name: "Entry point"\n  ansible.builtin.import_playbook: play.yml\n  when: true\n' > "$T/site.yml"
run() { local r=0; ansible-playbook -i "$T/inv.yml" "$T/site.yml" "$@" > "$T/out.log" 2>&1 || r=1
  cat "$T/out.log" >> "$T/all.log"; [[ $r == 0 ]] || { tail -40 "$T/out.log"; return 1; }
  grep -E '^fake-ci-guest +:' "$T/out.log"; }
fp() { ssh-keygen -lf "$1" | cut -d' ' -f2; }
ak() { while read -r t k c; do printf '%s %s\n' "$t" "$k" > "$T/x.pub"; fp "$T/x.pub"; done < "$T/guest/.ssh/authorized_keys" | sort | tr '\n' ' '; }
K="$T/ctl/fake-ci-guest/admin_ed25519"
fail() { echo "FAIL: $*"; exit 1; }

echo "== 1. no bootstrap configured: stops with the instruction"
if run; then fail "expected failure"; fi
grep -q 'forgejo_ci_guest_identity_bootstrap_inventory' "$T/out.log" || fail "message"
[[ "$(ak)" == "$( (fp "$T/old/bootstrap.pub"; fp "$T/stranger.pub") | sort | tr '\n' ' ')" ]] || fail "guest changed"

echo "== 2. bootstrap with a key file: managed key authorized, every other key revoked"
run -e forgejo_ci_guest_identity_bootstrap_key_file="$T/old/bootstrap"
[[ "$(ak)" == "$(fp "$K.pub") " ]] || fail "authorized_keys: $(ak)"
[[ $(stat -c %a "$T/ctl/fake-ci-guest") == 700 && $(stat -c %a "$K") == 600 ]] || fail "modes"
grep -q '^192.0.2.10 ssh-ed25519 ' "$T/ctl/fake-ci-guest/known_hosts" || fail "known_hosts"

echo "== 3. repeat: no change, no bootstrap"
run -e forgejo_ci_guest_identity_bootstrap_key_file="$T/old/bootstrap" | tee "$T/r3"
grep -q 'changed=0' "$T/r3" || fail "not idempotent"

echo "== 4. rotate: new key, old key revoked"
old=$(fp "$K.pub")
run -e forgejo_ci_guest_identity_rotate=true
new=$(fp "$K.pub"); [[ $new != "$old" ]] || fail "key not rotated"
[[ "$(ak)" == "$new " ]] || fail "after rotate: $(ak)"
[[ ! -e "$K.next" ]] || fail "next key left"

echo "== 5. connect entry point"
run -e entry=connect | tee "$T/r5"; grep -q 'changed=0' "$T/r5" || fail "connect changed"

echo "== 6. absent without pipelining: revoked on the guest, files removed"
ANSIBLE_PIPELINING=0 run -e forgejo_ci_guest_identity_state=absent
[[ ! -s "$T/guest/.ssh/authorized_keys" ]] || fail "still authorized: $(ak)"
[[ ! -e "$T/ctl/fake-ci-guest" ]] || fail "identity dir left"

echo "== 7. bootstrap through the previous inventory (+ansible.cfg), become in it is ignored"
reset_guest
run -e forgejo_ci_guest_identity_bootstrap_inventory="$T/old/inventory.json" -e forgejo_ci_guest_identity_bootstrap_host=forgejo-ci-runner \
    -e forgejo_ci_guest_identity_bootstrap_config="$T/old/ansible.cfg"
[[ "$(ak)" == "$(fp "$K.pub") " ]] || fail "authorized_keys: $(ak)"

echo "== 8. extra authorized keys stay"
run -e "{\"forgejo_ci_guest_identity_extra_authorized_keys\": [\"$(cat "$T/stranger.pub")\"]}"
[[ "$(ak)" == "$( (fp "$K.pub"; fp "$T/stranger.pub") | sort | tr '\n' ' ')" ]] || fail "extras: $(ak)"

echo "== 9. wrong pinned host key refuses to connect"
sed -i 's/ssh-ed25519 .*/ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB/' \
  "$T/ctl/fake-ci-guest/known_hosts"
run -e "{\"forgejo_ci_guest_identity_host_key\": \"$(cut -d' ' -f1,2 "$T/hostkey.pub")\"}" || fail "explicit host key repin"
grep -q "$(cut -d' ' -f2 "$T/hostkey.pub")" "$T/ctl/fake-ci-guest/known_hosts" || fail "repin"
echo "== 10. every run proves the previous access refused: key file and inventory, also the connect entry point"
cat > "$T/refused.json" <<EOF
{"forgejo_ci_guest_identity_refused_access": [{"key_file": "$T/old/bootstrap"},
 {"inventory": "$T/old/inventory.json", "host": "forgejo-ci-runner", "config": "$T/old/ansible.cfg"}]}
EOF
run -e @"$T/refused.json" | tee "$T/r10"; grep -q 'changed=0' "$T/r10" || fail "refused check changed something"
grep -q 'The previous administrator access is refused' "$T/out.log" || fail "refused message"
run -e @"$T/refused.json" -e entry=connect | tee "$T/r10c"; grep -q 'changed=0' "$T/r10c" || fail "connect changed"
[[ $(grep -c 'The previous administrator access is refused' "$T/out.log") == 2 ]] || fail "connect did not check both"

echo "== 11. a previous access that still logs in fails the run"
reset_guest; cat "$K.pub" >> "$T/guest/.ssh/authorized_keys"
if run -e @"$T/refused.json" -e entry=connect; then fail "working old key accepted"; fi
grep -q 'was not refused by fake-ci-guest' "$T/out.log" || fail "not-refused message"
run -e @"$T/refused.json" >/dev/null  # present revokes it again, then proves it refused
[[ "$(ak)" == "$(fp "$K.pub") " ]] || fail "authorized_keys after re-revoke: $(ak)"

echo "== 12. a previous access whose key file is gone cannot be proven refused"
if run -e "{\"forgejo_ci_guest_identity_refused_access\": [{\"key_file\": \"$T/old/missing\"}]}"; then fail "missing key passed"; fi
grep -q 'cannot be proven refused' "$T/out.log" || fail "missing-key message"

echo "== 13. a refused access needs a key file or an inventory with its host"
if run -e '{"forgejo_ci_guest_identity_refused_access": [{"inventory": "/x"}]}'; then fail "inventory without host passed"; fi
grep -q 'each refused access' "$T/out.log" || fail "validation message"

echo "== 14. no reset_connection warning in any run (the roles use no meta: reset_connection)"
! grep -q 'does not support when conditional' "$T/all.log" || fail "reset_connection warning"
echo "ALL IDENTITY CHECKS PASSED"
