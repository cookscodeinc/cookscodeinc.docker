# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The boards opened by a name behind a proxy: a socket for it, and every address in Forgejo's list."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from address_helper import ROOT, Scenario, together
from test_forgejo_transport import render as render_forgejo
from vikunja_helper import Boards

ROLE = ROOT / "roles/vikunja"
NAME = "https://boards.example.com/"
RETURN = "auth/openid/forgejo"


def load(name: str) -> Any:
    return yaml.safe_load((ROLE / name).read_text("utf-8"))


# --- The addresses -------------------------------------------------------------------------------------------------


def forgejo_knows_every_address(boards: Boards) -> Scenario:
    code, said = yield boards.run()
    assert (
        code == 0 and boards.environment()["VIKUNJA_SERVICE_PUBLICURL"] == boards.local
    ), said
    assert [a["redirect_uris"] for a in boards.applications] == [
        [boards.local + RETURN]
    ]
    assert "VIKUNJA_CORS_ORIGINS" not in boards.environment()

    both = {"vikunja_public_url": NAME, "vikunja_other_urls": [boards.local]}
    code, said = yield boards.run(**both)
    assert code == 0 and boards.environment()["VIKUNJA_SERVICE_PUBLICURL"] == NAME, said
    assert [a["redirect_uris"] for a in boards.applications] == [
        [NAME + RETURN, boards.local + RETURN]
    ]
    assert boards.made == 2 and "VIKUNJA_CORS_ORIGINS" not in boards.environment()

    boards.applications[0]["redirect_uris"].reverse()  # the order says nothing
    written = {p.name: p.read_bytes() for p in boards.base.iterdir() if p.is_file()}
    code, said = yield boards.run(**both)
    assert code == 0 and boards.made == 2, said
    assert {
        p.name: p.read_bytes() for p in boards.base.iterdir() if p.is_file()
    } == written

    code, said = yield boards.run()  # the way back
    assert (
        code == 0 and boards.environment()["VIKUNJA_SERVICE_PUBLICURL"] == boards.local
    ), said
    assert [a["redirect_uris"] for a in boards.applications] == [
        [boards.local + RETURN]
    ]


def an_address_that_does_not_reach_vikunja_is_found_out(boards: Boards) -> Scenario:
    assert (yield boards.run())[0] == 0
    override = {
        "services": {
            "vikunja": {"environment": {"VIKUNJA_SERVICE_PUBLICURL": boards.local}}
        }
    }
    (boards.base / "compose.override.yml").write_text(json.dumps(override))
    code, said = yield boards.run(vikunja_public_url=NAME)
    assert (
        code != 0
        and f"it says that its address is {boards.local} and not {NAME}" in said
    ), said


def another_name_may_call_the_public_address(boards: Boards) -> Scenario:
    others = [
        "https://tasks.example.com/",
        "http://127.0.0.1:3456/",
        "http://localhost:3456/",
    ]
    code, said = yield boards.run(vikunja_public_url=NAME, vikunja_other_urls=others)
    allowed = "http://127.0.0.1:* http://localhost:* https://tasks.example.com"
    assert code == 0 and boards.environment()["VIKUNJA_CORS_ORIGINS"] == allowed, said


WRONG: list[list[str]] = [
    ["https://tasks.example.com"],
    ["tasks.example.com/"],
    ["https://tasks.example.com/boards/"],
    ["https://user:word@tasks.example.com/"],
    ["https://tasks.example.com/", "https://tasks.example.com/"],
]


def an_address_that_cannot_be_right_stops_before_anything_is_written(
    boards: Boards,
) -> Scenario:
    ends = yield [boards.run(vikunja_other_urls=urls) for urls in WRONG]
    assert [
        urls for urls, (code, _) in zip(WRONG, ends, strict=True) if code == 0
    ] == []
    assert (
        boards.docker() == [] and boards.applications == [] and not boards.base.exists()
    )


SCENARIOS: list[Callable[[Boards], Scenario]] = [
    forgejo_knows_every_address,
    an_address_that_does_not_reach_vikunja_is_found_out,
    another_name_may_call_the_public_address,
    an_address_that_cannot_be_right_stops_before_anything_is_written,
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


# --- The socket ----------------------------------------------------------------------------------------------------


def units(tmp_path: Path, **settings: Any) -> dict[str, list[str]]:
    names = {
        name: str(ROLE / f"templates/transport/{name}.j2")
        for name in ("socket", "service", "directory.tmpfiles.conf")
    }
    return {
        name: text.splitlines()
        for name, text in render_forgejo(
            tmp_path, names, load("defaults/main.yml") | settings
        ).items()
    }


def test_only_root_and_the_group_may_open_the_socket(tmp_path: Path) -> None:
    out = units(tmp_path)
    assert out["directory.tmpfiles.conf"] == [
        "d /run/cookscodeinc-vikunja 0750 root cookscodeinc-vikunja-proxy - -"
    ]
    for line in ("ListenStream=/run/cookscodeinc-vikunja/http.sock", "SocketUser=root",
                 "SocketGroup=cookscodeinc-vikunja-proxy", "SocketMode=0660"):  # fmt: skip
        assert line in out["socket"]


@pytest.mark.parametrize(
    ("bind_ip", "target", "allowed"),
    [
        ("127.0.0.1", "127.0.0.1:3456", "localhost"),
        ("::1", "[::1]:3456", "localhost"),
        ("0.0.0.0", "127.0.0.1:3456", "localhost"),
        ("::", "[::1]:3456", "localhost"),
        ("192.0.2.7", "192.0.2.7:3456", "localhost 192.0.2.7"),
    ],
)
def test_the_proxy_reaches_only_vikunjas_own_port(
    tmp_path: Path, bind_ip: str, target: str, allowed: str
) -> None:
    service = units(tmp_path, vikunja_bind_ip=bind_ip)["service"]
    assert f"ExecStart=/lib/systemd/systemd-socket-proxyd {target}" in service
    assert "IPAddressDeny=any" in service and f"IPAddressAllow={allowed}" in service
    for line in (
        "DynamicUser=yes",
        "NoNewPrivileges=yes",
        "CapabilityBoundingSet=",
        "ProtectSystem=strict",
    ):
        assert line in service


def test_the_socket_is_off_and_goes_with_vikunja() -> None:
    assert load("defaults/main.yml")["vikunja_transport_state"] == "absent"
    last = load("tasks/main.yml")[-1]
    assert (
        last["ansible.builtin.include_tasks"] == "transport.yml" and "when" not in last
    )
    assert (
        last["vars"]["__vikunja_transport_state"]
        == "{{ vikunja_transport_state if vikunja_state == 'present' else 'absent' }}"
    )
    keep, remove = (task for task in load("tasks/transport.yml") if "block" in task)
    assert (keep["when"], remove["when"]) == (
        '__vikunja_transport_wanted == "present"',
        '__vikunja_transport_wanted == "absent"',
    )
    written = {
        task["ansible.builtin.template"]["dest"].replace("{{ item }}", unit)
        for task in keep["block"]
        if "ansible.builtin.template" in task
        for unit in task.get("loop", [""])
    }
    gone = next(
        set(task["loop"]) for task in remove["block"] if "ansible.builtin.file" in task
    )
    # Not the directory: a proxy's container has it mounted and would not see one that is made anew.
    assert written == gone


def test_the_entry_point_has_the_settings_of_main() -> None:
    specs = load("meta/argument_specs.yml")["argument_specs"]
    options = specs["transport"]["options"]
    assert {name: specs["main"]["options"][name]["default"] for name in options} == {
        name: option["default"] for name, option in options.items()
    }
    assert {
        name
        for name in load("defaults/main.yml")
        if name.startswith("vikunja_transport_")
    } < set(options)
