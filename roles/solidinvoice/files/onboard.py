# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pinned SolidInvoice onboarding form contract; no live invocation by default.

Submit only the reviewed native company-only form flow. Constrain authenticated
requests to the verified loopback ingress and confirm persistent business state.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import re
import runpy
import secrets
import sqlite3
import stat
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from html.parser import HTMLParser
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urljoin, urlsplit

ORIGIN = "http://localhost:8765"
ROUTE = "/onboarding"


@dataclass
class Form:
    action: str
    method: str
    hidden: dict[str, str] = field(default_factory=dict)
    fields: set[str] = field(default_factory=set)
    buttons: dict[str, str] = field(default_factory=dict)
    choices: dict[str, set[str]] = field(default_factory=dict)


class Forms(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.forms: list[Form] = []
        self.current: Form | None = None
        self.select: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # HTML ignores duplicate attributes after the first occurrence.
        # The pinned skip button's theme may emit a second name attribute.
        a = dict(reversed(attrs))
        name = a.get("name") or ""
        value = a.get("value") or ""
        if tag == "form":
            if self.current is not None:
                raise ValueError("Nested form")
            self.current = Form(
                a.get("action") or "", (a.get("method") or "get").lower()
            )
            self.forms.append(self.current)
            return
        f = self.current
        if f is None or "disabled" in a:
            return
        if tag == "select" and name:
            self.select = name
            f.choices[name] = set()
            f.fields.add(name)
        elif tag == "option" and self.select:
            f.choices[self.select].add(value)
        elif tag == "input" and name:
            kind = (a.get("type") or "text").lower()
            if kind == "hidden":
                if name in f.hidden:
                    raise ValueError("Duplicate hidden field")
                f.hidden[name] = value
            elif kind == "submit":
                f.buttons[name] = value
            else:
                f.fields.add(name)
        elif tag == "button" and name and (a.get("type") or "submit") == "submit":
            f.buttons[name] = value
        elif tag == "textarea" and name:
            f.fields.add(name)

    def handle_endtag(self, tag: str) -> None:
        if tag == "select":
            self.select = None
        if tag == "form":
            self.current = None
            self.select = None


def one(names: set[str], suffix: str) -> str:
    found = [name for name in names if name.endswith(suffix)]
    if len(found) != 1:
        raise ValueError("Expected one pinned form field: " + suffix)
    return found[0]


def select_form(html: str, step: str, origin: str = ORIGIN) -> Form:
    parser = Forms()
    parser.feed(html)
    suffix = {
        "company": "[navigator][next]",
        "client": "[navigator][skip]",
        "complete": "[navigator][finish]",
    }[step]
    found = [f for f in parser.forms if any(n.endswith(suffix) for n in f.buttons)]
    if len(found) != 1:
        raise ValueError("Expected exactly one onboarding step form")
    f = found[0]
    target = urlsplit(urljoin(origin + ROUTE, f.action))
    if (target.scheme, target.netloc, target.path, target.query, target.fragment) != (
        "http",
        urlsplit(origin).netloc,
        ROUTE,
        "",
        "",
    ) or f.method != "post":
        raise ValueError("Unexpected onboarding form destination")
    token = one(set(f.hidden), "[_token]")
    if not f.hidden[token]:
        raise ValueError("Missing server-rendered CSRF token")
    if any(
        not re.fullmatch(r"[A-Za-z0-9_]+(?:\[[A-Za-z0-9_]+\])*", key)
        for key in f.hidden
    ):
        raise ValueError("Unexpected hidden field syntax")
    # Only the CSRF token and Symfony form-flow cursor are expected hidden
    # controls. Reject unexpected fields rather than send them blindly.
    if any(key != token and not key.endswith("[currentStep]") for key in f.hidden):
        raise ValueError("Unexpected hidden form control")
    return f


def submission(
    html: str, step: str, company: str, currency: str, origin: str = ORIGIN
) -> dict[str, str]:
    if not company.strip() or company != company.strip() or len(company) > 45:
        raise ValueError("Invalid company name")
    if not re.fullmatch("[A-Z]{3}", currency):
        raise ValueError("Invalid currency")
    f = select_form(html, step, origin)
    payload = dict(f.hidden)
    if step == "company":
        name = one(f.fields, "[companyName]")
        cur = one(f.fields, "[companyCurrency]")
        if f.fields != {name, cur} or currency not in f.choices.get(cur, set()):
            raise ValueError("Unexpected company form or unavailable currency")
        payload.update({name: company, cur: currency})
        button = one(set(f.buttons), "[navigator][next]")
    elif step == "client":
        name = one(f.fields, "[clientName]")
        email = one(f.fields, "[clientEmail]")
        if f.fields != {name, email}:
            raise ValueError("Unexpected client form")
        # Empty fields plus the native skip handler; never invent a customer.
        payload.update({name: "", email: ""})
        button = one(set(f.buttons), "[navigator][skip]")
    else:
        if f.fields:
            raise ValueError("Unexpected completion form fields")
        button = one(set(f.buttons), "[navigator][finish]")
    payload[button] = f.buttons[button]
    return payload


# Pinned platform's normal form_login endpoint (not the token API).
LOGIN = "/login"
LOGIN_CHECK = "/_login_check"
ALLOWED_GET = frozenset({LOGIN, ROUTE, "/select-company", "/dashboard"})
MAX_PAGE = 2 * 1024**2


def local_path(
    origin: str, current: str, target: str, allowed: set[str] | frozenset[str]
) -> str:
    parsed = urlsplit(urljoin(origin + current, target))
    if (
        parsed.scheme != "http"
        or parsed.netloc != urlsplit(origin).netloc
        or parsed.path not in allowed
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("Unexpected local navigation")
    return parsed.path


def login_submission(
    html: str, email: str, password: str, origin: str
) -> dict[str, str]:
    parser = Forms()
    parser.feed(html)
    candidates = [f for f in parser.forms if "_password" in f.fields]
    if len(candidates) != 1:
        raise ValueError("Expected one native login form")
    f = candidates[0]
    local_path(origin, LOGIN, f.action, {LOGIN_CHECK})
    if (
        f.method != "post"
        or not {"_username", "_password"} <= f.fields
        or not f.fields <= {"_username", "_password", "_remember_me"}
        or set(f.hidden) != {"_csrf_token"}
        or not f.hidden["_csrf_token"]
    ):
        raise ValueError("Unexpected native login fields")
    return {"_username": email, "_password": password, **f.hidden}


def csrf_submission(payload: dict[str, str]) -> tuple[dict[str, str], str]:
    """Replicate the pinned platform's normal double-submit CSRF behavior."""
    keys = [k for k in payload if k == "_csrf_token" or k.endswith("[_token]")]
    if len(keys) != 1 or not payload[keys[0]]:
        raise ValueError("Expected one nonempty CSRF field")
    values = dict(payload)
    key = keys[0]
    token_id = values[key]
    # Session tokens are sent unchanged. Only generate a double-submit cookie
    # for a short, server-rendered token ID, as the upstream JS does.
    if re.fullmatch(r"[-_a-zA-Z0-9]{4,22}", token_id):
        token = base64.b64encode(secrets.token_bytes(18)).decode("ascii")
        values[key] = token
        return values, f"{token_id}_{token}={token_id}"
    return values, ""


@dataclass(frozen=True)
class Page:
    path: str
    html: str


class LocalSession:
    """Bounded HTTP client, literal loopback connection, no proxies or external redirects."""

    def __init__(self, port: int):
        if not 1024 <= port <= 65535:
            raise ValueError("Invalid loopback port")
        self.port = port
        self.origin = f"http://localhost:{port}"
        self.cookies: dict[str, str] = {}
        self.requests = 0

    def receive_cookies(self, response: http.client.HTTPResponse) -> None:
        for raw in response.headers.get_all("Set-Cookie", []):
            jar = SimpleCookie()
            jar.load(raw)
            for name, morsel in jar.items():
                if (
                    morsel["domain"] not in ("", "localhost")
                    or morsel["path"] not in ("", "/")
                    or morsel["secure"]
                ):
                    raise ValueError("Unexpected session cookie scope")
                if morsel["max-age"] == "0" or not morsel.value:
                    self.cookies.pop(name, None)
                else:
                    self.cookies[name] = morsel.coded_value

    def request(
        self, path: str, payload: dict[str, str] | None = None, *, referer: str = LOGIN
    ) -> Page:
        method = "POST" if payload is not None else "GET"
        allowed = {LOGIN_CHECK, ROUTE} if payload is not None else ALLOWED_GET
        path = local_path(self.origin, "/", path, allowed)
        headers = {
            "Host": f"localhost:{self.port}",
            "Accept": "text/html",
            "Accept-Encoding": "identity",
            "Connection": "close",
        }
        body = None
        csrf_cookie = ""
        if payload is not None:
            values, csrf_cookie = csrf_submission(payload)
            body = urlencode(values).encode("utf-8")
            headers.update(
                {
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Origin": self.origin,
                    "Referer": self.origin + referer,
                }
            )
        cookies = [f"{k}={v}" for k, v in self.cookies.items()]
        if csrf_cookie:
            cookies.append(csrf_cookie)
        if cookies:
            headers["Cookie"] = "; ".join(cookies)
        self.requests += 1
        if self.requests > 16:
            raise ValueError("Navigation request limit exceeded")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            self.receive_cookies(response)
            status = response.status
            target = response.getheader("Location")
            if status in (302, 303):
                if not target:
                    raise ValueError("Missing redirect destination")
                next_path = local_path(self.origin, path, target, ALLOWED_GET)
                # A POST body is never forwarded. Every allowed redirect is GET.
                return self.request(next_path)
            if status != 200:
                raise ValueError("Unexpected HTTP status")
            content_type = response.getheader("Content-Type", "").split(";")[0]
            if content_type != "text/html":
                raise ValueError("Unexpected HTML response type")
            data = response.read(MAX_PAGE + 1)
            if len(data) > MAX_PAGE:
                raise ValueError("Page limit exceeded")
            return Page(path, data.decode("utf-8"))
        finally:
            conn.close()


class StageError(ValueError):
    """A fixed, non-sensitive stage identifier for operator diagnostics."""


@contextmanager
def stage(name: str) -> Iterator[None]:
    try:
        yield
    except StageError:
        raise
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        IndexError,
        sqlite3.Error,
        http.client.HTTPException,
        subprocess.SubprocessError,
    ) as exc:
        raise StageError(name) from exc


def complete_wizard(
    session: LocalSession,
    credentials: tuple[str, str],
    business: tuple[str, str],
    before_submit: Callable[[], None],
) -> None:
    email, password = credentials
    company, currency = business
    with stage("login"):
        login = session.request(LOGIN)
        if login.path != LOGIN:
            raise ValueError("Expected fresh login page")
        page = session.request(
            LOGIN_CHECK,
            login_submission(login.html, email, password, session.origin),
            referer=LOGIN,
        )
        if page.path != ROUTE:
            raise ValueError("Login did not reach first-run onboarding")
    # Do not accept a partially progressed session or attempt to create another
    # company. The controller verifies persistent fresh state independently.
    with stage("company"):
        payload = submission(page.html, "company", company, currency, session.origin)
        before_submit()
        page = session.request(ROUTE, payload, referer=ROUTE)
        if page.path != ROUTE:
            raise ValueError("Company step did not reach optional client step")
    with stage("skip"):
        payload = submission(page.html, "client", company, currency, session.origin)
        page = session.request(ROUTE, payload, referer=ROUTE)
        if page.path != ROUTE:
            raise ValueError("Native skip did not reach completion")
    with stage("finish"):
        payload = submission(page.html, "complete", company, currency, session.origin)
        page = session.request(ROUTE, payload, referer=ROUTE)
        if page.path != "/dashboard":
            raise ValueError("Completion did not reach authenticated dashboard")
        # A fresh GET to the native route must now redirect to the dashboard.
        if session.request(ROUTE).path != "/dashboard":
            raise ValueError("Onboarding still incomplete")


INGRESS_IMAGE = (
    "docker.io/library/nginx@sha256:"
    "caf4e1e032a20f9c3c5e28fc7f25ffd768ad8677b4975c54193075997b3a97e3"
)
PROJECT = "cookscodeinc-solidinvoice"
ATTEMPT = ".cookscodeinc-solidinvoice-onboarding"
ATTEMPT_CONTENT = b"cookscodeinc.docker.solidinvoice:onboarding:v1\n"


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def check_ingress(
    command: Callable[..., str],
    base: Path,
    port: int,
    app: str,
    extra_networks: frozenset[str] = frozenset(),
) -> str:
    refs = {
        INGRESS_IMAGE,
        INGRESS_IMAGE.removeprefix("docker.io/"),
        INGRESS_IMAGE.removeprefix("docker.io/library/"),
        INGRESS_IMAGE.replace("docker.io/library/", "docker.io/", 1),
    }
    ids = command(
        [
            "ps",
            "--all",
            "--no-trunc",
            "--filter",
            f"label=com.docker.compose.project={PROJECT}",
            "--filter",
            "label=com.docker.compose.service=ingress",
            "--format",
            "{{.ID}}",
        ]
    ).splitlines()
    require(
        len(ids) == 1 and bool(re.fullmatch(r"[a-f0-9]{64}", ids[0])),
        "Expected exactly one ingress",
    )
    identity = ids[0]
    item = json.loads(command(["inspect", identity]))[0]
    image = json.loads(command(["image", "inspect", INGRESS_IMAGE]))[0]
    cfg, host = item["Config"], item["HostConfig"]
    labels = cfg["Labels"]
    require(
        item["Id"] == identity
        and identity != app
        and item["Image"] == image["Id"]
        and bool(refs.intersection(image["RepoDigests"]))
        and cfg["Image"] in refs
        and cfg["User"] == "101:101"
        and item["State"]["Running"] is True
        and labels.get("com.docker.compose.project") == PROJECT
        and labels.get("com.docker.compose.service") == "ingress"
        and labels.get("com.docker.compose.project.working_dir") == str(base)
        and labels.get("com.docker.compose.oneoff", "").lower() == "false"
        and host["ReadonlyRootfs"] is True
        and host["Privileged"] is False
        and set(host["CapDrop"] or []) == {"ALL"}
        and not host["CapAdd"]
        and host["SecurityOpt"] in [["no-new-privileges:true"], ["no-new-privileges"]]
        and host["PortBindings"]
        == {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(port)}]}
        and {PROJECT + "_invoice", PROJECT + "_ingress"}
        <= set(item["NetworkSettings"]["Networks"])
        <= {PROJECT + "_invoice", PROJECT + "_ingress"} | extra_networks,
        "Ingress identity mismatch",
    )
    mounts = [
        m
        for m in item["Mounts"]
        if not (m["Type"] == "tmpfs" and m["Destination"] == "/tmp")
    ]
    require(
        len(mounts) == 1
        and mounts[0]["Type"] == "bind"
        and mounts[0]["Source"] == str(base / "nginx.conf")
        and mounts[0]["Destination"] == "/etc/nginx/nginx.conf"
        and mounts[0]["RW"] is False,
        "Ingress mount mismatch",
    )
    for suffix, internal, members in (
        ("_invoice", True, {app, identity}),
        ("_ingress", False, {identity}),
    ):
        network = json.loads(command(["network", "inspect", PROJECT + suffix]))[0]
        require(
            network["Driver"] == "bridge"
            and network["Internal"] is internal
            and network["Labels"].get("com.docker.compose.project") == PROJECT
            and set(network["Containers"] or {}) == members,
            "Unexpected project network membership",
        )
    return identity


def valid_identifier(identifier: tuple[str, str]) -> bool:
    return (
        identifier[1] in ("text", "blob")
        and re.fullmatch(r"[0-9A-F]{32}", identifier[0]) is not None
    )


def state(
    db: Path,
    email: str,
    business: tuple[str, str],
    *,
    owner: int = 1000,
    company_only: bool = False,
) -> str:
    """Read only the pinned application's persistent acceptance evidence.

    No direct database writes. Refuse WAL-mode databases to avoid creating
    shared-memory sidecars or changing database permissions from the host.
    """
    company, currency = business
    info = db.lstat()
    require(
        stat.S_ISREG(info.st_mode)
        and info.st_uid == owner
        and info.st_nlink == 1
        and not info.st_mode & 0o022,
        "Unexpected SQLite file identity",
    )
    with db.open("rb") as stream:
        header = stream.read(20)
    require(
        header[:16] == b"SQLite format 3\x00" and header[18:20] == b"\x01\x01",
        "Unsupported SQLite journal mode",
    )
    require(
        not any(
            Path(str(db) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")
        ),
        "Unexpected SQLite sidecars",
    )
    with closing(
        sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=3)
    ) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("BEGIN")
        expected_tables = {
            "users",
            "companies",
            "user_company",
            "user_settings",
            "app_config",
            "clients",
            "invoices",
        }
        require(
            expected_tables
            <= {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_schema WHERE type = 'table'"
                )
            },
            "Unexpected pinned SQLite schema",
        )
        require(
            conn.execute("PRAGMA journal_mode").fetchone()[0]
            in ("delete", "truncate", "persist"),
            "Unsupported SQLite journal mode",
        )
        users = conn.execute(
            "SELECT hex(id), typeof(id) FROM users WHERE email = ? AND enabled = 1",
            (email,),
        ).fetchall()
        require(len(users) == 1, "Expected exact enabled administrator account")
        # Doctrine may store the 16 raw ULID bytes as SQLite TEXT. Python
        # cannot decode arbitrary binary TEXT as UTF-8. Keep both the exact
        # bytes (hexadecimal) and storage class; never coerce unrelated IDs.
        user = users[0]
        require(valid_identifier(user), "Unexpected administrator identifier")
        companies = conn.execute(
            "SELECT hex(id), typeof(id), name FROM companies LIMIT 2"
        ).fetchall()
        memberships = conn.execute(
            "SELECT hex(company_id), typeof(company_id) FROM user_company "
            "WHERE hex(user_id) = ? AND typeof(user_id) = ?",
            user,
        ).fetchall()
        flags = conn.execute(
            "SELECT setting_value FROM user_settings WHERE hex(user_id) = ? "
            "AND typeof(user_id) = ? AND setting_key = 'onboard_complete'",
            user,
        ).fetchall()
        if not companies:
            require(
                not memberships
                and not flags
                and conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
                and conn.execute("SELECT COUNT(*) FROM user_company").fetchone()[0] == 0
                and conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0] == 0
                and conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] == 0,
                "Existing or partially initialized business state",
            )
            return "fresh"
        require(
            len(companies) == 1
            and valid_identifier(companies[0][:2])
            and companies[0][2] == company
            and memberships == [companies[0][:2]]
            and flags == [("true",)],
            "Existing company or onboarding state differs",
        )
        settings = conn.execute(
            "SELECT setting_key, setting_value FROM app_config "
            "WHERE hex(company_id) = ? AND typeof(company_id) = ? "
            "AND setting_key IN ('system/company/company_name','system/company/currency')",
            companies[0][:2],
        ).fetchall()
        require(
            sorted(settings)
            == [
                ("system/company/company_name", company),
                ("system/company/currency", currency),
            ],
            "Existing company settings differ",
        )
        if company_only:
            require(
                conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0] == 0
                and conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] == 0,
                "Unexpected customer or invoice creation",
            )
        return "complete"


def attempt_marker(base: Path) -> None:
    fd = os.open(
        base / ATTEMPT, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600
    )
    with os.fdopen(fd, "wb") as stream:
        stream.write(ATTEMPT_CONTENT)
        stream.flush()
        os.fsync(stream.fileno())


def onboard(
    base: Path,
    port: int,
    data: dict[str, Any],
    guard: dict[str, Any],
    extra_networks: frozenset[str] = frozenset(),
) -> str:
    with stage("preflight"):
        require(
            os.geteuid() == 0 and 1024 <= port <= 65535, "Expected root and local port"
        )
        require(
            set(data) == {"email", "password", "company", "currency"},
            "Unexpected onboarding inputs",
        )
        email, password, company, currency = (
            data[k] for k in ("email", "password", "company", "currency")
        )
        require(
            all(isinstance(x, str) for x in (email, password, company, currency)),
            "Invalid onboarding inputs",
        )
        require(
            bool(
                re.fullmatch(
                    r"[A-Za-z0-9_.+-]{1,64}@[A-Za-z0-9.-]{1,189}\.[A-Za-z]{2,24}", email
                )
            )
            and company.strip() == company
            and 1 <= len(company) <= 45
            and not any(ord(c) < 32 or ord(c) == 127 for c in company)
            and bool(re.fullmatch("[A-Z]{3}", currency)),
            "Invalid company inputs",
        )
        require(
            guard["installation_state"](base) == "installed",
            "Native initialization required",
        )
        app = guard["runtime_id"](base)
        ingress = check_ingress(guard["command"], base, port, app, extra_networks)
        db = base / "data/db/solidinvoice.db"
        before = state(db, email, (company, currency))
        if before == "complete":
            return "already-onboarded"
        require(
            not (base / ATTEMPT).exists() and not (base / ATTEMPT).is_symlink(),
            "Prior onboarding attempt requires review",
        )
        require(
            24 <= len(password) <= 128 and all(33 <= ord(c) <= 126 for c in password),
            "Vault-managed administrator credential required",
        )

    def before_submit() -> None:
        require(
            guard["runtime_id"](base) == app
            and check_ingress(guard["command"], base, port, app, extra_networks)
            == ingress,
            "Application identity changed",
        )
        require(
            state(db, email, (company, currency)) == "fresh", "Business state changed"
        )
        attempt_marker(base)

    complete_wizard(
        LocalSession(port), (email, password), (company, currency), before_submit
    )
    with stage("persistent"):
        require(
            guard["runtime_id"](base) == app
            and check_ingress(guard["command"], base, port, app, extra_networks)
            == ingress,
            "Application identity changed",
        )
        require(
            state(db, email, (company, currency), company_only=True) == "complete",
            "Persistent company evidence missing",
        )
    return "onboarded"


if __name__ == "__main__":
    try:
        # Both role-owned scripts are staged into the same private directory.
        namespace = runpy.run_path(
            str(Path(__file__).resolve().parent / "initialize.py")
        )
        print(
            onboard(
                Path(sys.argv[1]),
                int(sys.argv[2]),
                json.load(sys.stdin),
                namespace,
                frozenset(filter(None, sys.argv[3].split(","))),
            )
        )
    except StageError as exc:
        # StageError is produced only with fixed names in this module.
        print("onboarding-stopped-" + str(exc))
        sys.exit(1)
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        IndexError,
        sqlite3.Error,
        http.client.HTTPException,
        subprocess.SubprocessError,
    ):
        print("onboarding-stopped-preflight")
        sys.exit(1)
