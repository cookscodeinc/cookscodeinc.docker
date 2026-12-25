# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where the programs that sign in to Forgejo's web pages send its cookies back to (LocalCookies)."""

import ast
import email.message
import http.cookiejar
import runpy
import urllib.request
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROGRAMS = {
    name: runpy.run_path(str(ROOT / "roles" / name))
    for name in (
        "forgejo/files/pages_client.py",
        "application_preview/files/app_preview/stage_host.py",
    )
}
FORGEJO = "http://127.0.0.1:3300"


class Answer:
    """The answer of a server that sets one cookie."""

    def __init__(self, cookie: str) -> None:
        self.headers = email.message.Message()
        self.headers["Set-Cookie"] = cookie

    def info(self) -> email.message.Message:
        return self.headers


def sent(program: dict[str, Any], base: str, url: str, cookie: str) -> str | None:
    """The cookies in a request to `url`, after a program that is configured for `base` signed in there."""
    jar = http.cookiejar.CookieJar(program["LocalCookies"](base))
    jar.extract_cookies(Answer(cookie), urllib.request.Request(base + "/user/login"))  # type: ignore[arg-type]
    assert [kept.name for kept in jar] == ["session"]
    request = urllib.request.Request(url)
    jar.add_cookie_header(request)
    return request.get_header("Cookie")


@pytest.mark.parametrize("name", PROGRAMS)
@pytest.mark.parametrize("mark", ["", "; Secure"])
@pytest.mark.parametrize(
    "base", [FORGEJO, "http://localhost:3300", "http://[::1]:3300"]
)
def test_the_server_on_the_loopback_address_gets_its_cookie(
    name: str, mark: str, base: str
) -> None:
    cookie = "session=reader; Path=/; HttpOnly" + mark
    assert sent(PROGRAMS[name], base, base + "/a", cookie) == "session=reader"


@pytest.mark.parametrize("name", PROGRAMS)
@pytest.mark.parametrize("mark", ["", "; Secure"])
@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:3000/a",  # another service of this machine
        "http://127.0.0.1/a",
        "http://localhost:3300/a",
        "http://192.0.2.7:3300/a",
        "https://forgejo.example.com/a",
    ],
)
def test_nobody_else_gets_it(name: str, mark: str, url: str) -> None:
    cookie = "session=reader; Path=/; HttpOnly" + mark
    assert sent(PROGRAMS[name], FORGEJO, url, cookie) is None


@pytest.mark.parametrize("name", PROGRAMS)
def test_elsewhere_a_secure_cookie_needs_an_encrypted_connection(name: str) -> None:
    program = PROGRAMS[name]
    plain, secure = "session=reader; Path=/", "session=reader; Path=/; Secure"
    for base in ("http://192.0.2.7:3300", "http://forgejo.example.com"):
        assert sent(program, base, base + "/a", secure) is None
        assert sent(program, base, base + "/a", plain) == "session=reader"
    base = "https://forgejo.example.com"
    assert sent(program, base, base + "/a", secure) == "session=reader"


def test_both_places_hold_the_same_rule() -> None:
    """The staging program is one file on its own; the class it carries stays the shared one."""
    classes = {
        ast.unparse(node)
        for name in PROGRAMS
        for node in ast.parse((ROOT / "roles" / name).read_text()).body
        if isinstance(node, ast.ClassDef) and node.name == "LocalCookies"
    }
    assert len(classes) == 1
