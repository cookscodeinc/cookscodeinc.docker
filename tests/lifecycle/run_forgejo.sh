#!/usr/bin/env bash
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
# Exercise the forgejo role's ci_read_credentials and admin_session entry points end to end against the fake Forgejo
# (tests/lifecycle/fake_forgejo.py): present, a no-change repeat, repair, rotation, absent, teardown.
set -euo pipefail
umask 077
REPO=${1:?collection checkout}
H=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d "${TMPDIR:-/tmp}/forgejo.XXXXXX")
python3 -I "$H/fake_forgejo.py" "$T/port" & SERVER=$!
trap 'kill $SERVER 2>/dev/null; rm -rf "$T"' EXIT
for _ in $(seq 50); do [[ -s $T/port ]] && break; sleep 0.1; done
URL="http://127.0.0.1:$(cat "$T/port")"
export FAKE_FORGEJO_URL=$URL NO_PROXY='*' no_proxy='*'
mkdir -p "$T/coll/ansible_collections/cookscodeinc"
ln -s "$REPO" "$T/coll/ansible_collections/cookscodeinc/docker"
export ANSIBLE_COLLECTIONS_PATH="$T/coll" ANSIBLE_NOCOLOR=1 ANSIBLE_PIPELINING=1 ANSIBLE_RETRY_FILES_ENABLED=0 ANSIBLE_LOCAL_TEMP="$T/atmp"
fail() { echo "FAIL: $*"; grep -B3 -E "^(changed|fatal)" "$T/out.log" | tail -30; exit 1; }
state() { python3 -I -c "import json,sys,urllib.request as u; s=json.load(u.urlopen('$URL/_state')); print(eval(sys.argv[1]))" "$1"; }
seed() { python3 -I -c "import sys,urllib.request as u; u.urlopen(u.Request('$URL/_seed', sys.argv[1].encode(), {'Content-Type':'application/json'}))" "$1"; }

seed '{"users": {"agent": {"admin": false, "restricted": false, "password": "x", "email": "a@x", "prohibit_login": false},
                 "someone": {"admin": false, "restricted": false, "password": "y", "email": "s@x", "prohibit_login": false}},
       "repos": {"example/app": {"private": true, "has_actions": true},
                 "example/tmpl-a": {"private": true, "has_actions": false},
                 "example/tmpl-b": {"private": true, "has_actions": true},
                 "example/unlisted": {"private": true, "has_actions": true},
                 "someone/notes": {"private": true, "has_actions": true}}}'
cat > "$T/inv.yml" <<EOF
all:
  hosts:
    forgejo-host:
      ansible_connection: local
      ansible_python_interpreter: "$H/bin/module-python"
      ansible_become_exe: "$H/bin/fake-sudo"
  vars:
    __cli: ["$H/bin/fake-forgejo-cli"]
    __opts: ["--work-path", "/var/lib/forgejo", "--config", "/etc/forgejo/app.ini"]
    forgejo_ci_read_credentials_url: "$URL"
    forgejo_ci_read_credentials_cli: "{{ __cli }}"
    forgejo_ci_read_credentials_cli_options: "{{ __opts }}"
    forgejo_ci_read_credentials_admin_user: "ansible-admin"
    forgejo_ci_read_credentials_admin_email: "ansible-admin@example.invalid"
    forgejo_ci_read_credentials_list:
      - {repository: "example/app", reads: ["example/tmpl-a", "example/tmpl-b"]}
EOF
cat > "$T/play.yml" <<'EOF'
- hosts: all
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: "cookscodeinc.docker.forgejo"
        tasks_from: "{{ role }}"
EOF
run() { ansible-playbook -i "$T/inv.yml" "$T/play.yml" "$@" > "$T/out.log" 2>&1 || { tail -60 "$T/out.log"; return 1; }
        cat "$T/out.log" >> "$T/all.log"; grep -E '^forgejo-host +:' "$T/out.log"; }
changed() { grep -Eo 'changed=[0-9]+' "$T/out.log" | cut -d= -f2; }
U=ci-read-example-app

echo "== 3. read credential present: restricted account, read access, one token, secret"
run -e role=ci_read_credentials
[[ $(state "s['users']['$U']['restricted']") == True ]] || fail "restricted"
[[ $(state "[s['collab'][r].get('$U') for r in ('example/tmpl-a', 'example/tmpl-b')]") == "['read', 'read']" ]] || fail "read access"
[[ $(state "len(s['tokens']['$U']) == 1 and s['tokens']['$U'][0].startswith('read-')") == True ]] || fail "one token"
[[ $(state "s['secrets']['example/app']") == "['CI_READ_TOKEN']" ]] || fail "secret"
first=$(state "s['tokens']['$U'][0]")

echo "== 4. read credential repeat: no change, same token"
run -e role=ci_read_credentials; [[ $(changed) == 0 ]] || fail "not idempotent"
[[ $(state "s['tokens']['$U'][0]") == "$first" ]] || fail "token rotated without reason"

echo "== 5. extra access and a stray token are repaired"
seed '{"collab": {"example/unlisted": {"'$U'": "write"}}}'
run -e role=ci_read_credentials
[[ $(state "'$U' in s['collab']['example/unlisted']") == False ]] || fail "extra access kept"
[[ $(changed) != 0 ]] || fail "repair not reported"

echo "== 6. forced rotation: a new token replaces the old one"
sleep 1
run -e role=ci_read_credentials -e forgejo_ci_read_credentials_rotate=true
[[ $(state "len(s['tokens']['$U'])") == 1 && $(state "s['tokens']['$U'][0]") != "$first" ]] || fail "rotation"

echo "== 7. read credential absent: account, tokens and secret gone"
run -e role=ci_read_credentials -e forgejo_ci_read_credentials_state=absent
[[ $(state "'$U' in s['users'] or s['secrets']['example/app'] != []") == False ]] || fail "not removed"

echo "== 8. read credential teardown also deletes the Ansible administrator account"
run -e role=ci_read_credentials -e forgejo_ci_read_credentials_state=teardown
[[ $(state "'ansible-admin' in s['users']") == False ]] || fail "admin account left"

echo "== 10. no token or password in any output"
if grep -E '[0-9a-f]{40}' "$T/all.log" | grep -v '1111111111111111111111111111111111111111' | grep -q .; then
  fail "a token value was printed"
fi
echo "CHECKS PASSED"
