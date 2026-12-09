#!/bin/sh
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# debian-package: stage one checksum-verified .deb (from the distribution's own archive, matching the base image's
# release) for install-toolchains.sh, which installs all staged packages together with apt-get before any other
# installer runs, so dependency order does not matter and the other installers can use them. Runs with --network none: the staged packages must
# include every dependency the base image does not already have.
set -eu
dir=${DEBIAN_PACKAGES:-/var/cache/cookscodeinc-ci-debs}
mkdir -p "$dir"
install -m 0644 "$1" "$dir/$(basename "$1")"
echo "staged $(basename "$1")"
