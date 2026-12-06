# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Serve published artifacts on separate loopback-only hostnames."""

import http.server
import os
import re
import sys
from pathlib import Path
from typing import cast


class PreviewServer(http.server.ThreadingHTTPServer):
    root: Path
    aliases: set[str]


class Handler(http.server.SimpleHTTPRequestHandler):
    """Select a configured site by its exact local hostname."""

    def do_GET(self) -> None:
        if self.select_site():
            super().do_GET()

    def do_HEAD(self) -> None:
        if self.select_site():
            super().do_HEAD()

    def select_site(self) -> bool:
        server = cast(PreviewServer, self.server)
        match = re.fullmatch(
            r"([a-z0-9-]+)\.localhost:" + str(server.server_port),
            self.headers.get("Host", ""),
        )
        if not match or match[1] not in server.aliases:
            self.send_error(404)
            return False
        site = server.root / match[1]
        if not site.is_symlink() or not site.resolve().is_dir():
            self.send_error(404)
            return False
        self.directory = str(site.resolve())
        return True

    def list_directory(self, path: str | os.PathLike[str]) -> None:
        self.send_error(404)

    def end_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def main() -> None:
    server = PreviewServer(("127.0.0.1", int(sys.argv[1])), Handler)
    server.root = Path(sys.argv[2])
    server.aliases = set(sys.argv[3:])
    server.serve_forever()


if __name__ == "__main__":
    main()
