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
# Windows file names ignore case, so Windows projects may link a system library as -lIphlpapi while MinGW-w64 on
# Linux ships libiphlpapi.a. A private folder of links with the first letter capitalised (libIphlpapi.a ->
# libiphlpapi.a) comes after the real library folder on the linker path, for this build only.
# With --disable-static, a static library in the result means libtool could not make the DLL (a missing import
# library): that stops the build too, instead of leaving a static-only library for the next one to trip over.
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
winlibs=$(dirname "$("$host-gcc" -print-file-name=libws2_32.a)")
case_links=$work/mingw-autotools-libs
rm -rf "$case_links"
mkdir -p "$case_links"
for lib in "$winlibs"/lib*.a; do
  base=${lib##*/lib}
  base=${base%.a}
  upper=$(printf '%s' "$base" | sed 's/^./\U&/')
  [ "$upper" = "$base" ] || [ -e "$winlibs/lib$upper.a" ] || ln -s "$lib" "$case_links/lib$upper.a"
done
marker=$work/mingw-autotools.start
touch "$marker"
export PKG_CONFIG_ALLOW_CROSS=1 PKG_CONFIG_SYSROOT_DIR="$root" PKG_CONFIG_LIBDIR="$root/ucrt64/lib/pkgconfig"
export PKG_CONFIG_PATH=
(
  cd "$src/$name"
  ./configure --host="$host" --prefix=/ucrt64 --enable-shared --disable-static --without-cython \
    CC="$host-gcc" CXX="$host-g++" CPPFLAGS="-I$root/ucrt64/include" LDFLAGS="-L$root/ucrt64/lib -L$case_links"
  make -j"$(nproc)"
  make install DESTDIR="$root"
) > "$log" 2>&1 || { tail -60 "$log"; exit 1; }
find "$root/ucrt64/lib" -maxdepth 1 -name '*.la' -delete
static=$(find "$root/ucrt64/lib" -maxdepth 1 -name 'lib*.a' ! -name '*.dll.a' -newer "$marker")
if [ -n "$static" ]; then
  echo "$name: libtool built only a static library (no DLL): $static" >&2
  tail -60 "$log"
  exit 1
fi
rm -rf "$src" "$log" "$case_links" "$marker"
echo "$name" >> "$root/packages.list"
echo "mingw-autotools $name"
