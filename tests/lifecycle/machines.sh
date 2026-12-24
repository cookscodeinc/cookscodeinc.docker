# shellcheck shell=bash
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
# Sourced by run_identity.sh and run_image.sh: fake guests ("machines"), and one run of the play for several of them.
# Nearly all the time of these tests is Ansible running modules, 0.25 to 0.45 s each, one after the other for one
# machine. So cases that need nothing from each other are machines of ONE run, which Ansible serves side by side.
#
# A machine is an inventory host with its own address. Everything it has is in $T/guests/ADDRESS: home (its user's home,
# with authorized_keys), docker (its images), docker.log, stage and record (the role's folders on the guest). The
# controller's folder of its managed key is $T/ctl/MACHINE.
#
#   machine NAME ADDRESS     a new machine, added to the inventory (group "guests")
#   copy_machine FROM TO     TO gets everything FROM has now, its managed key too
#   ask NAME [JSON]          NAME takes part in the next run, with these settings (its host_vars) for that run only
#   run [OPTIONS]            one run of $T/site.yml for the machines asked; the output is $T/out.log
#   ok | unchanged | failed NAME          how that run ended for this machine
#   said NAME TEXT           this machine's own results in that run hold TEXT, as JSON prints it (said_times: how often)
H=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
export PATH="$H/bin:$PATH" FAKE_GUESTS="$T/guests"
export ANSIBLE_COLLECTIONS_PATH="$T/coll" ANSIBLE_PIPELINING=1 ANSIBLE_SSH_TRANSFER_METHOD=piped
export ANSIBLE_NOCOLOR=1 ANSIBLE_RETRY_FILES_ENABLED=0 ANSIBLE_LOCAL_TEMP="$T/atmp" ANSIBLE_SSH_CONTROL_PATH_DIR="$T/cp"
mkdir -p "$T/coll/ansible_collections/cookscodeinc" "$T/guests" "$T/ctl" "$T/host_vars"
ln -s "$REPO" "$T/coll/ansible_collections/cookscodeinc/docker"
ssh-keygen -q -t ed25519 -N '' -C hostkey -f "$T/hostkey"
export FAKE_HOST_KEY="$T/hostkey.pub"

# Pipelining saves logins, and only the guests have logins. For the controller's own modules it only costs time (0.35 s
# instead of 0.24 s each: Python reads a module slowly from standard input), so localhost goes without it.
cat > "$T/inv.yml" <<EOF
all:
  vars:
    ansible_become_exe: "$H/bin/fake-sudo"
  hosts:
    localhost:
      ansible_connection: local
      ansible_python_interpreter: "{{ ansible_playbook_python }}"
      ansible_pipelining: false
  children:
    guests:
      vars:
        ansible_python_interpreter: "$H/bin/guest-python"
        guest_dir: "$T/guests/{{ ansible_host }}"
        forgejo_ci_guest_identity_dir: "$T/ctl/{{ inventory_hostname }}"
        forgejo_ci_guest_identity_ansible_command: "$(command -v ansible)"
      hosts:
EOF

fail() { echo "FAIL: $*"; exit 1; }
declare -A ADDRESS=()
ASKED=()
machine() {
  ADDRESS[$1]=$2
  mkdir -p "$T/guests/$2/home/.ssh" "$T/guests/$2/docker/images"
  printf '        %s: {ansible_host: %s}\n' "$1" "$2" >> "$T/inv.yml"
}
copy_machine() {
  local from=${ADDRESS[$1]} to=${ADDRESS[$2]}
  rm -rf "$T/guests/$to" "$T/ctl/$2"
  cp -a "$T/guests/$from" "$T/guests/$to"
  cp -a "$T/ctl/$1" "$T/ctl/$2"
  sed -i "s/^$from /$to /" "$T/ctl/$2/known_hosts"
}
ask() { printf '%s\n' "${2:-"{}"}" > "$T/host_vars/$1.json"; ASKED+=("$1"); }
run() {
  local name limit
  limit=$(IFS=,; echo "${ASKED[*]}")
  ansible-playbook -i "$T/inv.yml" "$T/site.yml" --limit "$limit" "$@" > "$T/out.log" 2>&1 || true
  cat "$T/out.log" >> "$T/all.log"
  for name in "${ASKED[@]}"; do recap "$name" || stop "$name is not in the recap"; done
  ASKED=()
}
recap() { grep -E "^$1 +:" "$T/out.log"; }
stop() { tail -60 "$T/out.log"; fail "$*"; }
ok() { recap "$1" | grep -q ' unreachable=0 .* failed=0 ' || stop "the run failed for $1"; }
unchanged() { ok "$1"; recap "$1" | grep -q ' changed=0 ' || stop "not idempotent: $1"; }
failed() { recap "$1" | grep -q ' failed=[1-9]' || stop "the run passed for $1"; }
# A result starts with "ok: [NAME]" or "fatal: [NAME -> localhost]" and goes on until the next result or headline.
results() { awk -v n="$1" '/^[a-z]+: \[/ { mine = index($0, "[" n "]") || index($0, "[" n " -> ") }
  /^(TASK|PLAY|\[)/ { mine = 0 } mine' "$T/out.log"; }
said_times() { results "$1" | grep -cF -- "$2" || true; }
said() { [[ $(said_times "$1" "$2") != 0 ]] || stop "$1 did not say: $2"; }
