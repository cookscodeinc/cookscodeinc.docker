# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Serve the local Flatpak mirror's published files, read only.

``flatpak_serve.py ADDRESS PORT DIRECTORY``. Only GET and HEAD; no directory listings; paths are resolved inside
DIRECTORY and anything that resolves outside it (for example through a symbolic link) is refused.
"""

import functools
import http.server
import os
import sys
from pathlib import Path
from typing import Any


class Handler(http.server.SimpleHTTPRequestHandler):
    """Static files from the published directory and nothing else."""

    server_version = "flatpak-mirror"
    sys_version = ""

    def log_message(self, *args: Any) -> None:
        return

    def list_directory(self, path: str | os.PathLike[str]) -> None:  # type: ignore[override]
        self.send_error(404)
        return None

    def translate_path(self, path: str) -> str:
        translated = super().translate_path(path)
        root = Path(self.directory).resolve()
        resolved = Path(translated).resolve()
        if resolved != root and root not in resolved.parents:
            return str(root / ".refused")
        return translated

    def do_POST(self) -> None:
        self.send_error(405)

    do_PUT = do_DELETE = do_PATCH = do_POST


def main(argv: list[str]) -> None:
    address, port, directory = argv[0], int(argv[1]), argv[2]
    if not Path(directory).is_dir():
        raise SystemExit("The published directory does not exist")
    handler = functools.partial(Handler, directory=directory)
    http.server.ThreadingHTTPServer.allow_reuse_address = True
    http.server.ThreadingHTTPServer((address, port), handler).serve_forever()


if __name__ == "__main__":
    main(sys.argv[1:])
