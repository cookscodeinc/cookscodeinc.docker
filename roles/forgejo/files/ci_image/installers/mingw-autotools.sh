#!/bin/sh
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# mingw-autotools: cross-build one checksum-verified autotools release archive ($1, <name>-<version>.tar.bz2, .xz
# or .gz, as the project publishes it, with its generated configure script) for Windows with Debian's MinGW-w64
# UCRT compiler, and install it into MSYS2's UCRT64 folder under $MSYS2_ROOT (/opt/msys2/ucrt64), beside the
# msys2-package libraries it builds against (listed before it). For libraries MSYS2 has only in older versions (for
# example libimobiledevice 1.4.0 and its own libraries). Like MSYS2's packages, the files use the prefix /ucrt64,
# so Debian's pkg-config finds them with PKG_CONFIG_SYSROOT_DIR=$MSYS2_ROOT. libtool's .la files are left out (as
# Debian and MSYS2 do), so later builds link through pkg-config. No Python bindings are built.
# The compilers are named explicitly (CC=<host>-gcc, CXX=<host>-g++): without them configure falls back to the Linux
# compilers for C++ (libplist++), which then fails at link time with an unclear error.
# Needs make (the base image's), x86_64-w64-mingw32ucrt-gcc and -g++ (debian-package toolchains:
# gcc-mingw-w64-ucrt64 and g++-mingw-w64-ucrt64).
set -eu
archive=$1
root=${MSYS2_ROOT:-/opt/msys2}
host=${MINGW_HOST:-x86_64-w64-mingw32ucrt}
work=${WORK:-/tmp}
name=$(basename "$archive")
name=${name%.tar.*}
# Everything below one folder named after the archive; anything else (absolute paths, "..") is refused before a
# single file is written.
if tar -tf "$archive" | grep -v "^$name/" | grep -q .; then
  echo "$(basename "$archive"): has files outside $name/" >&2
  exit 1
fi
if tar -tf "$archive" | grep -q '\.\./\|/\.\.$'; then
  echo "$(basename "$archive"): has a .. path" >&2
  exit 1
fi
src=$work/mingw-autotools-src
log=$work/mingw-autotools.log
rm -rf "$src"
mkdir -p "$src" "$root/ucrt64"
tar -xf "$archive" -C "$src" --no-same-owner
export PKG_CONFIG_ALLOW_CROSS=1 PKG_CONFIG_SYSROOT_DIR="$root" PKG_CONFIG_LIBDIR="$root/ucrt64/lib/pkgconfig"
export PKG_CONFIG_PATH=
(
  cd "$src/$name"
  ./configure --host="$host" --prefix=/ucrt64 --enable-shared --disable-static --without-cython \
    CC="$host-gcc" CXX="$host-g++" CPPFLAGS="-I$root/ucrt64/include" LDFLAGS="-L$root/ucrt64/lib"
  make -j"$(nproc)"
  make install DESTDIR="$root"
) > "$log" 2>&1 || { tail -60 "$log"; exit 1; }
find "$root/ucrt64/lib" -maxdepth 1 -name '*.la' -delete
rm -rf "$src" "$log"
echo "$name" >> "$root/packages.list"
echo "mingw-autotools $name"
