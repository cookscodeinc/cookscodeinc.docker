# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Made-up check runs for the tests of every program that looks for the newest run of pages.yml.

Those programs once read a repository's whole list of runs and chose from it (chosen_before). They ask narrowly and in
pages now, and must still choose the very same run, on every kind of server in SERVERS.
"""

import random
import runpy
from pathlib import Path
from typing import Any

FAKE = runpy.run_path(str(Path(__file__).with_name("fixtures") / "fake_forgejo.py"))
RUN_FILTERS = FAKE["RUN_FILTERS"]
listed_runs = FAKE["listed_runs"]

MIB = 1024 * 1024
MERGE = "a" * 40
HEAD = "b" * 40


def pages_run(**changes: Any) -> dict[str, Any]:
    value = {
        "id": 1234,
        "index_in_repo": 7,
        "workflow_id": "pages.yml",
        "event": "push",
        "prettyref": "develop",
        "commit_sha": HEAD,
        "status": "success",
    }
    value.update(changes)
    return value


def chosen_before(
    runs: list[dict[str, Any]], branch: str, revision: str | None
) -> int | None:
    """The choice the programs made when they still read every run at once."""
    candidates = [
        run
        for run in runs
        if run.get("workflow_id") == "pages.yml"
        and run.get("event") == "push"
        and run.get("prettyref") == branch
        and (revision is None or run.get("commit_sha") == revision)
        and run.get("status") == "success"
    ]
    if not candidates:
        return None
    return int(max(candidates, key=lambda item: int(item["index_in_repo"]))["id"])


def made_up_repository(seed: int) -> list[dict[str, Any]]:
    """Up to 40 runs of two workflows on three branches and a pull request, in no order."""
    pick = random.Random(seed)
    runs = []
    for number in pick.sample(range(1, 60), pick.randrange(41)):
        ref = pick.choice(["develop", "develop", "main", "release/1", "#3"])
        run = pages_run(
            id=1000 + number,
            index_in_repo=number,
            workflow_id=pick.choice(["pages.yml", "pages.yml", "native-quality.yml"]),
            event="pull_request" if ref == "#3" else "push",
            prettyref=ref,
            commit_sha=pick.choice([HEAD, MERGE]),
            status=pick.choice(["success", "success", "failure", "running"]),
        )
        runs.append(run | ({"ref": "refs/pull/3/head"} if ref == "#3" else {}))
    return runs


# A made-up repository, a branch and a revision (None: any).
QUESTIONS = [
    (seed, branch, revision)
    for seed in range(40)
    for branch in ("develop", "main", "release/1", "absent")
    for revision in (None, HEAD, MERGE, "c" * 40)
]

# Kinds of Forgejo: the real one, one that ignores a filter without a word, one that lists the oldest run first.
SERVERS: list[dict[str, Any]] = [
    {},
    {"ignores": ("workflow_id",)},
    {"ignores": ("event",)},
    {"ignores": ("status",)},
    {"ignores": ("ref",)},
    {"ignores": ("head_sha",)},
    {"ignores": tuple(RUN_FILTERS)},
    {"ignores": ("limit",)},
    {"oldest_first": True},
    {"oldest_first": True, "ignores": tuple(RUN_FILTERS)},
]
SERVERS_WITHOUT_PAGES: list[tuple[str, ...]] = [("page",), ("page", *RUN_FILTERS)]
