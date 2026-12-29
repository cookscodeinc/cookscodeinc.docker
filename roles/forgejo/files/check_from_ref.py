#!/usr/bin/python3
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run a program as it stands on a branch of the remote, not as a checkout happens to stand.

    check_from_ref.py --checkout DIR --ref origin/BRANCH -- PROGRAM [ARGUMENT ...]

The branch is fetched, its files are unpacked into an empty folder and the program runs there with what follows.
The checkout's own branch and files are not used or changed. Anything that fails ends with a status other than 0,
so a caller that only goes on after 0 does not go on.
"""

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

REFUSED = 3


def prepare(checkout: str, ref: str, folder: Path) -> None:
    """The files of the remote's branch, fetched now, in folder."""
    remote, _, branch = ref.partition("/")
    if not remote or not branch:
        raise ValueError(f"{ref!r} is not REMOTE/BRANCH")
    git = ["git", "-C", checkout]
    tracking = f"refs/remotes/{remote}/{branch}"
    subprocess.run(
        [*git, "fetch", "-q", "--no-tags", remote, f"+refs/heads/{branch}:{tracking}"], check=True, timeout=300
    )
    archive = folder / "tree.tar"
    subprocess.run([*git, "archive", "--output", str(archive), tracking], check=True, timeout=300)
    (folder / "tree").mkdir()
    subprocess.run(["tar", "-xf", str(archive), "-C", str(folder / "tree")], check=True, timeout=300)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--checkout", required=True, help="a clone whose remote has the branch")
    parser.add_argument("--ref", required=True, help="remote/branch, for example origin/develop")
    parser.add_argument("program", nargs=argparse.REMAINDER, help="-- the program and its arguments")
    args = parser.parse_args(argv)
    program = args.program[1:] if args.program[:1] == ["--"] else args.program
    if not program:
        parser.error("name the program to run after --")
    with tempfile.TemporaryDirectory(prefix="check-from-ref-") as name:
        folder = Path(name)
        try:
            prepare(args.checkout, args.ref, folder)
            return subprocess.run(program, cwd=folder / "tree", check=False).returncode
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"{args.ref} of {args.checkout} could not be prepared and checked: {error}", file=sys.stderr)
            return REFUSED


if __name__ == "__main__":
    sys.exit(main())
