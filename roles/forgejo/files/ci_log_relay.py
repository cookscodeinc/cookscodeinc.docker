# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only relay that serves finished Forgejo Actions job logs to the local agent.

Runs once per connection (systemd socket activation, Accept=yes): reads one JSON
request line from standard input and writes one JSON response line to standard
output.

Request:  {"repository": "owner/name", "task": 123}
Response: {"ok": true, "repository": ..., "task": ..., "bytes": N,
           "truncated": bool, "log": "..."}
          {"ok": false, "error": "..."}

Forgejo 15 stores a finished job's log at
``<actions_log>/<owner>/<repo>/<task % 256 as 2 hex digits>/<task>.log``, with
``.zst`` appended when log compression is enabled (modules/actions/log.go,
models/actions/task.go). Because the repository is part of the path, a request
can only ever reach logs of the named repository, and only repositories on the
configured allowlist are served. Logs of running jobs live in Forgejo's database
until the job ends and are reported as not yet available.
"""

import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, BinaryIO

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
MAX_REQUEST = 4096
MAX_TASK = 2**53
# Decompressed bytes read before keeping only the tail; bounds memory for huge logs.
MAX_SCAN = 64 * 1024 * 1024
NOT_STORED = "no stored log for this task (unknown task, or the job is still running)"


class RefusedError(Exception):
    """A request the relay will not serve; the message is safe to return."""


def load_config(path: Path) -> dict[str, Any]:
    config = json.loads(path.read_text(encoding="utf-8"))
    root = Path(config["log_root"])
    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("log_root must be an absolute path")
    repositories = config["repositories"]
    if not isinstance(repositories, list) or not repositories:
        raise ValueError("repositories must be a non-empty list")
    for full in repositories:
        owner, _, name = str(full).partition("/")
        if not (NAME.fullmatch(owner) and NAME.fullmatch(name)):
            raise ValueError(f"invalid repository {full!r}")
    max_bytes = int(config["max_bytes"])
    if not 1024 <= max_bytes <= 16 * 1024 * 1024:
        raise ValueError("max_bytes must be between 1 KiB and 16 MiB")
    return {
        "log_root": root,
        "repositories": set(repositories),
        "max_bytes": max_bytes,
        "zstd": config.get("zstd", "/usr/bin/zstd"),
    }


def parse_request(raw: bytes, config: dict[str, Any]) -> tuple[str, int]:
    if len(raw) > MAX_REQUEST:
        raise RefusedError("request too large")
    try:
        request = json.loads(raw.strip().decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RefusedError("request is not JSON") from error
    if not isinstance(request, dict) or set(request) != {"repository", "task"}:
        raise RefusedError("request must contain exactly repository and task")
    repository, task = request["repository"], request["task"]
    if not isinstance(repository, str) or repository not in config["repositories"]:
        raise RefusedError("repository is not available to the agent")
    if isinstance(task, bool) or not isinstance(task, int) or not 0 < task < MAX_TASK:
        raise RefusedError("task must be a positive integer")
    return repository, task


def log_paths(root: Path, repository: str, task: int) -> tuple[Path, Path]:
    base = root.joinpath(*repository.split("/"), f"{task % 256:02x}", f"{task}.log")
    return base.with_name(base.name + ".zst"), base


def open_inside(root: Path, path: Path) -> BinaryIO | None:
    """Open a regular file below root without following a symbolic link at any level."""
    relative = path.relative_to(root)
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    except FileNotFoundError as error:
        raise RefusedError("log storage is unavailable") from error
    try:
        for part in relative.parts[:-1]:
            try:
                nxt = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
                )
            except FileNotFoundError:
                return None
            except OSError as error:
                # Linux reports a symbolic link opened this way as "not a directory".
                raise RefusedError("log path is not a plain directory") from error
            os.close(fd)
            fd = nxt
        try:
            leaf = os.open(relative.parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
        except FileNotFoundError:
            return None
        except OSError as error:
            raise RefusedError("log is not a plain file") from error
    finally:
        os.close(fd)
    handle = os.fdopen(leaf, "rb")
    if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
        handle.close()
        raise RefusedError("log is not a plain file")
    return handle


def tail(stream: BinaryIO, max_bytes: int) -> tuple[bytes, bool, int]:
    """Keep the last max_bytes of at most MAX_SCAN bytes.

    Returns (data, truncated, total bytes read).
    """
    kept = bytearray()
    total = 0
    while chunk := stream.read(1024 * 1024):
        total += len(chunk)
        kept += chunk
        if len(kept) > max_bytes:
            del kept[: len(kept) - max_bytes]
        if total >= MAX_SCAN:
            break
    return bytes(kept), total > len(kept), total


def read_log(config: dict[str, Any], repository: str, task: int) -> dict[str, Any]:
    root: Path = config["log_root"]
    compressed, plain = log_paths(root, repository, task)
    handle = open_inside(root, compressed)
    if handle is not None:
        with handle:
            process = subprocess.Popen(
                [config["zstd"], "-d", "-c", "-q"],
                stdin=handle,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
            )
            assert process.stdout is not None
            data, truncated, total = tail(process.stdout, config["max_bytes"])
            process.stdout.close()
            process.kill()
            process.wait(timeout=10)
    else:
        handle = open_inside(root, plain)
        if handle is None:
            raise RefusedError(NOT_STORED)
        with handle:
            data, truncated, total = tail(handle, config["max_bytes"])
    return {
        "ok": True,
        "repository": repository,
        "task": task,
        "bytes": total,
        "truncated": truncated,
        "log": data.decode("utf-8", errors="replace"),
    }


def serve(stdin: BinaryIO, stdout: BinaryIO, config: dict[str, Any]) -> dict[str, Any]:
    raw = stdin.readline(MAX_REQUEST + 1)
    try:
        repository, task = parse_request(raw, config)
        response = read_log(config, repository, task)
        audit = {
            "repository": repository,
            "task": task,
            "ok": True,
            "bytes": response["bytes"],
        }
    except RefusedError as error:
        response = {"ok": False, "error": str(error)}
        audit = {"ok": False, "error": str(error)}
    stdout.write(json.dumps(response).encode("utf-8") + b"\n")
    stdout.flush()
    return audit


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] == "--validate":
        load_config(Path(argv[2]))
        return 0
    if len(argv) != 2:
        print("usage: ci_log_relay.py CONFIG | --validate CONFIG", file=sys.stderr)
        return 2
    config = load_config(Path(argv[1]))
    audit = serve(sys.stdin.buffer, sys.stdout.buffer, config)
    print(json.dumps(audit), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
