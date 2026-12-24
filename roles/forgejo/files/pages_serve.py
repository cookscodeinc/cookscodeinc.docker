# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Serve published artifacts and application previews on loopback-only hostnames."""

import http.client
import http.server
import os
import re
import sys
from pathlib import Path
from typing import cast

# Headers that describe one connection and must not be passed on by a relay.
HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}


class PreviewServer(http.server.ThreadingHTTPServer):
    root: Path
    aliases: set[str]
    # Host names forwarded unchanged to an application preview on a loopback port.
    apps: dict[str, int] = {}


class Handler(http.server.SimpleHTTPRequestHandler):
    """Select a configured site or application by its exact local hostname."""

    forwarded = False

    def do_GET(self) -> None:
        if self.forward():
            return
        if self.select_site():
            super().do_GET()

    def do_HEAD(self) -> None:
        if self.forward():
            return
        if self.select_site():
            super().do_HEAD()

    def do_POST(self) -> None:
        if not self.forward():
            self.send_error(405)

    def alias(self) -> str:
        server = cast(PreviewServer, self.server)
        match = re.fullmatch(
            r"([a-z0-9-]+)\.localhost:" + str(server.server_port),
            self.headers.get("Host", ""),
        )
        return match[1] if match else ""

    def forward(self) -> bool:
        """Relay the request to the application preview configured for this host."""
        server = cast(PreviewServer, self.server)
        port = server.apps.get(self.alias())
        if port is None:
            return False
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {
            name: value
            for name, value in self.headers.items()
            if name.lower() not in HOP_BY_HOP | {"host"}
        }
        headers["Host"] = f"127.0.0.1:{port}"
        upstream = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        try:
            upstream.request(self.command, self.path, body=body, headers=headers)
            response = upstream.getresponse()
        except OSError:
            upstream.close()
            self.send_error(502)
            return True
        self.forwarded = True
        self.close_connection = True
        try:
            self.send_response(response.status, response.reason)
            for name, value in response.getheaders():
                if name.lower() not in HOP_BY_HOP | {"server", "date"}:
                    self.send_header(name, value)
            self.send_header("Connection", "close")
            self.end_headers()
            while chunk := response.read(65536):
                self.wfile.write(chunk)
        except OSError:
            pass
        finally:
            upstream.close()
        return True

    def select_site(self) -> bool:
        server = cast(PreviewServer, self.server)
        alias = self.alias()
        if alias not in server.aliases:
            self.send_error(404)
            return False
        site = server.root / alias
        if not site.is_symlink() or not site.resolve().is_dir():
            self.send_error(404)
            return False
        self.directory = str(site.resolve())
        return True

    def list_directory(self, path: str | os.PathLike[str]) -> None:
        self.send_error(404)

    def end_headers(self) -> None:
        # A forwarded application sets its own response headers.
        if not self.forwarded:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Robots-Tag", "noindex, nofollow")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
        super().end_headers()


def main() -> None:
    server = PreviewServer(("127.0.0.1", int(sys.argv[1])), Handler)
    server.root = Path(sys.argv[2])
    # Arguments are site aliases, or alias=port for a forwarded application preview.
    server.aliases = {name for name in sys.argv[3:] if "=" not in name}
    server.apps = {
        name.split("=")[0]: int(name.split("=")[1])
        for name in sys.argv[3:]
        if "=" in name
    }
    server.serve_forever()


if __name__ == "__main__":
    main()
