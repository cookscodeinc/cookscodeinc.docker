#!/bin/sh
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# msys2-package: unpack one checksum-verified MSYS2 package (<name>-<version>-any.pkg.tar.zst, given as $1, from
# https://repo.msys2.org/mingw/<environment>/) under $MSYS2_ROOT (/opt/msys2), keeping its environment folder
# (ucrt64/...), for cross-building Windows programs on Linux: Debian's pkg-config reads the .pc files with
# PKG_CONFIG_SYSROOT_DIR=$MSYS2_ROOT. The package list must hold every dependency (pacman does not run here).
# pacman's metadata files and its install hooks (usr/share/libalpm: schema compiling, pixbuf loader cache, icon
# cache) are left out: they only run inside MSYS2; the apps' bundling step does what they need.
# Needs zstd (a debian-package toolchain in the same image, installed before this runs).
set -eu
pkg=$1
root=${MSYS2_ROOT:-/opt/msys2}
command -v zstd > /dev/null || { echo "msys2-package needs zstd in the image" >&2; exit 1; }
# Only the environment folders, pacman's metadata files and its hook folder; anything else (absolute paths, "..")
# is refused before a single file is written.
allowed='^(ucrt64|clang64|clangarm64|mingw64)(/|$)|^\.(BUILDINFO|MTREE|PKGINFO|INSTALL)$|^usr/(share/(libalpm(/.*)?)?)?$'
if tar --zstd -tf "$pkg" | grep -Ev "$allowed" | grep -q .; then
  echo "$(basename "$pkg"): has files outside an MSYS2 environment folder" >&2
  exit 1
fi
if tar --zstd -tf "$pkg" | grep -q '\.\./\|/\.\.$'; then
  echo "$(basename "$pkg"): has a .. path" >&2
  exit 1
fi
mkdir -p "$root"
tar --zstd -xf "$pkg" -C "$root" --no-same-owner \
  --exclude=.BUILDINFO --exclude=.MTREE --exclude=.PKGINFO --exclude=.INSTALL --exclude=usr
name=$(basename "$pkg" .pkg.tar.zst)
name=${name%-any}
echo "$name" >> "$root/packages.list"
echo "msys2 $name"
