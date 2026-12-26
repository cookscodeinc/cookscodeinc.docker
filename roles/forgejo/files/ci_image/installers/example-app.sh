#!/bin/sh
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# example-app: Cook's Code, Inc.'s MSI builder (command line only), from a example-app release's
# example-app-<version>-x86_64-linux-gnu.tar.xz (given as $1): the program goes to /usr/local/bin, its licence files to
# /usr/local/share/doc/example-app-<version>. It builds MSIs with wixl, which the image needs too (for example Debian's
# wixl as a debian-package toolchain). example-app's releases are private: list it with `private: true`.
set -eu
tarball=$1
work=${WORK:-/tmp}
name=$(basename "$tarball" .tar.xz)
version=${name#example-app-}
version=${version%-x86_64-linux-gnu}
case $name in
  example-app-*-x86_64-linux-gnu) ;;
  *) echo "$(basename "$tarball"): not a example-app-<version>-x86_64-linux-gnu.tar.xz" >&2; exit 1 ;;
esac
src=$work/example-app-src
rm -rf "$src"
mkdir "$src"
tar -xJf "$tarball" -C "$src" --no-same-owner
test -x "$src/$name/example-app" || { echo "$(basename "$tarball") has no $name/example-app" >&2; exit 1; }
bin=${BIN:-/usr/local/bin}
doc=${DOC:-/usr/local/share/doc}/example-app-$version
mkdir -p "$bin"
install -m 755 "$src/$name/example-app" "$bin/example-app"
mkdir -p "$doc"
for file in "$src/$name"/*; do
  [ "$(basename "$file")" = example-app ] || install -m 644 "$file" "$doc/"
done
rm -rf "$src"
echo "example-app $version"
