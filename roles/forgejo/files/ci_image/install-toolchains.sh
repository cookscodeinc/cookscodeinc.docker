#!/bin/sh
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Runs inside the base CI image with --network none (role cookscodeinc.ai.ci_image). CTX holds the
# checksum-verified downloads, installers/<name>.sh and toolchains.list ("name file" per line).
# OPT, BIN and WORK can be overridden only to test without root.
set -eu
ctx=${CTX:-/ctx}
# Debian packages first (staged one by one, then installed together, offline), so the other installers can use
# them: a slim base may lack, for example, xz for the Rust tarball.
while read -r name file; do
  case $name in debian-package) ;; *) continue ;; esac
  sh "$ctx/installers/$name.sh" "$ctx/$file"
done < "$ctx/toolchains.list"
debs=${DEBIAN_PACKAGES:-/var/cache/cookscodeinc-ci-debs}
if [ -d "$debs" ]; then
  set -- "$debs"/*.deb
  if [ -e "$1" ]; then
    echo "installing $# Debian packages"
    DEBIAN_FRONTEND=noninteractive ${APT_GET:-apt-get} install -y --no-install-recommends "$@"
  fi
  rm -rf "$debs"
fi

while read -r name file; do
  case $name in ''|\#*|debian-package) continue ;; esac
  echo "installing $name from $file"
  sh "$ctx/installers/$name.sh" "$ctx/$file"
done < "$ctx/toolchains.list"
