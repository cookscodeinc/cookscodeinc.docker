# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Create (once) and verify the local Flatpak mirror's signing key.

Run as the mirror account: ``flatpak_key.py GNUPG_HOME PUBLIC_DIR "Name <email>"``. Without a secret key in
GNUPG_HOME, generate one (Ed25519, signing only, no passphrase: the key never leaves this host and only the mirror
account can read it). Then export the public key to PUBLIC_DIR/key.gpg and print
``{"changed": bool, "fingerprint": "..."}``. An existing key is reused, never replaced; to replace it, remove the
mirror with its data (state teardown) and install again.
"""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path


def gpg(home: Path, *args: str) -> str:
    result = subprocess.run(
        ["gpg", "--homedir", str(home), "--batch", "--no-tty", *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    if result.returncode != 0:
        raise RuntimeError(f"gpg {args[0]} failed: {result.stderr.strip()[-1000:]}")
    return result.stdout


def fingerprints(home: Path) -> list[str]:
    """Fingerprints of the secret (primary) keys."""
    found, primary = [], False
    for line in gpg(home, "--with-colons", "--list-secret-keys").splitlines():
        fields = line.split(":")
        if fields[0] == "sec":
            primary = True
        elif fields[0] == "fpr" and primary:
            found.append(fields[9])
            primary = False
    return found


def main(home: Path, public: Path, uid: str) -> dict[str, object]:
    info = home.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("The key directory must be a private directory of the mirror account")
    changed = False
    keys = fingerprints(home)
    if not keys:
        gpg(home, "--pinentry-mode", "loopback", "--passphrase", "", "--quick-generate-key", uid, "ed25519", "sign", "never")
        keys = fingerprints(home)
        changed = True
    if len(keys) != 1:
        raise ValueError("Expected exactly one signing key")
    exported = subprocess.run(
        ["gpg", "--homedir", str(home), "--batch", "--export", keys[0]], capture_output=True, check=True, timeout=60
    ).stdout
    if not exported:
        raise ValueError("The public key could not be exported")
    target = public / "key.gpg"
    if not target.exists() or target.read_bytes() != exported:
        pending = public / "key.gpg.new"
        pending.write_bytes(exported)
        os.chmod(pending, 0o644)
        os.replace(pending, target)
        changed = True
    return {"changed": changed, "fingerprint": keys[0]}


if __name__ == "__main__":
    print(json.dumps(main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])))
