# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The boards keep everybody's account when Forgejo's address changes.

The made-up database has the three tables in which Vikunja 2.8.0 keeps that address, with their unique indexes, and is
asked the way Vikunja asks: by issuer and subject, first in users and then in user_identities.
"""

import json
import os
import runpy
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar

import pytest
import yaml

from address_helper import ROOT, Answer, Machine, Run, Scenario, together

ROLE = ROOT / "roles/vikunja"
PROGRAM = runpy.run_path(str(ROLE / "files/forgejo_accounts.py"))
OLD, NEW, OTHER = (
    "http://127.0.0.1:3300",
    "https://forgejo.example.com",
    "https://sign-in.example.net",
)
SCHEMA = """
CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT UNIQUE, issuer TEXT NULL, subject TEXT NULL);
CREATE TABLE user_identities (id INTEGER PRIMARY KEY, user_id INTEGER, issuer TEXT, subject TEXT);
CREATE UNIQUE INDEX UQE_user_identities_user_issuer ON user_identities (user_id, issuer);
CREATE UNIQUE INDEX UQE_user_identities_issuer_subject ON user_identities (issuer, subject);
CREATE TABLE teams (id INTEGER PRIMARY KEY, name TEXT, external_id TEXT NULL, issuer TEXT NULL);
"""


def rows(path: Path, question: str) -> list[tuple[Any, ...]]:
    connection = sqlite3.connect(path)
    try:
        return connection.execute(question).fetchall()
    finally:
        connection.close()


def make(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.executescript(SCHEMA)
    connection.executemany(
        "INSERT INTO users VALUES (?, ?, ?, ?)",
        [
            (1, "person", OLD, "1"),
            (2, "helper", "local", ""),
            (3, "linked", "local", None),
            (4, "guest", OTHER, "1"),
        ],
    )
    connection.execute("INSERT INTO user_identities VALUES (1, 3, ?, '9')", (OLD,))
    connection.execute(
        "INSERT INTO teams VALUES (1, 'from Forgejo', 'team', ?), (2, 'own', NULL, NULL)",
        (OLD,),
    )
    connection.commit()
    connection.close()
    return path


def account(path: Path, issuer: str, subject: str) -> int | None:
    """The account Vikunja opens for a person who comes from Forgejo; None: it would make a new one."""
    connection = sqlite3.connect(path)
    try:
        for question in (
            "SELECT id FROM users WHERE issuer = ? AND subject = ?",
            "SELECT user_id FROM user_identities WHERE issuer = ? AND subject = ?",
        ):
            if found := connection.execute(question, (issuer, subject)).fetchone():
                return int(found[0])
        return None
    finally:
        connection.close()


def everything(path: Path) -> dict[str, list[tuple[Any, ...]]]:
    return {table: rows(path, f"SELECT * FROM {table}") for table in PROGRAM["TABLES"]}


# --- The program ---------------------------------------------------------------------------------------------------


def test_the_same_accounts_are_found_after_the_move_and_after_the_way_back(
    tmp_path: Path,
) -> None:
    path, copies = make(tmp_path / "db/vikunja.db"), tmp_path / "copies"
    before = everything(path)
    assert (
        account(path, OLD, "1"),
        account(path, OLD, "9"),
        account(path, NEW, "1"),
    ) == (1, 3, None)
    result = PROGRAM["move"](path, NEW, [OLD], copies)
    assert result["moved"] == 3
    assert (
        account(path, NEW, "1"),
        account(path, NEW, "9"),
        account(path, OLD, "1"),
    ) == (1, 3, None)
    after = everything(path)
    assert (
        after["users"][1:] == before["users"][1:]
    )  # the local accounts and the one from elsewhere
    assert after["teams"] == [(1, "from Forgejo", "team", NEW), (2, "own", None, None)]
    kept = Path(result["copy"])
    assert everything(kept) == before and kept.stat().st_mode & 0o777 == 0o600
    assert copies.stat().st_mode & 0o777 == 0o700 and list(copies.iterdir()) == [kept]
    connection = sqlite3.connect(path)
    assert PROGRAM["look"](connection, NEW, [OLD]) == {"found": 0, "others": [OTHER]}
    connection.close()
    PROGRAM["move"](path, OLD, [NEW], copies)
    assert everything(path) == before


def test_one_account_and_no_linked_one_or_team(tmp_path: Path) -> None:
    path = make(tmp_path / "db/vikunja.db")
    connection = sqlite3.connect(path)
    connection.executescript(
        "DELETE FROM user_identities; DELETE FROM teams; DELETE FROM users WHERE issuer LIKE '%net';"
    )
    connection.close()
    assert PROGRAM["move"](path, NEW, [OLD], tmp_path / "copies")["moved"] == 1
    assert account(path, NEW, "1") == 1 and rows(
        path, "SELECT count(*) FROM users WHERE issuer = 'local'"
    ) == [(2,)]


def test_the_copy_holds_what_vikunja_left_in_its_write_ahead_log(
    tmp_path: Path,
) -> None:
    path = make(tmp_path / "db/vikunja.db")
    writer = sqlite3.connect(path)
    writer.execute("INSERT INTO users VALUES (5, 'late', ?, '5')", (OLD,))
    writer.commit()
    assert path.with_name("vikunja.db-wal").stat().st_size > 0
    copies = tmp_path / "copies"
    copies.mkdir(mode=0o700)
    kept = PROGRAM["copy"](path, copies)
    writer.close()
    assert account(kept, OLD, "5") == 5 and list(copies.iterdir()) == [kept]


@pytest.mark.parametrize("where", ["users", "user_identities"])
def test_a_person_with_two_accounts_stops_it(tmp_path: Path, where: str) -> None:
    path = make(tmp_path / "db/vikunja.db")
    connection = sqlite3.connect(path)
    if where == "users":
        connection.execute("INSERT INTO users VALUES (5, 'second', ?, '1')", (NEW,))
    else:
        connection.execute("INSERT INTO user_identities VALUES (2, 2, ?, '1')", (NEW,))
    connection.commit()
    connection.close()
    before = everything(path)
    with pytest.raises(
        PROGRAM["AccountsError"], match="has two accounts here, person and"
    ):
        PROGRAM["move"](path, NEW, [OLD], tmp_path / "copies")
    assert everything(path) == before


def test_an_older_vikunja_without_the_other_two_places_works_too(
    tmp_path: Path,
) -> None:
    path = make(tmp_path / "db/vikunja.db")
    connection = sqlite3.connect(path)
    connection.executescript(
        "DROP TABLE user_identities; ALTER TABLE teams DROP COLUMN issuer;"
    )
    connection.close()
    assert PROGRAM["move"](path, NEW, [OLD], tmp_path / "copies")["moved"] == 1


@pytest.mark.parametrize(
    "problem", ["another database", "no database", "damaged", "no room"]
)
def test_what_is_not_right_changes_nothing(
    tmp_path: Path, problem: str, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    path = make(tmp_path / "db/vikunja.db")
    if problem == "another database":
        path.unlink()
        sqlite3.connect(path).executescript("CREATE TABLE users (id INTEGER)")
    elif problem == "no database":
        path.unlink()
    elif problem == "damaged":
        path.write_bytes(b"SQLite format 3\0" + b"\xff" * 5000)
    else:
        monkeypatch.setattr(
            PROGRAM["shutil"],
            "disk_usage",
            lambda _path: type("Usage", (), {"free": 10}),
        )
    before = path.read_bytes() if path.exists() else None
    monkeypatch.setenv("COPIES", str(tmp_path / "copies"))
    monkeypatch.setenv("KEEP", "3")
    assert PROGRAM["main"](["move", str(path), NEW, OLD]) == 1
    assert "Nothing was changed" in capsys.readouterr().err
    assert (path.read_bytes() if path.exists() else None) == before
    assert [p for p in (tmp_path / "copies").glob("*") if p.suffix == ".db"] == []


# --- The role ------------------------------------------------------------------------------------------------------


class Boards(Machine):
    """Forgejo and Vikunja behind one port. Vikunja names a provider only when Forgejo has the address it was given."""

    replaced: ClassVar[dict[str, Any]] = {"vikunja_runtime_uid": os.getuid()}

    def __init__(self, top: Path) -> None:
        super().__init__(top)
        self.base = top / "opt/vikunja"
        self.database = make(self.base / "db/vikunja.db")
        self.local = f"http://127.0.0.1:{self.port}/"
        self.forgejo_is = OLD
        self.applications: list[dict[str, Any]] = []

    def answer(self, method: str, path: str, body: bytes) -> Answer:
        if path == "/.well-known/openid-configuration":
            return 200, {}, json.dumps({"issuer": self.forgejo_is})
        if path.startswith("/api/v1/user/applications/oauth2"):
            if method == "POST":
                made = {
                    "id": 7,
                    "client_id": "cid",
                    "client_secret": "word",
                    **json.loads(body),
                }
                self.applications = [made]
                return 201, {}, json.dumps(made)
            return 200, {}, json.dumps(self.applications)
        given = yaml.safe_load((self.base / "config.yml").read_text())["auth"][
            "openid"
        ]["providers"]["forgejo"]
        provider = {
            "key": "forgejo",
            "auth_url": f"{self.forgejo_is}/login/oauth/authorize",
        }
        connect = {
            "enabled": True,
            "providers": [provider] if given["authurl"] == self.forgejo_is else [],
        }
        compose = yaml.safe_load((self.base / "compose.yml").read_text())
        environment = compose["services"]["vikunja"]["environment"]
        return (
            200,
            {},
            json.dumps(
                {
                    "frontend_url": environment["VIKUNJA_SERVICE_PUBLICURL"],
                    "auth": {
                        "local": {"registration_enabled": False},
                        "openid_connect": connect,
                    },
                }
            ),
        )

    def run(self, issuer: str, *words: str, **variables: Any) -> Run:
        given = {
            "vikunja_base_dir": str(self.base),
            "vikunja_external_port": self.port,
            "vikunja_ready_retries": 2,
            "vikunja_ready_delay": 0,
            "vikunja_forgejo_login_enabled": True,
            "vikunja_host_network": True,
            "vikunja_forgejo_url": self.local,
            "vikunja_forgejo_issuer": issuer,
            "vikunja_forgejo_admin_username": "admin",
            "vikunja_forgejo_admin_password": "one-run",
            "vikunja_forgejo_ignored_issuers": [OTHER],
        }
        return Run(self, words, given | variables)


def the_role_moves_the_accounts_once_and_back_again(boards: Boards) -> Scenario:
    code, said = yield boards.run(OLD)
    assert code == 0, said
    assert boards.docker() == ["present"]
    before = everything(boards.database)

    boards.forgejo_is = NEW
    code, said = yield boards.run(NEW)
    assert code == 0 and f"{OLD} -> {NEW} (3 entries)" in said, said
    assert boards.docker() == ["compose stop vikunja", "present"]
    assert (account(boards.database, NEW, "1"), account(boards.database, NEW, "9")) == (
        1,
        3,
    )
    copies = list((boards.base / "database-copies").iterdir())
    assert len(copies) == 1 and everything(copies[0]) == before
    assert f"The database from before is {copies[0]}." in said, said

    after = everything(boards.database)
    code, said = yield boards.run(NEW)
    assert code == 0 and boards.docker() == ["present"], said
    assert (
        everything(boards.database) == after
        and list((boards.base / "database-copies").iterdir()) == copies
    )

    boards.forgejo_is = OLD
    assert (yield boards.run(OLD))[0] == 0
    assert everything(boards.database) == before


def a_run_before_forgejos_own_changes_nothing(boards: Boards) -> Scenario:
    before = everything(boards.database)
    for forgejo, wanted in ((OLD, NEW), (NEW, OLD)):
        boards.forgejo_is = forgejo
        code, said = yield boards.run(wanted)
        assert (
            code != 0
            and f"Forgejo says that its address is {forgejo}" in said
            and "Nothing was changed" in said
        )
        assert (
            everything(boards.database) == before
            and boards.docker() == []
            and boards.applications == []
        )
        assert not (boards.base / "compose.yml").exists()


def two_accounts_of_one_person_leave_vikunja_running_as_it_was(
    boards: Boards,
) -> Scenario:
    assert (yield boards.run(OLD))[0] == 0
    config = (boards.base / "config.yml").read_bytes()
    connection = sqlite3.connect(boards.database)
    connection.execute("INSERT INTO users VALUES (5, 'second', ?, '1')", (NEW,))
    connection.commit()
    connection.close()
    boards.docker()
    boards.forgejo_is = NEW
    code, said = yield boards.run(NEW)
    assert (
        code != 0 and "has two accounts here" in said and "import sqlite3" not in said
    )
    assert boards.docker() == [] and (boards.base / "config.yml").read_bytes() == config


def a_move_that_fails_starts_vikunja_again(boards: Boards) -> Scenario:
    assert (yield boards.run(OLD))[0] == 0
    boards.docker()
    (boards.base / "database-copies").write_text("in the way")
    boards.forgejo_is = NEW
    code, said = yield boards.run(NEW)
    assert (
        code != 0 and "It was started again, and the accounts are as they were" in said
    ), said
    assert boards.docker() == ["compose stop vikunja", "compose start vikunja"]
    assert account(boards.database, OLD, "1") == 1


def accounts_of_an_unknown_address_stop_it_before_any_change(
    boards: Boards,
) -> Scenario:
    """No config file of an earlier run (a restore, or a sign-in that was off): the role cannot know what OLD was."""
    boards.forgejo_is = NEW
    before = everything(boards.database)
    code, said = yield boards.run(NEW)
    assert (
        code != 0
        and f"people who signed in at {OLD}. That is not" in said
        and "Nothing was changed" in said
    ), said
    assert (
        everything(boards.database) == before
        and boards.docker() == []
        and boards.applications == []
    )
    assert (
        not (boards.base / "compose.yml").exists()
        and not (boards.base / "config.yml").exists()
    )
    code, said = yield boards.run(NEW, vikunja_forgejo_ignored_issuers=[OTHER, OLD])
    assert code == 0 and everything(boards.database) == before, said
    code, said = yield boards.run(
        NEW, vikunja_forgejo_former_issuers=[OLD], vikunja_forgejo_ignored_issuers=[]
    )
    assert code != 0 and f"signed in at {OTHER}." in said, said
    code, said = yield boards.run(NEW, vikunja_forgejo_former_issuers=[OLD])
    assert code == 0 and account(boards.database, NEW, "1") == 1, said


def vikunja_is_started_again_when_something_fails_after_the_move(
    boards: Boards,
) -> Scenario:
    assert (yield boards.run(OLD))[0] == 0
    boards.docker()
    (boards.top / "broken").touch()  # the container cannot be made anew
    boards.forgejo_is = NEW
    code, said = yield boards.run(NEW, vikunja_forgejo_former_issuers=[OLD])
    assert code != 0 and "are moved to the new address; run this again" in said, said
    assert boards.docker() == ["compose stop vikunja", "compose start vikunja"]
    (boards.top / "broken").unlink()
    assert (yield boards.run(NEW))[0] == 0 and account(boards.database, NEW, "1") == 1


def a_dry_run_says_what_it_would_move_and_changes_nothing(boards: Boards) -> Scenario:
    assert (yield boards.run(OLD))[0] == 0
    boards.docker()
    before, written = (
        everything(boards.database),
        (boards.base / "config.yml").read_bytes(),
    )
    code, said = yield boards.run(
        NEW, "--check"
    )  # Forgejo has not changed in a dry run either
    assert (
        code == 0
        and "A real run stops here unless the play of Forgejo has changed" in said
    ), said
    assert (
        "move 3 entries" in said
        and everything(boards.database) == before
        and boards.docker() == []
    )
    assert (boards.base / "config.yml").read_bytes() == written


def test_only_the_newest_copies_stay(tmp_path: Path) -> None:
    path, copies = make(tmp_path / "db/vikunja.db"), tmp_path / "copies"
    copies.mkdir(mode=0o700)
    for name in (
        "before-new-address-20260101T000000Z.db",
        "before-new-address-20260102T000000Z.db",
        "own.db",
    ):
        (copies / name).write_text("")
    kept = Path(PROGRAM["move"](path, NEW, [OLD], copies, 2)["copy"])
    assert {p.name for p in copies.iterdir()} == {
        "before-new-address-20260102T000000Z.db",
        "own.db",
        kept.name,
    }


def a_certificate_authority_reaches_the_container_and_goes_again(
    boards: Boards,
) -> Scenario:
    given = boards.top / "ca.pem"
    given.write_text(
        "-----BEGIN CERTIFICATE-----\nexample\n-----END CERTIFICATE-----\n"
    )
    assert (yield boards.run(OLD, vikunja_forgejo_ca_file=str(given)))[0] == 0
    kept = boards.base / "forgejo-ca.pem"
    service = yaml.safe_load((boards.base / "compose.yml").read_text())["services"][
        "vikunja"
    ]
    assert f"{kept}:/etc/vikunja/ca/forgejo-ca.pem:ro" in service["volumes"]
    assert (
        service["environment"]["SSL_CERT_DIR"] == "/etc/vikunja/ca"
        and kept.read_text() == given.read_text()
    )
    assert (yield boards.run(OLD))[0] == 0
    service = yaml.safe_load((boards.base / "compose.yml").read_text())["services"][
        "vikunja"
    ]
    assert "SSL_CERT_DIR" not in service["environment"] and not kept.exists()
    given.write_text(given.read_text() + "-----BEGIN PRIVATE KEY-----\nword\n")
    code, said = yield boards.run(OLD, vikunja_forgejo_ca_file=str(given))
    assert code != 0 and "no private key" in said and "word" not in said


SCENARIOS: list[Callable[[Boards], Scenario]] = [
    the_role_moves_the_accounts_once_and_back_again,
    a_run_before_forgejos_own_changes_nothing,
    two_accounts_of_one_person_leave_vikunja_running_as_it_was,
    a_move_that_fails_starts_vikunja_again,
    accounts_of_an_unknown_address_stop_it_before_any_change,
    vikunja_is_started_again_when_something_fails_after_the_move,
    a_dry_run_says_what_it_would_move_and_changes_nothing,
    a_certificate_authority_reaches_the_container_and_goes_again,
]


@pytest.fixture(scope="module")
def ended(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Exception | None]:
    top = tmp_path_factory.mktemp("machines")
    return together(
        top,
        "vikunja",
        "main",
        [(scenario, Boards(top / scenario.__name__)) for scenario in SCENARIOS],
    )


@pytest.mark.parametrize("scenario", [scenario.__name__ for scenario in SCENARIOS])
def test_the_role(ended: dict[str, Exception | None], scenario: str) -> None:
    if problem := ended[scenario]:
        raise problem
