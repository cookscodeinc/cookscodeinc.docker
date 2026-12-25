# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the programs share that fetch a built site (the artifact of a pages.yml run) from Forgejo.

Loaded by each of them from its own folder: pages_publish.py of this role, and extra_artifact.py of the role
live_site.

newest_pages_run finds the run without reading a repository's whole list of runs. Forgejo answers /actions/runs
without "page" with every run a repository ever had, each with its whole event payload (up to 128 KiB): that answer
grows with every check run, and "limit" alone does not change it. So runs are only ever asked for page by page, and
only the ones that can be the answer.

LocalCookies keeps the web sign-in, which the artifact's address needs, when Forgejo's own address is https.
"""

import http.cookiejar
import json
import urllib.parse
import urllib.request
from typing import Any

RUNS_PER_PAGE = 8
MAX_RUN_PAGES = 100
MAX_RUN_PAGE_SIZE = 4 * 1024 * 1024


class TooLargeError(ValueError):
    """A page of runs is larger than the programs accept."""


class LocalCookies(http.cookiejar.DefaultCookiePolicy):
    """Send Forgejo's cookies back to the one server they came from; a Secure one also over the loopback address.

    With an https ROOT_URL Forgejo marks its session cookie Secure. These programs talk to the same Forgejo
    inside the machine, at http://127.0.0.1:PORT. Python's cookie jar does not send a Secure cookie over http, so
    the sign-in was lost without a word and an artifact answered as if it did not exist. What goes to the
    loopback address never leaves the machine; at any other http address a Secure cookie still stays here.
    """

    def __init__(self, base: str) -> None:
        server = urllib.parse.urlsplit(base)
        local = server.hostname in ("127.0.0.1", "::1", "localhost")
        super().__init__(
            secure_protocols=("https", "wss", "http") if local else ("https", "wss")
        )
        self.server = server.netloc

    def return_ok(
        self, cookie: http.cookiejar.Cookie, request: urllib.request.Request
    ) -> bool:
        # A cookie knows its host but not its port: another service on this machine is not this Forgejo.
        return request.host == self.server and super().return_ok(cookie, request)


def newest_pages_run(
    opener: urllib.request.OpenerDirector,
    api: str,
    authorization: str,
    branch: str,
    revision: str | None = None,
) -> dict[str, Any] | None:
    """The newest successful push run of pages.yml on a branch (at that revision), or None.

    `api` is the repository's address in Forgejo's API, .../api/v1/repos/OWNER/REPO.
    """

    def list_runs(query: dict[str, Any]) -> list[dict[str, Any]]:
        request = urllib.request.Request(
            f"{api}/actions/runs?{urllib.parse.urlencode(query)}",
            headers={"Authorization": authorization},
        )
        with opener.open(request, timeout=60) as response:
            data = response.read(MAX_RUN_PAGE_SIZE + 1)
        if len(data) > MAX_RUN_PAGE_SIZE:
            raise TooLargeError(
                "Forgejo's list of runs is too large, even for a single run"
            )
        return json.loads(data).get("workflow_runs") or []

    limit = RUNS_PER_PAGE
    while True:
        try:
            return search(list_runs, branch, revision, limit)
        except TooLargeError:
            if limit == 1:
                raise
            limit //= 2


def search(
    list_runs: Any, branch: str, revision: str | None, limit: int
) -> dict[str, Any] | None:
    """Ask for exactly those runs, `limit` at a time, until the newest one is certain.

    Every run that arrives is checked all the same: a version of Forgejo that does not know one of the
    filters ignores it without a word. Forgejo lists the newest run first, so the first match ends the
    search; when the list does not show that order, it is read to its end (an empty page).
    """
    wanted = {"workflow_id": "pages.yml", "event": "push", "status": "success"}
    # The filter takes the full name of the branch; a run names it in short ("prettyref").
    narrowed = (
        {"ref": "refs/heads/" + branch} if revision is None else {"head_sha": revision}
    )
    numbers: list[int] = []
    candidates: list[dict[str, Any]] = []
    for page in range(1, MAX_RUN_PAGES + 1):
        runs = list_runs({**wanted, **narrowed, "page": page, "limit": limit})
        new = [run for run in runs if int(run["index_in_repo"]) not in numbers]
        numbers += [int(run["index_in_repo"]) for run in new]
        candidates += [
            run
            for run in new
            if all(run.get(key) == value for key, value in wanted.items())
            and run.get("prettyref") == branch
            and (revision is None or run.get("commit_sha") == revision)
        ]
        newest_first = len(numbers) > 1 and numbers == sorted(numbers, reverse=True)
        if candidates and (newest_first or not runs):
            return max(candidates, key=lambda run: int(run["index_in_repo"]))
        if not runs:
            return None
        if not new:
            break
    raise ValueError(
        f"cannot tell the newest successful push run of pages.yml on {branch}: Forgejo's list "
        f"of runs is too long or repeats itself ({len(numbers)} runs read)"
    )
