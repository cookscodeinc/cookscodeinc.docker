# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline company onboarding contract; synthetic HTTP and SQLite only."""

import ast
import http.server
import json
import os
import runpy
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import cast
from urllib.parse import parse_qs

import pytest
import yaml

ROLE = Path(__file__).resolve().parents[1] / "roles/solidinvoice"
MODULE = runpy.run_path(str(ROLE / "files/onboard.py"))
submission = MODULE["submission"]
LocalSession = MODULE["LocalSession"]
complete_wizard = MODULE["complete_wizard"]
csrf_submission = MODULE["csrf_submission"]
login_submission = MODULE["login_submission"]
local_path = MODULE["local_path"]
state = MODULE["state"]
ATTEMPT = MODULE["ATTEMPT"]
attempt_marker = MODULE["attempt_marker"]


COMPANY = "Synthetic Company"
PREFIX = "onboarding"


def form(inner: str, action: str = "/onboarding", token: str = "server-token") -> str:
    return f'<form method="post" action="{action}"><input type="hidden" name="{PREFIX}[_token]" value="{token}">{inner}</form>'


def button(name: str) -> str:
    return f'<button name="{PREFIX}[navigator][{name}]" type="submit"></button>'


def company_form() -> str:
    return form(
        '<input name="onboarding[company][companyName]"><select name="onboarding[company][companyCurrency]"><option value="USD">Dollar</option></select>'
        + button("next")
    )


def client_form() -> str:
    return form(
        '<input name="onboarding[client][clientName]"><input name="onboarding[client][clientEmail]">'
        + button("skip")
        + button("next")
    )


def test_company() -> None:
    p = submission(company_form(), "company", COMPANY, "USD")
    assert p == {
        "onboarding[_token]": "server-token",
        "onboarding[company][companyName]": COMPANY,
        "onboarding[company][companyCurrency]": "USD",
        "onboarding[navigator][next]": "",
    }


def test_skip_customer_and_invoice() -> None:
    p = submission(client_form(), "client", COMPANY, "USD")
    assert p["onboarding[client][clientName]"] == ""
    assert p["onboarding[client][clientEmail]"] == ""
    assert "onboarding[navigator][skip]" in p
    assert "onboarding[navigator][next]" not in p
    assert not any("invoice" in k for k in p)


def test_finish() -> None:
    assert submission(form(button("finish")), "complete", COMPANY, "USD") == {
        "onboarding[_token]": "server-token",
        "onboarding[navigator][finish]": "",
    }


@pytest.mark.parametrize(
    "html",
    [
        form(button("finish"), action="https://example.invalid/onboarding"),
        form(button("finish"), action="/create-company"),
        form(button("finish"), token=""),
        form('<input type="hidden" name="unexpected" value="x">' + button("finish")),
        form('<input name="invoiceAmount" value="1">' + button("finish")),
        form(button("finish")) * 2,
    ],
)
def test_unexpected_form_rejected(html: str) -> None:
    with pytest.raises(ValueError):
        submission(html, "complete", COMPANY, "USD")


def test_wrong_step() -> None:
    with pytest.raises(ValueError):
        submission(client_form(), "company", COMPANY, "USD")


def test_currency_not_available() -> None:
    with pytest.raises(ValueError):
        submission(company_form(), "company", COMPANY, "EUR")


LOGIN = '<form action="/_login_check" method="post"><input type="email" name="_username"><input type="password" name="_password"><input type="checkbox" name="_remember_me"><input type="hidden" name="_csrf_token" value="csrf-token"><button type="submit">Sign in</button></form>'


def test_login_payload() -> None:
    assert login_submission(
        LOGIN, "user@example.invalid", "dummy", "http://localhost:8765"
    ) == {
        "_username": "user@example.invalid",
        "_password": "dummy",
        "_csrf_token": "csrf-token",
    }


def test_csrf_double_submit_and_session_token() -> None:
    original = {"_csrf_token": "csrf-token", "_password": "dummy"}
    payload, cookie = csrf_submission(original)
    assert len(payload["_csrf_token"]) == 24
    assert cookie == f"csrf-token_{payload['_csrf_token']}=csrf-token"
    assert original["_csrf_token"] == "csrf-token"
    session = {"onboarding[_token]": "a" * 40}
    assert csrf_submission(session) == (session, "")


@pytest.mark.parametrize(
    "target",
    [
        "https://localhost:8765/onboarding",
        "//example.invalid/onboarding",
        "http://127.0.0.1:8765/onboarding",
        "/onboarding?redirect=x",
        "/create-company",
        "http://user@localhost:8765/onboarding",
        "/onboarding#x",
    ],
)
def test_navigation_rejects_other_origin_and_route(target: str) -> None:
    with pytest.raises(ValueError):
        local_path("http://localhost:8765", "/login", target, {"/onboarding"})


class FixtureServer(http.server.ThreadingHTTPServer):
    step: int = 0
    bad_redirect: bool = False
    posts: list[tuple[str, dict[str, list[str]]]]


class Handler(http.server.BaseHTTPRequestHandler):
    @property
    def fixture(self) -> FixtureServer:
        return cast(FixtureServer, self.server)

    def log_message(self, message: str, *args: object) -> None:
        pass

    def page(self, html: str) -> None:
        body = html.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=UTF-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def redirect(
        self, target: str, cookie: str | None = None, status: int = 302
    ) -> None:
        self.send_response(status)
        self.send_header("Location", target)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()

    def do_GET(self) -> None:
        if self.path == "/login":
            self.page(LOGIN)
        elif self.path == "/onboarding":
            assert "session=mock" in self.headers["Cookie"]
            if self.fixture.step == 3:
                self.redirect("/dashboard")
            else:
                self.page(company_form())
        elif self.path == "/dashboard":
            self.page("<h1>Dashboard</h1>")
        else:
            self.send_error(404)

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        data = parse_qs(raw.decode(), keep_blank_values=True)
        self.fixture.posts.append((self.path, data))
        assert self.headers["Origin"] == f"http://localhost:{self.fixture.server_port}"
        key = "_csrf_token" if self.path == "/_login_check" else "onboarding[_token]"
        assert f"_{data[key][0]}=" in self.headers["Cookie"]
        if self.path == "/_login_check":
            if self.fixture.bad_redirect:
                self.redirect("https://example.invalid/onboarding", status=307)
            else:
                assert data["_password"] == ["dummy"]
                self.redirect("/onboarding", "session=mock; path=/; HttpOnly")
        elif self.fixture.step == 0:
            assert data["onboarding[company][companyName]"] == ["Synthetic Company"]
            assert data["onboarding[company][companyCurrency]"] == ["USD"]
            self.fixture.step = 1
            self.page(client_form())
        elif self.fixture.step == 1:
            assert data["onboarding[client][clientName]"] == [""]
            assert data["onboarding[client][clientEmail]"] == [""]
            assert "onboarding[navigator][skip]" in data
            self.fixture.step = 2
            self.page(form(button("finish")))
        else:
            assert "onboarding[navigator][finish]" in data
            self.fixture.step = 3
            self.redirect("/dashboard")


@pytest.fixture
def server() -> Iterator[FixtureServer]:
    with FixtureServer(("127.0.0.1", 0), Handler) as instance:
        instance.step = 0
        instance.posts = []
        instance.bad_redirect = False
        thread = threading.Thread(target=instance.serve_forever, daemon=True)
        thread.start()
        try:
            yield instance
        finally:
            instance.shutdown()
            thread.join()


def test_full_native_flow(server: FixtureServer) -> None:
    marker: list[bool] = []
    complete_wizard(
        LocalSession(server.server_port),
        ("user@example.invalid", "dummy"),
        ("Synthetic Company", "USD"),
        lambda: marker.append(True),
    )
    assert marker == [True]
    assert server.step == 3
    assert len(server.posts) == 4
    assert all(not any("invoice" in k for k in p) for _, p in server.posts)


def test_redirect_never_forwards_password(server: FixtureServer) -> None:
    server.bad_redirect = True
    with pytest.raises(ValueError, match="login"):
        complete_wizard(
            LocalSession(server.server_port),
            ("user@example.invalid", "dummy"),
            ("Synthetic Company", "USD"),
            lambda: pytest.fail("unexpected write"),
        )
    assert len(server.posts) == 1


EMAIL = "test@example.invalid"
STATE_COMPANY = "Synthetic Company"


@pytest.fixture
def db(tmp_path: Path) -> Path:
    p = tmp_path / "solidinvoice.db"
    with closing(sqlite3.connect(p)) as conn:
        conn.executescript("""
            CREATE TABLE users(id BLOB PRIMARY KEY, email TEXT, enabled INTEGER);
            CREATE TABLE companies(id BLOB PRIMARY KEY, name TEXT);
            CREATE TABLE user_company(user_id BLOB, company_id BLOB);
            CREATE TABLE user_settings(user_id BLOB, setting_key TEXT, setting_value TEXT);
            CREATE TABLE app_config(company_id BLOB, setting_key TEXT, setting_value TEXT);
            CREATE TABLE clients(id BLOB PRIMARY KEY);
            CREATE TABLE invoices(id BLOB PRIMARY KEY);
            INSERT INTO users VALUES(X'019B80FF0102030405060708090A0B0C', 'test@example.invalid', 1);
        """)
        conn.commit()
    p.chmod(0o600)
    return p


def check(
    db: Path,
    *,
    company: str = STATE_COMPANY,
    currency: str = "USD",
    company_only: bool = False,
) -> str:
    return cast(
        str,
        state(
            db, EMAIL, (company, currency), owner=os.getuid(), company_only=company_only
        ),
    )


def completed(db: Path) -> None:
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript("""
            INSERT INTO companies VALUES(X'019B80FF1112131415161718191A1B1C', 'Synthetic Company');
            INSERT INTO user_company VALUES(X'019B80FF0102030405060708090A0B0C', X'019B80FF1112131415161718191A1B1C');
            INSERT INTO user_settings VALUES(X'019B80FF0102030405060708090A0B0C', 'onboard_complete', 'true');
            INSERT INTO app_config VALUES(X'019B80FF1112131415161718191A1B1C', 'system/company/company_name', 'Synthetic Company');
            INSERT INTO app_config VALUES(X'019B80FF1112131415161718191A1B1C', 'system/company/currency', 'USD');
        """)
        conn.commit()


def test_fresh_read_only(db: Path) -> None:
    before = db.read_bytes()
    assert check(db) == "fresh"
    assert db.read_bytes() == before


def test_completed_idempotent_read_only(db: Path) -> None:
    completed(db)
    before = db.read_bytes()
    assert check(db, company_only=True) == "complete"
    assert db.read_bytes() == before


def test_no_overwrite_company_or_currency(db: Path) -> None:
    completed(db)
    with pytest.raises(ValueError, match="company or onboarding"):
        check(db, company="Different")
    with pytest.raises(ValueError, match="company settings"):
        check(db, currency="EUR")


def test_no_duplicate_or_partial_company(db: Path) -> None:
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(
            "INSERT INTO companies VALUES(X'019B80FF2122232425262728292A2B2C', 'Synthetic Company')"
        )
        conn.commit()
    with pytest.raises(ValueError, match="company or onboarding"):
        check(db)


def test_no_customer_invoice_side_effects(db: Path) -> None:
    completed(db)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("INSERT INTO invoices VALUES(X'019B80FF2122232425262728292A2B2C')")
        conn.commit()
    assert check(db) == "complete"
    with pytest.raises(ValueError, match="Unexpected customer"):
        check(db, company_only=True)


def test_exclusive_marker(tmp_path: Path) -> None:
    attempt_marker(tmp_path)
    assert (tmp_path / ATTEMPT).stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        attempt_marker(tmp_path)


def bytes_of(folder: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in folder.iterdir()}


@pytest.mark.parametrize("journal_mode", ["DELETE", "WAL"])
def test_leftovers_of_a_hard_stop_are_read_from_a_copy(
    db: Path, journal_mode: str
) -> None:
    # A writer that dies inside a transaction leaves -journal (or -wal) beside the database.
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import os, sqlite3, sys\n"
            "c = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
            "c.execute('PRAGMA journal_mode=' + sys.argv[2])\n"
            "c.execute('PRAGMA cache_size=1')\n"
            "c.execute('BEGIN')\n"
            "c.executemany('INSERT INTO clients VALUES(?)', [(os.urandom(900),) for _ in range(200)])\n"
            "os._exit(0)\n",
            str(db),
            journal_mode,
        ],
        check=True,
    )
    before = bytes_of(db.parent)
    assert len(before) > 1
    assert check(db, company_only=False) == "fresh"
    assert bytes_of(db.parent) == before


def test_a_leftover_that_is_a_link_is_refused(db: Path, tmp_path: Path) -> None:
    Path(str(db) + "-journal").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(OSError):
        check(db)


def used(db: Path) -> None:
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript(
            "INSERT INTO clients VALUES(X'01'); INSERT INTO invoices VALUES(X'02');"
        )
        conn.commit()


def second_account(db: Path) -> None:
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("INSERT INTO users VALUES(X'03', 'other@example.invalid', 1)")
        conn.commit()


def survey(db: Path, email: str, company: str = STATE_COMPANY) -> tuple[str, str]:
    return cast(
        tuple[str, str], MODULE["survey"](db, email, company, owner=os.getuid())
    )


NEW = "new@example.invalid"


@pytest.mark.parametrize(
    ("changes", "email", "company", "expected"),
    [
        ((), NEW, STATE_COMPANY, ("replace", EMAIL)),
        ((completed,), NEW, STATE_COMPANY, ("replace", EMAIL)),
        ((), EMAIL, STATE_COMPANY, ("configured", EMAIL)),
        ((completed, used), EMAIL, STATE_COMPANY, ("kept", EMAIL)),
        ((completed, used), NEW, STATE_COMPANY, ("kept", EMAIL)),
        ((second_account,), NEW, STATE_COMPANY, ("kept", EMAIL)),
        ((completed,), NEW, "Another Company", ("kept", EMAIL)),
        ((completed,), EMAIL, "Another Company", ("kept", EMAIL)),
    ],
)
def test_whose_installation(
    db: Path,
    changes: tuple[Callable[[Path], None], ...],
    email: str,
    company: str,
    expected: tuple[str, str],
) -> None:
    for change in changes:
        change(db)
    assert survey(db, email, company) == expected


def installation(tmp_path: Path, db: Path) -> Path:
    base = tmp_path / "solidinvoice"
    (base / "data/db").mkdir(parents=True)
    db.rename(base / "data/db/solidinvoice.db")
    (base / MODULE["INITIALIZATION"]).write_text("done")
    return base


def guard(running: str = "") -> dict[str, object]:
    return {
        "verify_base": lambda base, owner: None,
        "installation_state": lambda base: "installed",
        "command": lambda args: running,
    }


def test_an_unused_installation_is_moved_aside_whole(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = installation(tmp_path, db)
    database = (base / "data/db/solidinvoice.db").read_bytes()
    namespace = MODULE["set_aside"].__globals__
    real = namespace["survey"]
    monkeypatch.setitem(
        namespace, "survey", lambda p, e, c: real(p, e, c, owner=os.getuid())
    )
    data = {"email": NEW, "company": STATE_COMPANY}
    with pytest.raises(ValueError, match="still running"):
        MODULE["set_aside"](base, data, guard("abc"))
    with pytest.raises(ValueError, match="Nothing to replace"):
        MODULE["set_aside"](base, data | {"email": EMAIL}, guard())
    aside = MODULE["set_aside"](base, data, guard())
    assert aside.parent == base and aside.name.startswith("replaced-")
    assert (aside / "data/db/solidinvoice.db").read_bytes() == database
    assert (aside / MODULE["INITIALIZATION"]).read_text() == "done"
    assert [path.name for path in base.iterdir()] == [aside.name]
    assert MODULE["judge_existing"](base, data, guard()) == ("kept", "")


def test_a_preflight_stop_names_the_failed_check(tmp_path: Path) -> None:
    networks = {MODULE["PROJECT"] + "_invoice", "other"}
    with pytest.raises(
        ValueError, match=r"Ingress identity mismatch: networks$"
    ) as stop:
        MODULE["check_ingress"](
            ingress_command(tmp_path, networks), tmp_path, 8765, "a" * 64
        )
    assert MODULE["reason"](stop.value) == "Ingress identity mismatch: networks"
    # Text that is not this role's own is never repeated.
    assert MODULE["reason"](ValueError("secret")) == "an unexpected ValueError"


def test_role_configuration_contract() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
    spec = yaml.safe_load((ROLE / "meta/argument_specs.yml").read_text())[
        "argument_specs"
    ]["main"]["options"]
    assert defaults["solidinvoice_onboarding_enabled"] is False
    assert defaults["solidinvoice_company_name"] == ""
    assert defaults["solidinvoice_company_currency"] == "USD"
    for name in (
        "solidinvoice_onboarding_enabled",
        "solidinvoice_company_name",
        "solidinvoice_company_currency",
    ):
        assert defaults[name] == spec[name]["default"]
    install = yaml.safe_load((ROLE / "tasks/state/install.yml").read_text())
    tasks = [
        x
        for x in install
        if x.get("ansible.builtin.include_tasks") == "configure/03_onboard.yml"
    ]
    assert (
        len(tasks) == 1 and tasks[0]["when"] == "solidinvoice_onboarding_enabled | bool"
    )
    block = yaml.safe_load((ROLE / "tasks/configure/03_onboard.yml").read_text())[1]
    commands = [x for x in block["block"] if "ansible.builtin.command" in x]
    assert len(commands) == 1 and commands[0]["no_log"] is True
    assert (
        "solidinvoice_admin_password" in commands[0]["ansible.builtin.command"]["stdin"]
    )
    assert not any(
        "solidinvoice_admin_password" in x
        for x in commands[0]["ansible.builtin.command"]["argv"]
    )


@pytest.mark.parametrize("complete", [False, True])
def test_binary_text_ulids(db: Path, complete: bool) -> None:
    if complete:
        completed(db)
    with closing(sqlite3.connect(db)) as conn:
        for table, column in (
            ("users", "id"),
            ("companies", "id"),
            ("user_company", "user_id"),
            ("user_company", "company_id"),
            ("user_settings", "user_id"),
            ("app_config", "company_id"),
        ):
            conn.execute(f"UPDATE {table} SET {column} = CAST({column} AS TEXT)")
        conn.commit()
        with pytest.raises(sqlite3.OperationalError, match="Could not decode"):
            conn.execute("SELECT id FROM users").fetchall()
    before = db.read_bytes()
    assert check(db, company_only=True) == ("complete" if complete else "fresh")
    assert db.read_bytes() == before


def test_reject_mixed_storage_class_membership(db: Path) -> None:
    completed(db)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE user_company SET company_id=CAST(company_id AS TEXT)")
        conn.commit()
    with pytest.raises(ValueError, match="company or onboarding"):
        check(db)


def test_reject_invalid_identifier(db: Path) -> None:
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE users SET id=X'01'")
        conn.commit()
    with pytest.raises(ValueError, match="administrator identifier"):
        check(db)


def ingress_command(base: Path, networks: set[str]) -> Callable[..., str]:
    """Docker's answers for one reviewed ingress container attached to the given networks."""
    app, identity = "a" * 64, "b" * 64
    project, image = MODULE["PROJECT"], MODULE["INGRESS_IMAGE"]
    item = {
        "Id": identity,
        "Image": "sha256:image",
        "Config": {
            "Image": image,
            "User": "101:101",
            "Labels": {
                "com.docker.compose.project": project,
                "com.docker.compose.service": "ingress",
                "com.docker.compose.oneoff": "False",
                "com.docker.compose.project.working_dir": str(base),
            },
        },
        "State": {"Running": True},
        "HostConfig": {
            "ReadonlyRootfs": True,
            "Privileged": False,
            "CapDrop": ["ALL"],
            "CapAdd": None,
            "SecurityOpt": ["no-new-privileges:true"],
            "PortBindings": {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8765"}]},
        },
        "NetworkSettings": {"Networks": {name: {} for name in networks}},
        "Mounts": [
            {
                "Type": "bind",
                "Source": str(base / "nginx.conf"),
                "Destination": "/etc/nginx/nginx.conf",
                "RW": False,
            }
        ],
    }

    def command(argv: list[str]) -> str:
        if argv[0] == "ps":
            return identity + "\n"
        if argv[0] == "inspect":
            return json.dumps([item])
        if argv[0] == "image":
            return json.dumps([{"Id": "sha256:image", "RepoDigests": [image]}])
        internal = argv[2].endswith("_invoice")
        return json.dumps(
            [
                {
                    "Driver": "bridge",
                    "Internal": internal,
                    "Labels": {"com.docker.compose.project": project},
                    "Containers": (
                        {app: {}, identity: {}} if internal else {identity: {}}
                    ),
                }
            ]
        )

    return command


def test_ingress_on_a_front_proxy_network_only_when_named(tmp_path: Path) -> None:
    check = MODULE["check_ingress"]
    own = {MODULE["PROJECT"] + "_invoice", MODULE["PROJECT"] + "_ingress"}
    named = frozenset({"front_proxy"})

    def run(networks: set[str], extra: frozenset[str]) -> str:
        return check(
            ingress_command(tmp_path, networks), tmp_path, 8765, "a" * 64, extra
        )

    # First run, then the proxy attaches the ingress, then the second run.
    assert run(own, named) == "b" * 64
    assert run(own | named, named) == "b" * 64
    for networks, extra in (
        (own | named, frozenset()),
        (own | named | {"other"}, named),
        (named | {MODULE["PROJECT"] + "_ingress"}, named),
        (named | {MODULE["PROJECT"] + "_invoice"}, named),
    ):
        with pytest.raises(ValueError, match="Ingress identity mismatch"):
            run(networks, extra)


def test_role_passes_the_extra_ingress_networks_to_onboarding() -> None:
    tasks = yaml.safe_load((ROLE / "tasks/configure/03_onboard.yml").read_text())
    argv = [
        task["ansible.builtin.command"]["argv"]
        for block in tasks
        for task in block.get("block", [])
        if "ansible.builtin.command" in task
    ]
    assert argv[0][-1] == "{{ solidinvoice_ingress_extra_networks | join(',') }}"
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
    assert defaults["solidinvoice_ingress_extra_networks"] == []


def test_an_installation_with_data_is_left_and_its_account_named(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    completed(db)
    used(db)
    base = installation(tmp_path, db)
    database = base / "data/db/solidinvoice.db"
    before = database.read_bytes()
    namespace = MODULE["onboard"].__globals__
    for name in ("state", "survey"):
        real = namespace[name]
        monkeypatch.setitem(
            namespace,
            name,
            lambda *args, real=real, **kwargs: real(*args, **kwargs, owner=os.getuid()),
        )
    monkeypatch.setitem(namespace, "check_ingress", lambda *args: "ingress")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    data = {
        "email": NEW,
        "password": "",
        "company": STATE_COMPANY,
        "currency": "USD",
    }
    answers = guard() | {"runtime_id": lambda base: "app"}
    assert MODULE["onboard"](base, 8765, data, answers) == f"kept-existing {EMAIL}"
    assert database.read_bytes() == before
    assert not (base / ATTEMPT).exists()


@pytest.mark.parametrize("helper", ["onboard.py", "initialize.py"])
def test_the_helpers_run_on_python_3_10(helper: str) -> None:
    """They run on the managed host, whose Python can be older than the one testing here."""
    source = (ROLE / "files" / helper).read_text()
    ast.parse(source, feature_version=(3, 10))
    newer = {"datetime": {"UTC"}, "enum": {"StrEnum"}, "typing": {"Self"}}
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module in newer:
            assert not newer[node.module] & {alias.name for alias in node.names}
