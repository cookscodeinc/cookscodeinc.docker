# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The search for the newest pages run (roles/forgejo/files/pages_client.py), which two programs load."""

import io
import json
import runpy
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest

from runs_helper import (
    FAKE,
    HEAD,
    MERGE,
    MIB,
    QUESTIONS,
    SERVERS,
    SERVERS_WITHOUT_PAGES,
    chosen_before,
    listed_runs,
    made_up_repository,
    pages_run,
)

ROOT = Path(__file__).resolve().parents[1]
CLIENT = runpy.run_path(str(ROOT / "roles/forgejo/files/pages_client.py"))
API = "http://127.0.0.1:3300/api/v1/repos/example-org/example-site"


class Forgejo:
    """An opener whose Forgejo has these runs."""

    def __init__(self, runs: list[dict[str, Any]], **server: Any) -> None:
        self.runs = runs
        self.server = server
        self.asked: list[dict[str, str]] = []

    def open(self, request: urllib.request.Request, timeout: int) -> io.BytesIO:
        assert request.full_url.split("?")[0] == API + "/actions/runs"
        assert request.get_header("Authorization") == "Basic synthetic"
        assert timeout
        self.asked.append(dict(parse_qsl(urlsplit(request.full_url).query)))
        answer = listed_runs(self.runs, request.full_url, **self.server)
        return io.BytesIO(json.dumps(answer).encode())

    def newest(self, branch: str, revision: str | None = None) -> int | None:
        run = CLIENT["newest_pages_run"](self, API, "Basic synthetic", branch, revision)
        return None if run is None else run["id"]


def test_the_run_comes_back_whole() -> None:
    forgejo = Forgejo([pages_run(), pages_run(id=98, index_in_repo=6)])
    run = CLIENT["newest_pages_run"](forgejo, API, "Basic synthetic", "develop", HEAD)
    assert run == pages_run()
    assert Forgejo([]).newest("develop") is None


def test_a_busy_repository_is_asked_one_small_question() -> None:
    checks = FAKE["runs_of"]({"run_id": 1234, "checks": 500}, HEAD)
    forgejo = Forgejo([pages_run(id=77), *checks])
    common = {"workflow_id": "pages.yml", "event": "push", "status": "success"}
    page = {"page": "1", "limit": "8"}
    assert forgejo.newest("develop") == 1234
    assert forgejo.asked == [common | {"ref": "refs/heads/develop"} | page]
    forgejo.asked.clear()
    assert forgejo.newest("develop", HEAD) == 1234
    assert forgejo.asked == [common | {"head_sha": HEAD} | page]


@pytest.mark.parametrize("server", SERVERS)
def test_the_same_run_is_chosen_as_from_the_whole_list(server: dict[str, Any]) -> None:
    for seed, branch, revision in QUESTIONS:
        runs = made_up_repository(seed)
        chosen = Forgejo(runs, **server).newest(branch, revision)
        assert chosen == chosen_before(runs, branch, revision)


@pytest.mark.parametrize("ignored", SERVERS_WITHOUT_PAGES)
def test_without_pages_the_same_run_or_a_plain_refusal(
    ignored: tuple[str, ...],
) -> None:
    refused = 0
    for seed, branch, revision in QUESTIONS:
        runs = made_up_repository(seed)
        forgejo = Forgejo(runs, ignores=ignored)
        try:
            chosen = forgejo.newest(branch, revision)
        except ValueError as error:
            assert "cannot tell the newest successful push run" in str(error)
            assert len(forgejo.asked) == 2
            refused += 1
        else:
            assert chosen == chosen_before(runs, branch, revision)
    assert 0 < refused < len(QUESTIONS)


def test_a_list_without_an_end_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(CLIENT["search"].__globals__, "MAX_RUN_PAGES", 3)
    runs = [
        pages_run(id=100 + number, index_in_repo=number, status="failure")
        for number in range(2, 40)
    ]
    forgejo = Forgejo([*runs, pages_run(index_in_repo=1)], ignores=("status",))
    with pytest.raises(ValueError, match=r"on develop: .* \(24 runs read\)"):
        forgejo.newest("develop")


def test_a_page_that_is_too_large_is_asked_again_smaller() -> None:
    runs = [
        pages_run(id=100 + number, index_in_repo=number, event_payload="x" * MIB)
        for number in range(1, 13)
    ]
    forgejo = Forgejo(runs)
    assert forgejo.newest("develop") == 112
    assert [asked["limit"] for asked in forgejo.asked] == ["8", "4", "2"]
    # One run at a time shows no order yet: the second page does.
    forgejo = Forgejo([dict(run, event_payload="x" * 3 * MIB) for run in runs])
    assert forgejo.newest("develop") == 112
    assert [(asked["limit"], asked["page"]) for asked in forgejo.asked][-2:] == [
        ("1", "1"),
        ("1", "2"),
    ]
    forgejo = Forgejo([pages_run(event_payload="x" * 5 * MIB)])
    with pytest.raises(ValueError, match="too large, even for a single run"):
        forgejo.newest("develop")


def test_another_revision_is_no_answer() -> None:
    assert Forgejo([pages_run()]).newest("develop", MERGE) is None
