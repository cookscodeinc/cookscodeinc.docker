#!/bin/sh
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Keep a checksum-verified source archive ($1) for flatpak-builder --extra-sources=$FLATPAK_SOURCES, at
# downloads/<sha256>/<file name>, where flatpak-builder looks before it would download a manifest source.
set -eu
dir=${FLATPAK_SOURCES:-/opt/flatpak-sources}
sum=$(sha256sum "$1" | cut -d ' ' -f 1)
target="$dir/downloads/$sum/$(basename "$1")"
mkdir -p "$(dirname "$target")"
install -m 0644 "$1" "$target"
echo "$target"
