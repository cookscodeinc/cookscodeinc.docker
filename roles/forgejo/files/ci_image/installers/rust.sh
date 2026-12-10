#!/bin/sh
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Install an official Rust standalone tarball (rust-<version>-<target>.tar.xz, given as $1) offline into
# $OPT/rust and link its commands into $BIN: rustc, cargo, the target's std, clippy and rustfmt.
set -eu
tarball=$1
opt=${OPT:-/opt}
bin=${BIN:-/usr/local/bin}
work=${WORK:-/tmp}
target=$(basename "$tarball" .tar.xz)
target=${target#rust-*-}
src=$work/rust-src
rm -rf "$src"
mkdir "$src"
tar -xJf "$tarball" -C "$src" --strip-components=1
"$src/install.sh" --prefix="$opt/rust" --disable-ldconfig \
  --components="rustc,cargo,rust-std-$target,clippy-preview,rustfmt-preview" \
  > "$work/rust-install.log" 2>&1 || { tail -40 "$work/rust-install.log"; exit 1; }
for tool in "$opt"/rust/bin/*; do ln -sf "$tool" "$bin/$(basename "$tool")"; done
rm -rf "$src" "$work/rust-install.log"
PATH=$bin:$PATH
rustc --version
cargo --version
cargo clippy --version
rustfmt --version
