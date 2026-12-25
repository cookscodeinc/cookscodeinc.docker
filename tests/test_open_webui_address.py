# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Open WebUI's own address: the setting, and the one in its database that wins over the setting.

The stand-in stores its address at the first start, as Open WebUI does, and answers from its database from then on.
"""

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from address_helper import Answer, Machine, Run, Scenario, together

NAME = "https://ai.example.com"


class OpenWebui(Machine):
    def __init__(self, top: Path) -> None:
        super().__init__(top)
        self.base = top / "opt/open-webui"
        self.database = self.base / "data/webui.db"
        self.address: str | None = (
            None  # an older version: what it read from its database at the start
        )

    def environment(self) -> dict[str, str]:
        return dict(
            yaml.safe_load((self.base / "compose.yml").read_text())["services"][
                "open-webui"
            ]["environment"]
        )

    def sql(self, statement: str, *values: str) -> list[tuple[Any, ...]]:
        connection = sqlite3.connect(self.database)
        try:
            with connection:
                return connection.execute(statement, values).fetchall()
        finally:
            connection.close()

    def answer(self, method: str, path: str, body: bytes) -> Answer:
        if path != "/opensearch.xml":
            return 200, {}, '{"status": true}'
        if self.address is not None:
            return (
                200,
                {},
                f"<Search><moz:SearchForm>{self.address}</moz:SearchForm></Search>",
            )
        if not self.database.exists():
            self.sql(
                "CREATE TABLE config (key TEXT PRIMARY KEY, value JSON NOT NULL, updated_at BIGINT)"
            )
            self.sql(
                "INSERT INTO config VALUES ('webui.url', ?, 1)",
                json.dumps(self.environment()["WEBUI_URL"]),
            )
            self.sql("INSERT INTO config VALUES ('openai.api_keys', '[\"word\"]', 1)")
        ((value,),) = self.sql("SELECT value FROM config WHERE key = 'webui.url'")
        address = json.loads(value)
        page = f'<Search><Url template="{address}/?q={{searchTerms}}"/><moz:SearchForm>{address}</moz:SearchForm></Search>'
        return 200, {"Content-Type": "application/xml"}, page

    def run(self, *words: str, **variables: Any) -> Run:
        given = {
            "open_webui_base_dir": str(self.base),
            "open_webui_external_port": self.port,
            "open_webui_ready_retries": 2,
            "open_webui_ready_delay": 0,
        }
        return Run(self, words, given | variables)


def a_new_one_takes_the_address_and_every_setting(webui: OpenWebui) -> Scenario:
    code, said = yield webui.run(
        open_webui_url=NAME,
        open_webui_allowed_origins=[NAME, "https://192.0.2.10"],
        open_webui_cookie_secure=True,
    )
    assert code == 0 and f"its address is {NAME}" in said, said
    environment = webui.environment()
    assert environment["CORS_ALLOW_ORIGIN"] == f"{NAME};https://192.0.2.10"
    assert (
        environment["WEBUI_SESSION_COOKIE_SECURE"]
        == environment["WEBUI_AUTH_COOKIE_SECURE"]
        == "true"
    )


def the_defaults_ask_nothing_and_leave_the_applications_own(
    webui: OpenWebui,
) -> Scenario:
    assert (yield webui.run())[0] == 0
    environment = webui.environment()
    assert environment["WEBUI_URL"] == "" and not webui.database.exists()
    assert not [name for name in environment if "CORS" in name or "COOKIE" in name]


def a_stored_address_is_found_out_replaced_when_asked_and_put_back(
    webui: OpenWebui,
) -> Scenario:
    assert (yield webui.run())[0] == 0
    webui.answer("GET", "/opensearch.xml", b"")  # it has run before, without an address
    webui.docker()
    code, said = yield webui.run(open_webui_url=NAME)
    assert (
        code != 0 and "wins over open_webui_url" in said and "it uses none" in said
    ), said
    assert webui.sql("SELECT value FROM config WHERE key = 'webui.url'") == [('""',)]

    code, said = yield webui.run(open_webui_url=NAME, open_webui_replace_saved_url=True)
    assert code == 0 and f"its address is {NAME}" in said, said
    assert webui.docker() == [
        "present",
        "present",
        "compose stop open-webui",
        "compose start open-webui",
    ]
    (kept,) = (webui.base / "database-copies").iterdir()
    assert (
        kept.stat().st_mode & 0o777 == 0o600
        and b'""' in kept.read_bytes()
        and NAME.encode() not in kept.read_bytes()
    )
    stored = webui.sql("SELECT key, value FROM config ORDER BY key")
    assert stored == [("openai.api_keys", '["word"]'), ("webui.url", f'"{NAME}"')]
    assert (yield webui.run(open_webui_url=NAME))[
        0
    ] == 0  # and it stays, without the setting

    code, said = yield webui.run(
        open_webui_replace_saved_url=True
    )  # the way back: no address, as before
    assert code == 0 and webui.sql(
        "SELECT value FROM config WHERE key = 'webui.url'"
    ) == [('""',)], said


def an_older_version_is_never_written_to(webui: OpenWebui) -> Scenario:
    assert (yield webui.run())[0] == 0
    webui.answer("GET", "/opensearch.xml", b"")
    webui.sql("ALTER TABLE config RENAME COLUMN value TO data")
    before = webui.database.read_bytes()
    webui.address = "http://localhost:3000"
    code, said = yield webui.run(open_webui_url=NAME, open_webui_replace_saved_url=True)
    assert code != 0 and "set the address in its admin settings" in said, said
    assert (
        webui.database.read_bytes() == before
        and not (webui.base / "database-copies").exists()
    )
    assert webui.docker()[-1] == "compose start open-webui"


def a_dry_run_ends_well(webui: OpenWebui) -> Scenario:
    assert (yield webui.run())[0] == 0
    code, said = yield webui.run("--check", open_webui_url=NAME)
    assert code == 0 and webui.environment()["WEBUI_URL"] == "", said


WRONG: list[dict[str, Any]] = [
    {"open_webui_url": NAME + "/"},
    {"open_webui_url": "ai.example.com"},
    {
        "open_webui_url": NAME,
        "open_webui_allowed_origins": ["https://other.example.com"],
    },
    {"open_webui_allowed_origins": ["*"]},
    {"open_webui_cookie_secure": True},
    {"open_webui_url": "http://ai.example.com", "open_webui_cookie_secure": True},
    {"open_webui_state": "gone"},
]


def what_cannot_be_right_stops_before_anything_is_written(webui: OpenWebui) -> Scenario:
    ends = yield [webui.run(**case) for case in WRONG]
    assert [
        case for case, (code, _) in zip(WRONG, ends, strict=True) if code == 0
    ] == []
    assert webui.docker() == [] and not webui.base.exists()


SCENARIOS: list[Callable[[OpenWebui], Scenario]] = [
    a_new_one_takes_the_address_and_every_setting,
    the_defaults_ask_nothing_and_leave_the_applications_own,
    a_stored_address_is_found_out_replaced_when_asked_and_put_back,
    an_older_version_is_never_written_to,
    a_dry_run_ends_well,
    what_cannot_be_right_stops_before_anything_is_written,
]


@pytest.fixture(scope="module")
def ended(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Exception | None]:
    top = tmp_path_factory.mktemp("machines")
    return together(
        top,
        "open_webui",
        "main",
        [(scenario, OpenWebui(top / scenario.__name__)) for scenario in SCENARIOS],
    )


@pytest.mark.parametrize("scenario", [scenario.__name__ for scenario in SCENARIOS])
def test_the_role(ended: dict[str, Exception | None], scenario: str) -> None:
    if problem := ended[scenario]:
        raise problem
