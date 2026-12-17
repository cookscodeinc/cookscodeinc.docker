#!/bin/sh
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Install the official git-cliff release archive (git-cliff-<version>-<target>.tar.gz, given as $1) offline:
# its git-cliff binary goes to $BIN.
set -eu
archive=$1
bin=${BIN:-/usr/local/bin}
work=${WORK:-/tmp}/git-cliff-src
rm -rf "$work"
mkdir -p "$work" "$bin"
tar -xzf "$archive" -C "$work"
found=$(find "$work" -type f -name git-cliff | head -n 1)
[ -n "$found" ] || { echo "git-cliff binary not found in $archive" >&2; exit 1; }
install -m 0755 "$found" "$bin/git-cliff"
rm -rf "$work"
"$bin/git-cliff" --version
