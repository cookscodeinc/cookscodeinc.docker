#!/bin/sh
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Install the official actionlint release archive (actionlint_<version>_linux_amd64.tar.gz, given as $1)
# offline: the single actionlint binary goes to $BIN.
set -eu
archive=$1
bin=${BIN:-/usr/local/bin}
work=${WORK:-/tmp}/actionlint-src
rm -rf "$work"
mkdir -p "$work" "$bin"
tar -xzf "$archive" -C "$work" actionlint
install -m 0755 "$work/actionlint" "$bin/actionlint"
rm -rf "$work"
"$bin/actionlint" -version
