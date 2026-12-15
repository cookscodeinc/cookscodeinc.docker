#!/usr/bin/env bash
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
# The guest play of ansible-config playbooks/ai_forgejo_ci.yml (identity + ci_image, present then absent) against a
# fake guest: fake ssh (authorized_keys enforced), fake sudo, fake docker (images are directory trees).
set -euo pipefail
umask 077
REPO=${1:?collection checkout}
H=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d "${TMPDIR:-/tmp}/image.XXXXXX")
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/coll/ansible_collections/cookscodeinc" "$T/guest/.ssh" "$T/ctl" "$T/cache" "$T/docker/images"
ln -s "$REPO" "$T/coll/ansible_collections/cookscodeinc/docker"
export PATH="$H/bin:$PATH" FAKE_GUEST_HOME="$T/guest" FAKE_GUEST_ADDR=192.0.2.10 FAKE_DOCKER="$T/docker"
export FAKE_DOCKER_LOG="$T/docker.log" FAKE_SUDO_LOG="$T/sudo.log" FAKE_DOCKER_CONTROLLER="$T/ctl-docker"
export FAKE_REGISTRY="$T/registry"
export ANSIBLE_COLLECTIONS_PATH="$T/coll" ANSIBLE_PIPELINING=1 ANSIBLE_SSH_TRANSFER_METHOD=piped
export ANSIBLE_NOCOLOR=1 ANSIBLE_RETRY_FILES_ENABLED=0 ANSIBLE_LOCAL_TEMP="$T/atmp" ANSIBLE_SSH_CONTROL_PATH_DIR="$T/cp"
ssh-keygen -q -t ed25519 -N '' -C hostkey -f "$T/hostkey"; export FAKE_HOST_KEY="$T/hostkey.pub"
ssh-keygen -q -t ed25519 -N '' -C bootstrap -f "$T/bootstrap"
cp "$T/bootstrap.pub" "$T/guest/.ssh/authorized_keys"
BASE="example/ci-base:1"; NEW="example/ci-base:1-rust"
mkdir -p "$T/docker/images/example_ci-base@1/usr/local/bin" "$T/docker/images/example_ci-base@1/opt" \
  "$T/docker/images/example_ci-base@1/tmp"
# A pinned upstream base only the registry has (like ros:...@sha256:...); the guest must get it via the controller.
PIN="example/ros:base-resolute@sha256:$(printf 'ab%.0s' {1..32})"
PINDIR="$T/registry/example_ros@base-resolute@sha256@$(printf 'ab%.0s' {1..32})"
mkdir -p "$PINDIR/usr/local/bin" "$PINDIR/tmp" "$T/ctl-docker"
printf 'sha256:%s\n' "$(printf 'cd%.0s' {1..32})" > "$PINDIR/.id"
printf '["sha256:%s"] linux/amd64\n' "$(printf '12%.0s' {1..32})" > "$PINDIR/.layers"
ROSBASE="example/ros-base:lyrical-ab"; ROSNEW="example/ci-ros:lyrical-ab"
# The commands the standard CI workflow needs (stand-ins for useradd, runuser): both bases provide both, a third
# base only the first. Checked by `sh -c` on this machine's /bin/sh (dash on Debian, like the real images).
tool() { printf '#!/bin/sh\nexit 0\n' > "$1/usr/local/bin/$2"; chmod 755 "$1/usr/local/bin/$2"; }
for t in ci-tool-a ci-tool-b; do tool "$T/docker/images/example_ci-base@1" $t; tool "$PINDIR" $t; done
# The base declares a non-root default user (as the GNOME runtime images do with "build"): installers must run as
# root and the built image must keep that user. The ROS base has none and must build exactly as before.
echo build > "$T/docker/images/example_ci-base@1/.user"
mkdir -p "$T/docker/images/example_ci-thin@1/usr/local/bin" "$T/docker/images/example_ci-thin@1/tmp"
tool "$T/docker/images/example_ci-thin@1" ci-tool-a
python3 - "$T/cache" <<'PY'
import sys, tarfile, pathlib, shutil
cache = pathlib.Path(sys.argv[1])
for version, ok in (("1.100.1", True), ("9.9.9", False)):
    name = f"rust-{version}-x86_64-unknown-linux-gnu"
    top = cache / name
    top.mkdir()
    body = "#!/bin/sh\nset -eu\nprefix=\nfor a; do case $a in --prefix=*) prefix=${a#--prefix=};; esac; done\n"
    body += 'mkdir -p "$prefix/bin"\n'
    body += f"printf '#!/bin/sh\\necho rustc {version}\\n' > \"$prefix/bin/rustc\"\n"
    body += f"printf '#!/bin/sh\\nif [ \"$1\" = clippy ]; then echo clippy 0.1; else echo cargo {version}; fi\\n' > \"$prefix/bin/cargo\"\n"
    body += "printf '#!/bin/sh\\necho rustfmt 1.8\\n' > \"$prefix/bin/rustfmt\"\nchmod +x \"$prefix\"/bin/*\n"
    if not ok:
        body += "echo broken install >&2; exit 3\n"
    (top / "install.sh").write_text(body)
    (top / "install.sh").chmod(0o755)
    with tarfile.open(cache / f"{name}.tar.xz", "w:xz") as t:
        t.add(top, arcname=name)
    shutil.rmtree(top)
PY
sha() { sha256sum "$T/cache/$1" | cut -d' ' -f1; }
sha512() { sha512sum "$T/cache/$1" | cut -d' ' -f1; }
GOOD=rust-1.100.1-x86_64-unknown-linux-gnu.tar.xz BAD=rust-9.9.9-x86_64-unknown-linux-gnu.tar.xz
cat > "$T/vars.yml" <<EOF
ansible_become_exe: "$H/bin/fake-sudo"
forgejo_ci_guest_identity_dir: "$T/ctl/agent-ci-guest"
forgejo_ci_guest_identity_ansible_command: "$(command -v ansible)"
forgejo_ci_guest_identity_bootstrap_key_file: "$T/bootstrap"
forgejo_ci_image_docker_command: "$H/bin/fake-docker"
forgejo_ci_image_cache_dir: "$T/cache"
forgejo_ci_image_stage_dir: "$T/guest-stage"
forgejo_ci_image_record_dir: "$T/record"
forgejo_ci_image_controller_docker_command: "$H/bin/fake-docker-controller"
forgejo_ci_image_required_commands: ["ci-tool-a", "ci-tool-b"]
forgejo_ci_image_images:
  - name: "$NEW"
    from: "$BASE"
    toolchains:
      - {name: rust, version: "1.100.1", file: "$GOOD", checksum: "sha512:$(sha512 $GOOD)",
         url: "https://static.rust-lang.org/dist/2026-11-27/$GOOD"}
    smoke_checks:
      - {command: "echo base ok", expect: ["base ok"]}
  - name: "$ROSNEW"
    from: "$ROSBASE"
    from_pull: "$PIN"
    smoke_checks:
      - {command: "echo ros ok", expect: ["ros ok"]}
EOF
cat > "$T/inv.yml" <<EOF
all:
  children:
    ai_forgejo_ci_runner_guests:
      hosts:
        agent-ci-guest:
          ansible_host: 192.0.2.10
          ansible_python_interpreter: $(command -v python3)
EOF
cat > "$T/play.yml" <<'EOF'
- name: "Manage the CI guest and its shared image"
  hosts: "ai_forgejo_ci_runner_guests"
  gather_facts: false
  any_errors_fatal: true
  vars:
    forgejo_ci_guest_identity_state: "{{ ai_forgejo_ci_state }}"
    forgejo_ci_image_state: "{{ ai_forgejo_ci_state }}"
  tasks:
    - ansible.builtin.include_role:
        name: "cookscodeinc.docker.forgejo"
        tasks_from: "{{ 'ci_guest_identity' if ai_forgejo_ci_state == 'present' else 'ci_guest_identity/connect' }}"
    - ansible.builtin.include_role:
        name: "cookscodeinc.docker.forgejo"
        tasks_from: "ci_image"
    - ansible.builtin.include_role:
        name: "cookscodeinc.docker.forgejo"
        tasks_from: "ci_guest_identity"
      when: ai_forgejo_ci_state != "present"
EOF
# Imported with a condition, as ansible-config's site.yml imports apps.yml (`when: apps | bool`): that condition
# reaches every task, so a meta: reset_connection anywhere in the roles would warn.
printf -- '- name: "Entry point"\n  ansible.builtin.import_playbook: play.yml\n  when: true\n' > "$T/site.yml"
run() { local r=0; ansible-playbook -i "$T/inv.yml" -e @"$T/vars.yml" "$T/site.yml" "$@" > "$T/out.log" 2>&1 || r=1
  cat "$T/out.log" >> "$T/all.log"; [[ $r == 0 ]] || { tail -60 "$T/out.log"; return 1; }
  grep -E '^agent-ci-guest +:' "$T/out.log"; }
img() { [[ -d "$T/docker/images/$1" ]]; }
fail() { echo "FAIL: $*"; exit 1; }

# Leftovers for the cleanup (option B, 2026-12-15): an older tag an earlier run recorded as created goes; a tag in the
# same repository the role never recorded (made by hand, as cookscodeinc/ci-python311:...-jq171 was in the manual run
# of 2026-12-15), another repository (even with the same owner) and a base the role did not import
# (example/ci-thin:1, used later) stay.
mkdir -p "$T/docker/images/example_ci-base@0-old" "$T/docker/images/example_ci-base@0-handmade" \
  "$T/docker/images/other_thing@1" "$T/docker/images/example_unrelated@1" "$T/record"
printf '{"names": [], "bases": [], "repos": [], "created": ["example/ci-base:0-old"]}\n' > "$T/record/applied.json"
echo "== 1. present: key bootstrapped, image built offline and proven, staging cleaned"
# The guest's image store gives the loaded base another ID than the controller (classic vs containerd store,
# as in the manual run of 2026-12-07); the import must still pass on equal content.
FAKE_DOCKER_LOAD_NEW_ID=1 run -e ai_forgejo_ci_state=present
img 'example_ci-base@1-rust' || fail "image not built"
[[ -x "$T/docker/images/example_ci-base@1-rust/usr/local/bin/rustc" ]] || fail "rustc missing"
[[ ! -e "$T/guest-stage" && ! -e "$T/docker/containers/cookscodeinc-ci-image-build" ]] || fail "leftovers"
grep -q 'is ready on agent-ci-guest' "$T/out.log" || fail "report"
[[ $(cat "$T/docker/images/example_ci-base@1-rust/.user") == build ]] || fail "base user not kept"
grep -q -- "--user 0:0 example/ci-base:1 " "$T/docker.log" || fail "installers did not run as root"
grep -q -- "--change USER build" "$T/docker.log" || fail "base user not restored in the commit"
! grep -E -- "--user 0:0 $ROSBASE " "$T/docker.log" >/dev/null || fail "a root base must build as before"
img 'example_ros-base@lyrical-ab' || fail "pinned base not imported"
[[ $(cat "$T/docker/images/example_ros-base@lyrical-ab/.layers") == "$(cat "$PINDIR/.layers")" ]] \
  || fail "imported base is not the pinned image"
[[ $(cat "$T/docker/images/example_ros-base@lyrical-ab/.id") != "$(cat "$PINDIR/.id")" ]] \
  || fail "scenario must load into a store with a different image ID"
img 'example_ci-ros@lyrical-ab' || fail "ros image not built"
[[ -f "$T/cache/example_ros-base_lyrical-ab.tar" ]] || fail "base archive not cached"
[[ $(stat -c %a "$T/cache/example_ros-base_lyrical-ab.tar") == 600 ]] || fail "archive not private"
grep -q 'example/ci-ros:lyrical-ab is ready' "$T/out.log" || fail "ros report"
[[ $(wc -l < "$T/guest/.ssh/authorized_keys") == 1 ]] && ! grep -q bootstrap "$T/guest/.ssh/authorized_keys" \
  || fail "bootstrap not revoked"

! img 'example_ci-base@0-old' || fail "an older tag this role recorded was kept"
img 'example_ci-base@0-handmade' || fail "a tag this role never recorded was removed"
python3 -c 'import json,sys; c=json.load(open(sys.argv[1]))["created"]; assert "example/ci-base:1-rust" in c, c
assert "example/ci-base:0-old" not in c and "example/ci-base:0-handmade" not in c, c' "$T/record/applied.json" \
  || fail "the created list is wrong"
img 'other_thing@1' || fail "an image of another owner was removed"
img 'example_unrelated@1' || fail "an image in a repository the role does not own was removed"
img 'example_ci-thin@1' || fail "a base the role did not import was removed"
grep -q 'example/ci-base:1-rust' "$T/record/applied.json" || fail "applied list not recorded"
python3 -c 'import json,sys; [json.load(open(f)) for f in sys.argv[1:]]' "$T/record/applied.json" \
  || fail "the guest record is not one JSON document"
if [[ -e "$T/record/applied-controller.json" ]]; then
  python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$T/record/applied-controller.json" \
    || fail "the controller record is not one JSON document"
fi
echo "== 2. repeat: nothing to build"
run -e ai_forgejo_ci_state=present | tee "$T/r2"; grep -q 'changed=0' "$T/r2" || fail "not idempotent"

echo "== 3. a failing toolchain leaves no tag and the base untouched"
cat > "$T/bad.yml" <<EOF
forgejo_ci_image_images:
  - name: "example/ci-base:1-bad"
    from: "$BASE"
    toolchains:
      - {name: rust, version: "9.9.9", file: "$BAD", checksum: "$(sha $BAD)",
         url: "https://static.rust-lang.org/dist/2026-11-27/$BAD"}
EOF
if run -e ai_forgejo_ci_state=present -e @"$T/bad.yml"; then fail "bad build passed"; fi
grep -q 'example/ci-base:1 is unchanged' "$T/out.log" || fail "rescue message"
! img 'example_ci-base@1-bad' || fail "bad tag left"
img 'example_ci-base@1' || fail "base touched"
[[ ! -e "$T/guest-stage" && ! -e "$T/docker/containers/cookscodeinc-ci-image-build" ]] || fail "leftovers after failure"

echo "== 3b. every required command is checked on its own: a base without the second one gives no image"
# The manual run of 2026-12-07 failed on `command -v python3 useradd runuser`: dash printed only the first name.
# Scenario 1 already proved that two names that both exist pass on this /bin/sh.
cat > "$T/thin.yml" <<EOF
forgejo_ci_image_images:
  - name: "example/ci-thin:1-checked"
    from: "example/ci-thin:1"
EOF
if run -e ai_forgejo_ci_state=present -e @"$T/thin.yml"; then fail "image without ci-tool-b passed"; fi
grep -q 'failed at "Prove every toolchain works offline in the new image"' "$T/out.log" || fail "thin message"
! img 'example_ci-thin@1-checked' || fail "thin tag left"
img 'example_ci-thin@1' || fail "thin base touched"
echo "== 3c. an image that runs another workflow lists its own required commands"
cat > "$T/own.yml" <<EOF
forgejo_ci_image_images:
  - name: "example/ci-thin:1-own"
    from: "example/ci-thin:1"
    required_commands: ["ci-tool-a"]
EOF
run -e ai_forgejo_ci_state=present -e @"$T/own.yml" >/dev/null || fail "own required commands refused"
img 'example_ci-thin@1-own' || fail "own required commands gave no image"
"$H/bin/fake-docker" image rm example/ci-thin:1-own >/dev/null
tool "$T/docker/images/example_ci-thin@1" ci-tool-b
run -e ai_forgejo_ci_state=present -e @"$T/thin.yml" >/dev/null || fail "complete base refused"
img 'example_ci-thin@1-checked' || fail "complete base gave no image"
"$H/bin/fake-docker" image rm example/ci-thin:1-checked >/dev/null

echo "== 4. a wrong checksum stops before anything reaches the guest"
sed -i "s/checksum: \"sha512:$(sha512 $GOOD)\"/checksum: \"sha512:$(printf '0%.0s' {1..128})\"/" "$T/vars.yml"
rm -rf "$T/docker/images/example_ci-base@1-rust"
if run -e ai_forgejo_ci_state=present; then fail "bad checksum passed"; fi
! img 'example_ci-base@1-rust' || fail "built with bad checksum"
sed -i "s/checksum: \"sha512:$(printf '0%.0s' {1..128})\"/checksum: \"sha512:$(sha512 $GOOD)\"/" "$T/vars.yml"
run -e ai_forgejo_ci_state=present >/dev/null

echo "== 4d. an unsupported checksum algorithm is refused before anything changes"
cat > "$T/md5.yml" <<EOF
forgejo_ci_image_images:
  - name: "example/ci-base:1-md5"
    from: "$BASE"
    toolchains:
      - {name: rust, version: "1.100.1", file: "$GOOD", checksum: "md5:$(md5sum "$T/cache/$GOOD" | cut -d' ' -f1)",
         url: "https://static.rust-lang.org/dist/2026-11-27/$GOOD"}
EOF
if run -e ai_forgejo_ci_state=present -e @"$T/md5.yml"; then fail "md5 checksum accepted"; fi
grep -q 'sha256:, sha384: or sha512:' "$T/out.log" || fail "checksum message"
! img 'example_ci-base@1-md5' || fail "built with md5"

echo "== 4b. an import whose loaded image differs from the pinned pull is refused and removed"
rm -rf "$T/docker/images/example_ros-base@lyrical-ab" "$T/docker/images/example_ci-ros@lyrical-ab"
if FAKE_DOCKER_LOAD_TAMPER=1 run -e ai_forgejo_ci_state=present; then fail "tampered import passed"; fi
grep -q 'is not the image pulled from' "$T/out.log" || fail "mismatch message"
! img 'example_ros-base@lyrical-ab' && ! img 'example_ci-ros@lyrical-ab' || fail "unproven base kept"
[[ ! -e "$T/guest-stage" ]] || fail "staged archive left"
run -e ai_forgejo_ci_state=present >/dev/null

echo "== 4e. same layers but a different image config is refused, and the loaded image is removed too"
rm -rf "$T/docker/images/example_ros-base@lyrical-ab" "$T/docker/images/example_ci-ros@lyrical-ab"
if FAKE_DOCKER_LOAD_TAMPER_CONFIG=1 run -e ai_forgejo_ci_state=present; then fail "config change passed"; fi
grep -q 'layers, platform or config differ' "$T/out.log" || fail "config message"
grep -q "the guest's copy was removed" "$T/out.log" || fail "removal message"
! img 'example_ros-base@lyrical-ab' && ! img 'example_ci-ros@lyrical-ab' || fail "unproven base kept"
[[ -z $(grep -l INJECTED "$T"/docker/images/*/.config 2>/dev/null) ]] || fail "loaded image left on the guest"
[[ ! -e "$T/guest-stage" ]] || fail "staged archive left"
run -e ai_forgejo_ci_state=present >/dev/null

echo "== 4c. retiring one image (state absent) removes its tag and its imported base, nothing else"
python3 - "$T/vars.yml" <<'PY'
import sys, yaml
path = sys.argv[1]
data = yaml.safe_load(open(path))
data["forgejo_ci_image_images"][1]["state"] = "absent"
open(path, "w").write(yaml.safe_dump(data, sort_keys=False))
PY
run -e ai_forgejo_ci_state=present
! img 'example_ci-ros@lyrical-ab' && ! img 'example_ros-base@lyrical-ab' || fail "retired image left"
img 'example_ci-base@1-rust' && img 'example_ci-base@1' || fail "other image touched"
python3 - "$T/vars.yml" <<'PY'
import sys, yaml
path = sys.argv[1]
data = yaml.safe_load(open(path))
data["forgejo_ci_image_images"][1].pop("state")
open(path, "w").write(yaml.safe_dump(data, sort_keys=False))
PY
run -e ai_forgejo_ci_state=present >/dev/null
img 'example_ci-ros@lyrical-ab' || fail "re-added image not rebuilt"

echo "== 5. absent: tags and imported base removed, own base kept, key revoked and removed"
run -e ai_forgejo_ci_state=absent
! img 'example_ci-base@1-rust' || fail "tag left"
img 'example_ci-base@1' || fail "base removed"
! img 'example_ci-ros@lyrical-ab' && ! img 'example_ros-base@lyrical-ab' || fail "ros left"
[[ ! -s "$T/guest/.ssh/authorized_keys" && ! -e "$T/ctl/agent-ci-guest" ]] || fail "key left"
echo "== 6. teardown: also the controller downloads of the listed toolchains"
cp "$T/bootstrap.pub" "$T/guest/.ssh/authorized_keys"  # absent left no admin key: the guest is re-provisioned
run -e ai_forgejo_ci_state=present >/dev/null
run -e ai_forgejo_ci_state=teardown
! img 'example_ci-base@1-rust' || fail "tag left"
[[ ! -e "$T/cache/$GOOD" && -e "$T/cache/$BAD" ]] || fail "teardown cache: $(ls "$T/cache")"
[[ ! -e "$T/cache/example_ros-base_lyrical-ab.tar" ]] || fail "base archive left"
[[ ! -e "$T/ctl-docker/images/example_ros-base@lyrical-ab" ]] || fail "controller tag left"
[[ ! -e "$T/ctl/agent-ci-guest" ]] || fail "key left"
! grep -q 'does not support when conditional' "$T/all.log" || fail "reset_connection warning"
echo "ALL IMAGE CHECKS PASSED"
