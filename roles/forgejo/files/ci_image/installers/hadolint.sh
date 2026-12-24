#!/bin/sh
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Install the official hadolint release binary (hadolint-linux-x86_64, given as $1) offline into $BIN.
set -eu
bin=${BIN:-/usr/local/bin}
mkdir -p "$bin"
install -m 0755 "$1" "$bin/hadolint"
"$bin/hadolint" --version
