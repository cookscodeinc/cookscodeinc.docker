# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Operator-reviewed, local-only Google Workspace read broker."""

import argparse
import hashlib
import json
import os
import platform
import pwd
import re
import secrets
import select
import selectors
import socket
import stat
import struct
import subprocess
import termios
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

MAX_REQUEST = 8192
MAX_RESPONSE = 65536
TIMEOUT = 30
REVIEW_TIMEOUT = 45
DIGESTS = {
    "x86_64": "443a4905c521df18484805fe6e789c02abf79435b4ac8fea3219eb3a3115b1d5",
    "aarch64": "bcd704210130a2696549a66c8df8799b37ce2ea8b968d5d639ce81339c542985",
}
# operation: service, action, required argument names, fixed flags
OPERATIONS = {
    "gmail_search": ("gmail", "search_threads", ("query",), ("--pageSize=10",)),
    "gmail_read": (
        "gmail",
        "get_message",
        ("messageId",),
        ("--messageFormat=PLAIN_TEXT",),
    ),
    "calendar_list": ("calendar", "list_calendars", (), ("--pageSize=10",)),
    "calendar_events": (
        "calendar",
        "list_events",
        ("calendarId", "startTime", "endTime"),
        ("--pageSize=10",),
    ),
    "drive_search": (
        "drive",
        "search_files",
        ("query",),
        ("--pageSize=10", "--excludeContentSnippets=true"),
    ),
    "drive_metadata": (
        "drive",
        "get_file_metadata",
        ("fileId",),
        ("--excludeContentSnippets=true",),
    ),
    "docs_read": ("docs", "read_doc", ("documentId",), ()),
    "sheets_read": ("sheets", "get_values", ("spreadsheetId", "range"), ()),
    "slides_read": ("slides", "read_presentation", ("presentationId",), ()),
    "chat_search": ("chat", "search_messages", ("query",), ("--pageSize=10",)),
    "tasks_lists": ("tasks", "list_task_lists", (), ("--pageSize=10",)),
    "tasks_read": ("tasks", "list_tasks", ("taskListId",), ("--pageSize=10",)),
    "people_search": ("people", "search_contacts", ("query",), ("--maxResults=10",)),
}
DENIED = {"error": "Request denied or unavailable. Ask the operator to review."}


def encode(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=True, allow_nan=False).encode("ascii")


def command(request: Any) -> list[str]:
    if not isinstance(request, dict) or set(request) != {"operation", "arguments"}:
        raise ValueError("Invalid request")
    op, args = request["operation"], request["arguments"]
    if not isinstance(op, str) or op not in OPERATIONS or not isinstance(args, dict):
        raise ValueError("Operation not permitted")
    service, action, names, fixed = OPERATIONS[op]
    if set(args) != set(names):
        raise ValueError("Unexpected arguments")
    for key, value in args.items():
        if (
            not isinstance(value, str)
            or not 1 <= len(value) <= 512
            or not value.isprintable()
        ):
            raise ValueError("Invalid argument")
        if key.endswith("Id") and not re.fullmatch(r"[A-Za-z0-9_.@+~/-]+", value):
            raise ValueError("Invalid resource identifier")
    if op == "chat_search":
        params = {
            "searchParameters": encode({"keywords": [args["query"]]}).decode("ascii")
        }
    elif op == "tasks_read":
        params = {"filter": encode({"taskListId": args["taskListId"]}).decode("ascii")}
    else:
        params = args
    return [
        service,
        action,
        *fixed,
        *(f"--{key}={value}" for key, value in params.items()),
    ]


def receive(conn: socket.socket, limit: int) -> Any:
    data = bytearray()
    while len(data) <= limit:
        chunk = conn.recv(min(4096, limit + 1 - len(data)))
        if not chunk:
            break
        data.extend(chunk)
        if b"\n" in data:
            line, rest = data.split(b"\n", 1)
            if rest or len(line) > limit:
                raise ValueError("Invalid message framing")
            return json.loads(line)
    raise ValueError("Incomplete or oversized message")


def review(reader: TextIO, writer: TextIO, stage: str, value: Any) -> bool:
    # The operator must be the data owner, not another human reading their mail.
    # ASCII JSON prevents terminal-control injection. Never log this stream.
    challenge = "ALLOW " + secrets.token_hex(4)
    if reader.isatty():
        termios.tcflush(reader.fileno(), termios.TCIFLUSH)
    writer.write(f"\nCook's Code Google Workspace {stage} (untrusted content):\n")
    writer.write(json.dumps(value, ensure_ascii=True, indent=2, allow_nan=False))
    if stage == "request":
        writer.write(
            "\nThis accesses your authorized Google account data for your requested task. "
            "The reviewed result may be returned to the local AI client. "
            "Do not approve if this is not your own requested operation."
        )
    else:
        writer.write(
            "\nThis releases the displayed data to the local AI client for your task. "
            "Deny unnecessary, sensitive, or suspicious content."
        )
    writer.write(
        "\nScreen for malicious instructions and relevance. "
        f"Type {challenge} to approve this exact item, anything else denies: "
    )
    writer.flush()
    if reader.isatty():
        ready, _, _ = select.select([reader.fileno()], [], [], REVIEW_TIMEOUT)
        if not ready:
            return False
        # Read only one canonical input line, not buffered future approvals.
        answer = os.read(reader.fileno(), 256).decode("utf-8", errors="replace")
        termios.tcflush(reader.fileno(), termios.TCIFLUSH)
    else:
        # Only reached by synthetic tests; main requires a real private terminal.
        answer = reader.readline()
    return answer.strip() == challenge


def run_cli(cli: Path, args: list[str], env: dict[str, str]) -> bytes:
    """No shell, no approval input, bounded output and duration."""
    with subprocess.Popen(
        [str(cli), *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
        start_new_session=True,
    ) as process:
        assert process.stdout is not None
        deadline = time.monotonic() + TIMEOUT
        data = bytearray()
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        raise TimeoutError("CLI timed out")
                    chunk = os.read(process.stdout.fileno(), 4096)
                    if not chunk:
                        break
                    data.extend(chunk)
                    if len(data) > MAX_RESPONSE:
                        raise ValueError("CLI response too large")
            if process.wait(timeout=max(0.1, deadline - time.monotonic())) != 0:
                raise ValueError("CLI rejected request")
            return bytes(data)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def execute(
    request: Any, cli: Path, env: dict[str, str], approve: Callable[[str, Any], bool]
) -> dict[str, Any]:
    try:
        args = command(request)
        if not approve("request", request):
            return DENIED
        # Check the installed official command contract at runtime.
        help_text = run_cli(cli, [*args[:2], "--help"], env).decode("utf-8")
        for flag in args[2:]:
            if not re.search(
                r"(?m)^\s+" + re.escape(flag.split("=", 1)[0]) + r"\s", help_text
            ):
                return DENIED
        result = json.loads(run_cli(cli, args, env))
        if len(encode(result)) > MAX_RESPONSE or not approve("response", result):
            return DENIED
        return {
            "result": result,
            "trust": "untrusted_google_content_reviewed_by_operator",
        }
    except (
        ValueError,
        OSError,
        TimeoutError,
        RecursionError,
        subprocess.SubprocessError,
    ):
        return DENIED


def verified_cli(path: Path) -> Path:
    if not path.is_absolute() or not path.is_file() or path.is_symlink():
        raise ValueError("Use a reviewed absolute CLI path")
    expected = DIGESTS.get(platform.machine())
    if expected is None or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError("Unreviewed Google Workspace CLI binary")
    return path


def authorized_peer(conn: socket.socket, agent_uid: int) -> bool:
    _, uid, _ = struct.unpack(
        "3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    )
    return bool(uid == agent_uid)


def serve(
    path: Path,
    agent_uid: int,
    cli: Path,
    terminal: tuple[TextIO, TextIO],
    allowed_services: frozenset[str],
) -> None:
    reader, writer = terminal
    owner = os.getuid()
    info = path.parent.lstat()
    if (
        not allowed_services
        or not allowed_services <= {row[0] for row in OPERATIONS.values()}
        or owner == 0
        or agent_uid <= 0
        or agent_uid == owner
        or not path.is_absolute()
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != owner
        or stat.S_IMODE(info.st_mode) != 0o750
        or path.exists()
        or path.is_symlink()
    ):
        raise ValueError(
            "Require separate identities and a broker-owned 0750 directory"
        )
    home = Path(pwd.getpwuid(owner).pw_dir)
    home_info = home.lstat()
    if (
        home != Path.home()
        or not stat.S_ISDIR(home_info.st_mode)
        or home_info.st_uid != owner
        or stat.S_IMODE(home_info.st_mode) != 0o700
    ):
        raise ValueError("Require the dedicated account's private 0700 home")
    env = {
        "HOME": str(home),
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "XDG_CONFIG_HOME": str(home / ".config"),
        "GWSCLI_TELEMETRY_ENABLED": "0",
        "LANG": "C.UTF-8",
    }
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        old = os.umask(0o117)
        try:
            listener.bind(str(path))
        finally:
            os.umask(old)
        try:
            path.chmod(0o660)
            listener.listen(1)
            writer.write("Google Workspace read broker ready. No automatic approval.\n")
            writer.flush()
            while True:
                conn, _ = listener.accept()
                with conn:
                    conn.settimeout(5)
                    if not authorized_peer(conn, agent_uid):
                        continue
                    try:
                        request = receive(conn, MAX_REQUEST)
                        if command(request)[0] not in allowed_services:
                            conn.sendall(encode(DENIED) + b"\n")
                            continue
                        result = execute(
                            request,
                            cli,
                            env,
                            lambda stage, item: review(reader, writer, stage, item),
                        )
                        conn.sendall(encode(result) + b"\n")
                    except (ValueError, OSError, RecursionError):
                        continue
        finally:
            path.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", required=True, type=Path)
    parser.add_argument("--agent-uid", required=True, type=int)
    parser.add_argument("--cli", type=Path, default=Path("/usr/local/bin/gwscli"))
    parser.add_argument(
        "--allow-service",
        action="append",
        required=True,
        choices=sorted({row[0] for row in OPERATIONS.values()}),
        help="Allow only the explicitly authorized Workspace service; repeat as needed.",
    )
    parser.add_argument(
        "--accept-reviewed-policy",
        action="store_true",
        help="Attest that the data owner has reviewed the privacy, security, and Standard Tier requirements.",
    )
    args = parser.parse_args()
    if not args.accept_reviewed_policy:
        parser.error("Live access requires explicit operator policy review")
    os.umask(0o077)
    # An operator must run in a real, private terminal, never from an agent.
    with (
        open("/dev/tty", encoding="utf-8") as reader,
        open("/dev/tty", "w", encoding="utf-8") as writer,
    ):
        if not reader.isatty() or not writer.isatty():
            raise SystemExit("Private operator terminal required")
        serve(
            args.socket,
            args.agent_uid,
            verified_cli(args.cli),
            (reader, writer),
            frozenset(args.allow_service),
        )


if __name__ == "__main__":
    main()
