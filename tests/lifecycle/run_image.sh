#!/usr/bin/env bash
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
# The guest play of ansible-config playbooks/ai_forgejo_ci.yml (identity + ci_image, present then absent) against fake
# guests: fake ssh (authorized_keys enforced), fake sudo, fake docker (images are directory trees).
#   agent-ci-guest  goes through the whole life of a guest, ten runs one after the other
#   the others      copies of it that build one image each, all in one run (machines.sh)
# The whole play runs where the guest's key is part of the case. The runs that are about an image only use the managed
# key as it is (key_in_place), through the entry point the play uses for absent: run_identity.sh tests the key itself.
set -euo pipefail
umask 077
REPO=${1:?collection checkout}
T=$(mktemp -d "${TMPDIR:-/tmp}/image.XXXXXX")
trap 'rm -rf "$T"' EXIT
# shellcheck source=tests/lifecycle/machines.sh
. "$(dirname "$0")/machines.sh"
machine agent-ci-guest 192.0.2.10
machine failing-toolchain 192.0.2.11
machine missing-command 192.0.2.12
machine own-commands 192.0.2.13
machine complete-base 192.0.2.14
machine md5-checksum 192.0.2.15
G="$T/guests/192.0.2.10"
mkdir -p "$T/cache"
export FAKE_DOCKER_CONTROLLER="$T/ctl-docker" FAKE_REGISTRY="$T/registry"
ssh-keygen -q -t ed25519 -N '' -C bootstrap -f "$T/bootstrap"
cp "$T/bootstrap.pub" "$G/home/.ssh/authorized_keys"
BASE="example/ci-base:1"; NEW="example/ci-base:1-rust"
mkdir -p "$G/docker/images/example_ci-base@1/usr/local/bin" "$G/docker/images/example_ci-base@1/opt" \
  "$G/docker/images/example_ci-base@1/tmp"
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
for t in ci-tool-a ci-tool-b; do tool "$G/docker/images/example_ci-base@1" $t; tool "$PINDIR" $t; done
# The base declares a non-root default user (as the GNOME runtime images do with "build"): installers must run as
# root and the built image must keep that user. The ROS base has none and must build exactly as before.
echo build > "$G/docker/images/example_ci-base@1/.user"
mkdir -p "$G/docker/images/example_ci-thin@1/usr/local/bin" "$G/docker/images/example_ci-thin@1/tmp"
tool "$G/docker/images/example_ci-thin@1" ci-tool-a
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
# Every download is in the cache already. Where one is not accepted, the role asks this address, where nobody answers.
URL=https://127.0.0.1:9
GOOD=rust-1.100.1-x86_64-unknown-linux-gnu.tar.xz BAD=rust-9.9.9-x86_64-unknown-linux-gnu.tar.xz
# The settings of every guest, as a site keeps them in its group_vars. ask (machines.sh) changes some for one run.
RUST="{\"name\": \"$NEW\", \"from\": \"$BASE\",
  \"toolchains\": [{\"name\": \"rust\", \"version\": \"1.100.1\", \"file\": \"$GOOD\", \"checksum\": \"sha512:$(sha512 $GOOD)\",
    \"url\": \"$URL/$GOOD\"}],
  \"smoke_checks\": [{\"command\": \"echo base ok\", \"expect\": [\"base ok\"]}]}"
ROS="{\"name\": \"$ROSNEW\", \"from\": \"$ROSBASE\", \"from_pull\": \"$PIN\",
  \"smoke_checks\": [{\"command\": \"echo ros ok\", \"expect\": [\"ros ok\"]}]}"
mkdir "$T/group_vars"
cat > "$T/group_vars/guests.yml" <<EOF
ai_forgejo_ci_state: "present"
forgejo_ci_guest_identity_bootstrap_key_file: "$T/bootstrap"
forgejo_ci_image_docker_command: "$H/bin/fake-docker"
forgejo_ci_image_cache_dir: "$T/cache"
forgejo_ci_image_stage_dir: "{{ guest_dir }}/stage"
forgejo_ci_image_record_dir: "{{ guest_dir }}/record"
forgejo_ci_image_controller_docker_command: "$H/bin/fake-docker-controller"
forgejo_ci_image_required_commands: ["ci-tool-a", "ci-tool-b"]
forgejo_ci_image_images: [$RUST, $ROS]
EOF
images() { echo "\"forgejo_ci_image_images\": [$1]"; }
cat > "$T/play.yml" <<'EOF'
- name: "Manage the CI guest and its shared image"
  hosts: "guests"
  gather_facts: false
  # Several machines in one run must not stop each other: free, and no any_errors_fatal. Never for an image with
  # from_pull: retain.yml has a run_once part for those, which needs a guest's run of its own.
  strategy: "{{ 'free' if side_by_side | default(false) else 'linear' }}"
  any_errors_fatal: "{{ not side_by_side | default(false) }}"
  vars:
    forgejo_ci_guest_identity_state: "{{ ai_forgejo_ci_state }}"
    forgejo_ci_image_state: "{{ ai_forgejo_ci_state }}"
  tasks:
    - ansible.builtin.include_role:
        name: "cookscodeinc.docker.forgejo"
        tasks_from: "{{ 'ci_guest_identity' if ai_forgejo_ci_state == 'present' and not key_in_place | default(false)
                        else 'ci_guest_identity/connect' }}"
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
img() { [[ -d "$T/guests/${ADDRESS[$1]}/docker/images/$2" ]]; }
clean() {  # no staged file and no build container left on a machine
  local guest="$T/guests/${ADDRESS[$1]}"
  [[ ! -e "$guest/stage" && ! -e "$guest/docker/containers/cookscodeinc-ci-image-build" ]] || fail "leftovers on $1"
}

# Leftovers for the cleanup (option B, 2026-12-15): an older tag an earlier run recorded as created goes; a tag in the
# same repository the role never recorded (made by hand, as cookscodeinc/ci-python311:...-jq171 was in the manual run
# of 2026-12-15), another repository (even with the same owner) and a base the role did not import
# (example/ci-thin:1, used later) stay.
mkdir -p "$G/docker/images/example_ci-base@0-old" "$G/docker/images/example_ci-base@0-handmade" \
  "$G/docker/images/other_thing@1" "$G/docker/images/example_unrelated@1" "$G/record"
printf '{"names": [], "bases": [], "repos": [], "created": ["example/ci-base:0-old"]}\n' > "$G/record/applied.json"
echo "== 1. present: key bootstrapped, image built offline and proven, staging cleaned"
# The guest's image store gives the loaded base another ID than the controller (classic vs containerd store,
# as in the manual run of 2026-12-07); the import must still pass on equal content.
ask agent-ci-guest
FAKE_DOCKER_LOAD_NEW_ID=1 run
ok agent-ci-guest
img agent-ci-guest 'example_ci-base@1-rust' || fail "image not built"
[[ -x "$G/docker/images/example_ci-base@1-rust/usr/local/bin/rustc" ]] || fail "rustc missing"
clean agent-ci-guest
grep -q 'is ready on agent-ci-guest' "$T/out.log" || fail "report"
[[ $(cat "$G/docker/images/example_ci-base@1-rust/.user") == build ]] || fail "base user not kept"
grep -q -- "--user 0:0 example/ci-base:1 " "$G/docker.log" || fail "installers did not run as root"
grep -q -- "--change USER build" "$G/docker.log" || fail "base user not restored in the commit"
! grep -E -- "--user 0:0 $ROSBASE " "$G/docker.log" >/dev/null || fail "a root base must build as before"
img agent-ci-guest 'example_ros-base@lyrical-ab' || fail "pinned base not imported"
[[ $(cat "$G/docker/images/example_ros-base@lyrical-ab/.layers") == "$(cat "$PINDIR/.layers")" ]] \
  || fail "imported base is not the pinned image"
[[ $(cat "$G/docker/images/example_ros-base@lyrical-ab/.id") != "$(cat "$PINDIR/.id")" ]] \
  || fail "scenario must load into a store with a different image ID"
img agent-ci-guest 'example_ci-ros@lyrical-ab' || fail "ros image not built"
[[ -f "$T/cache/example_ros-base_lyrical-ab.tar" ]] || fail "base archive not cached"
[[ $(stat -c %a "$T/cache/example_ros-base_lyrical-ab.tar") == 600 ]] || fail "archive not private"
grep -q 'example/ci-ros:lyrical-ab is ready' "$T/out.log" || fail "ros report"
[[ $(wc -l < "$G/home/.ssh/authorized_keys") == 1 ]] && ! grep -q bootstrap "$G/home/.ssh/authorized_keys" \
  || fail "bootstrap not revoked"

! img agent-ci-guest 'example_ci-base@0-old' || fail "an older tag this role recorded was kept"
img agent-ci-guest 'example_ci-base@0-handmade' || fail "a tag this role never recorded was removed"
python3 -c 'import json,sys; c=json.load(open(sys.argv[1]))["created"]; assert "example/ci-base:1-rust" in c, c
assert "example/ci-base:0-old" not in c and "example/ci-base:0-handmade" not in c, c' "$G/record/applied.json" \
  || fail "the created list is wrong"
img agent-ci-guest 'other_thing@1' || fail "an image of another owner was removed"
img agent-ci-guest 'example_unrelated@1' || fail "an image in a repository the role does not own was removed"
img agent-ci-guest 'example_ci-thin@1' || fail "a base the role did not import was removed"
grep -q 'example/ci-base:1-rust' "$G/record/applied.json" || fail "applied list not recorded"
python3 -c 'import json,sys; [json.load(open(f)) for f in sys.argv[1:]]' "$G/record/applied.json" \
  || fail "the guest record is not one JSON document"
if [[ -e "$G/record/applied-controller.json" ]]; then
  python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$G/record/applied-controller.json" \
    || fail "the controller record is not one JSON document"
fi
echo "== 2. repeat: nothing to build"
ask agent-ci-guest
run
unchanged agent-ci-guest

echo "== 3. guests side by side, one image each"
for name in failing-toolchain missing-command own-commands complete-base md5-checksum; do
  copy_machine agent-ci-guest $name
done
tool "$T/guests/${ADDRESS[complete-base]}/docker/images/example_ci-thin@1" ci-tool-b
toolchain() {  # IMAGE FILE VERSION CHECKSUM
  images "{\"name\": \"$1\", \"from\": \"$BASE\", \"toolchains\": [{\"name\": \"rust\", \"version\": \"$3\", \"file\": \"$2\",
    \"checksum\": \"$4\", \"url\": \"$URL/$2\"}]}"
}
thin="{\"name\": \"example/ci-thin:1-checked\", \"from\": \"example/ci-thin:1\"}"
ask failing-toolchain "{\"key_in_place\": true, $(toolchain example/ci-base:1-bad $BAD 9.9.9 "$(sha $BAD)")}"
ask missing-command "{\"key_in_place\": true, $(images "$thin")}"
ask complete-base "{\"key_in_place\": true, $(images "$thin")}"
ask own-commands "{\"key_in_place\": true,
  $(images '{"name": "example/ci-thin:1-own", "from": "example/ci-thin:1", "required_commands": ["ci-tool-a"]}')}"
ask md5-checksum "{\"key_in_place\": true,
  $(toolchain example/ci-base:1-md5 $GOOD 1.100.1 "md5:$(md5sum "$T/cache/$GOOD" | cut -d' ' -f1)")}"
run -e '{"side_by_side": true}'
echo "= a failing toolchain leaves no tag and the base untouched"
failed failing-toolchain
said failing-toolchain 'example/ci-base:1 is unchanged'
! img failing-toolchain 'example_ci-base@1-bad' || fail "bad tag left"
img failing-toolchain 'example_ci-base@1' || fail "base touched"
clean failing-toolchain
echo "= every required command is checked on its own: a base without the second one gives no image"
# The manual run of 2026-12-07 failed on `command -v python3 useradd runuser`: dash printed only the first name.
# Scenario 1 already proved that two names that both exist pass on this /bin/sh.
failed missing-command
said missing-command 'failed at \"Prove every toolchain works offline in the new image\"'
! img missing-command 'example_ci-thin@1-checked' || fail "thin tag left"
img missing-command 'example_ci-thin@1' || fail "thin base touched"
ok complete-base
img complete-base 'example_ci-thin@1-checked' || fail "complete base gave no image"
echo "= an image that runs another workflow lists its own required commands"
ok own-commands
img own-commands 'example_ci-thin@1-own' || fail "own required commands gave no image"
echo "= an unsupported checksum algorithm is refused before anything changes"
failed md5-checksum
said md5-checksum 'sha256:, sha384: or sha512:'
! img md5-checksum 'example_ci-base@1-md5' || fail "built with md5"

echo "== 4. absent: tags and imported base removed, own base kept, key revoked and removed"
ask agent-ci-guest '{"ai_forgejo_ci_state": "absent"}'
run
ok agent-ci-guest
! img agent-ci-guest 'example_ci-base@1-rust' || fail "tag left"
img agent-ci-guest 'example_ci-base@1' || fail "base removed"
! img agent-ci-guest 'example_ci-ros@lyrical-ab' && ! img agent-ci-guest 'example_ros-base@lyrical-ab' || fail "ros left"
[[ ! -s "$G/home/.ssh/authorized_keys" && ! -e "$T/ctl/agent-ci-guest" ]] || fail "key left"

# absent left no admin key: the guest is provisioned again. The next runs find neither image nor imported base.
cp "$T/bootstrap.pub" "$G/home/.ssh/authorized_keys"
echo "== 5. a wrong checksum stops before anything reaches the guest"
ask agent-ci-guest "{$(toolchain "$NEW" $GOOD 1.100.1 "sha512:$(printf '0%.0s' {1..128})")}"
run
failed agent-ci-guest
said agent-ci-guest 'failed: [agent-ci-guest -> localhost] (item=rust 1.100.1)'  # the download, on the controller
! img agent-ci-guest 'example_ci-base@1-rust' || fail "built with bad checksum"

echo "== 6. an import whose loaded image differs from the pinned pull is refused and removed"
ask agent-ci-guest "{\"key_in_place\": true, $(images "$ROS")}"
FAKE_DOCKER_LOAD_TAMPER=1 run
failed agent-ci-guest
said agent-ci-guest 'is not the image pulled from'
! img agent-ci-guest 'example_ros-base@lyrical-ab' && ! img agent-ci-guest 'example_ci-ros@lyrical-ab' \
  || fail "unproven base kept"
[[ ! -e "$G/stage" ]] || fail "staged archive left"

echo "== 7. same layers but a different image config is refused, and the loaded image is removed too"
ask agent-ci-guest "{\"key_in_place\": true, $(images "$ROS")}"
FAKE_DOCKER_LOAD_TAMPER_CONFIG=1 run
failed agent-ci-guest
said agent-ci-guest 'layers, platform or config differ'
said agent-ci-guest "the guest's copy was removed"
! img agent-ci-guest 'example_ros-base@lyrical-ab' && ! img agent-ci-guest 'example_ci-ros@lyrical-ab' \
  || fail "unproven base kept"
[[ -z $(grep -l INJECTED "$G"/docker/images/*/.config 2>/dev/null) ]] || fail "loaded image left on the guest"
[[ ! -e "$G/stage" ]] || fail "staged archive left"

echo "== 8. the whole play again: a guest after absent and three refused runs gets both images"
ask agent-ci-guest
run
ok agent-ci-guest
img agent-ci-guest 'example_ci-base@1-rust' || fail "not built with the right checksum"
img agent-ci-guest 'example_ros-base@lyrical-ab' && img agent-ci-guest 'example_ci-ros@lyrical-ab' \
  || fail "not imported and built after the refused imports"

echo "== 9. retiring one image (state absent) removes its tag and its imported base, nothing else"
ask agent-ci-guest "{\"key_in_place\": true, $(images "$RUST, ${ROS%\}}, \"state\": \"absent\"}")}"
run
ok agent-ci-guest
! img agent-ci-guest 'example_ci-ros@lyrical-ab' && ! img agent-ci-guest 'example_ros-base@lyrical-ab' \
  || fail "retired image left"
img agent-ci-guest 'example_ci-base@1-rust' && img agent-ci-guest 'example_ci-base@1' || fail "other image touched"
ask agent-ci-guest '{"key_in_place": true}'
run
ok agent-ci-guest
img agent-ci-guest 'example_ci-ros@lyrical-ab' || fail "re-added image not rebuilt"

echo "== 10. teardown: also the controller downloads of the listed toolchains"
ask agent-ci-guest '{"ai_forgejo_ci_state": "teardown"}'
run
ok agent-ci-guest
! img agent-ci-guest 'example_ci-base@1-rust' || fail "tag left"
[[ ! -e "$T/cache/$GOOD" && -e "$T/cache/$BAD" ]] || fail "teardown cache: $(ls "$T/cache")"
[[ ! -e "$T/cache/example_ros-base_lyrical-ab.tar" ]] || fail "base archive left"
[[ ! -e "$T/ctl-docker/images/example_ros-base@lyrical-ab" ]] || fail "controller tag left"
[[ ! -e "$T/ctl/agent-ci-guest" ]] || fail "key left"
! grep -q 'does not support when conditional' "$T/all.log" || fail "reset_connection warning"
echo "ALL IMAGE CHECKS PASSED"
