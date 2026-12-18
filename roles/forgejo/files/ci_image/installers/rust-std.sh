#!/bin/sh
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# rust-std: add one more compilation target to the Rust the image already has, offline, from the official
# standalone component tarball (rust-std-<version>-<target>.tar.xz, given as $1). It goes into the sysroot of the
# image's rustc (from the base image or an earlier `rust` toolchain in the same list), whose version must match.
# Cross-compiling may also need the target's linker, for example Debian's MinGW-w64 as debian-package toolchains.
set -eu
tarball=$1
work=${WORK:-/tmp}
name=$(basename "$tarball" .tar.xz)
target=${name#rust-std-*-}
version=${name#rust-std-}
version=${version%-"$target"}
case $(rustc --version) in
  "rustc $version "*) ;;
  *) echo "rust-std $version does not match $(rustc --version)" >&2; exit 1 ;;
esac
sysroot=$(rustc --print sysroot)
src=$work/rust-std-src
rm -rf "$src"
mkdir "$src"
tar -xJf "$tarball" -C "$src" --strip-components=1
"$src/install.sh" --prefix="$sysroot" --disable-ldconfig --components="rust-std-$target" \
  > "$work/rust-std-install.log" 2>&1 || { tail -40 "$work/rust-std-install.log"; exit 1; }
rm -rf "$src" "$work/rust-std-install.log"
test -d "$sysroot/lib/rustlib/$target/lib"
echo "rust-std $version $target"
