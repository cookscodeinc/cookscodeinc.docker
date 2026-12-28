#!/bin/sh
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# program-archive: one command-line program from a release archive <program>-<version>-<target>.tar.xz (given as $1),
# with a folder of that name in it that holds the program and its licence files. The program goes to /usr/local/bin,
# the other files to /usr/local/share/doc/<program>-<version>.
set -eu
tarball=$1
work=${WORK:-/tmp}
name=$(basename "$tarball" .tar.xz)
program=$(printf '%s\n' "$name" | sed -n 's/^\([a-z][a-z0-9_-]*\)-[0-9][0-9A-Za-z.+]*-[a-z0-9_]*-.*$/\1/p')
if [ -z "$program" ] || [ "$name.tar.xz" != "$(basename "$tarball")" ]; then
  echo "$(basename "$tarball"): not a <program>-<version>-<target>.tar.xz" >&2
  exit 1
fi
version=${name#"$program"-}
version=${version%%-*}
src=$work/program-archive-src
rm -rf "$src"
mkdir "$src"
tar -xJf "$tarball" -C "$src" --no-same-owner
test -x "$src/$name/$program" || { echo "$(basename "$tarball") has no $name/$program" >&2; exit 1; }
bin=${BIN:-/usr/local/bin}
doc=${DOC:-/usr/local/share/doc}/$program-$version
mkdir -p "$bin"
install -m 755 "$src/$name/$program" "$bin/$program"
mkdir -p "$doc"
for file in "$src/$name"/*; do
  [ "$(basename "$file")" = "$program" ] || install -m 644 "$file" "$doc/"
done
rm -rf "$src"
echo "$program $version"
