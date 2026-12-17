# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apply the Ansible-managed DeepSeek Harness settings as the dedicated user.

Reads one JSON object on stdin:
  {"patch": "<YAML>", "set": {"NAME": "value"}, "unset": ["NAME"]}

Writes ``~/.dsh/cordis.patch.yml`` (machine-wide dsh overrides) and updates
``~/.dsh/.env`` (dsh's lowest-precedence credential source). Never follows
symlinks, only touches files owned by the calling user, and never prints a
secret. Prints ``changed`` or ``ok`` on the first line, then
``api-key-configured=<true|false>``.
"""

import json
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


def fail(message):
    sys.exit(f"deepseek-configure: {message}")


def secure_directory(path):
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    status = os.lstat(path)
    if not stat.S_ISDIR(status.st_mode) or status.st_uid != os.getuid():
        fail(f"{path} must be a real directory owned by the current user")
    os.chmod(path, 0o700)


def read_owned(path):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError as error:
        fail(f"{path} cannot be opened safely: {error.strerror}")
    with os.fdopen(descriptor, "rb") as handle:
        status = os.fstat(handle.fileno())
        if not stat.S_ISREG(status.st_mode) or status.st_uid != os.getuid():
            fail(f"{path} must be a regular file owned by the current user")
        return handle.read().decode("utf-8")


def write_atomic(path, text):
    if read_owned(path) == text:
        return False
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise
    return True


def env_name(line):
    name = line.split("=", 1)[0].strip()
    return name[len("export ") :].strip() if name.startswith("export ") else name


def update_env(text, values, removed):
    names = set(values) | set(removed)
    lines = [line for line in (text or "").splitlines() if env_name(line) not in names]
    lines += [f"{name}={values[name]}" for name in sorted(values)]
    return "\n".join(lines) + "\n" if lines else ""


def main():
    request = json.load(sys.stdin)
    patch = request.get("patch")
    values = request.get("set", {})
    removed = request.get("unset", [])
    if not isinstance(patch, str) or not patch.strip():
        fail("a non-empty patch is required")
    if not isinstance(values, dict) or not isinstance(removed, list):
        fail("set must be an object and unset a list")
    for name, value in values.items():
        if not NAME.match(name) or not isinstance(value, str) or not value:
            fail(f"invalid value for {name!r}")
        if any(character in value for character in "\r\n\0 \t\"'#"):
            fail(f"{name} contains characters a .env value cannot hold")
    for name in removed:
        if not isinstance(name, str) or not NAME.match(name):
            fail(f"invalid name {name!r}")

    home = Path.home() / ".dsh"
    secure_directory(home)
    changed = write_atomic(home / "cordis.patch.yml", patch)
    current = read_owned(home / ".env")
    updated = update_env(current, values, removed)
    if updated != (current or ""):
        changed = write_atomic(home / ".env", updated) or changed
    configured = any(env_name(line) == "DEEPSEEK_API_KEY" for line in updated.splitlines())
    print("changed" if changed else "ok")
    print(f"api-key-configured={str(configured).lower()}")


if __name__ == "__main__":
    main()
