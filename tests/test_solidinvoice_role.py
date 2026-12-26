# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Validate the private invoicing candidate without launching a service."""

import json
import runpy
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
import yaml
from jinja2 import Environment, StrictUndefined

ROLE = Path(__file__).resolve().parents[1] / "roles/solidinvoice"
BASE = Path("/opt/solidinvoice")
MARKER = b"cookscodeinc.docker.solidinvoice:v1\n"
GUARD = runpy.run_path(str(ROLE / "files/check_deployment.py"))["check"]


def render(name: str, **overrides: Any) -> str:
    variables = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
    variables.update(overrides)
    base = variables["solidinvoice_base_dir"]
    variables["solidinvoice_directory"] = {"base": base, "data": f"{base}/data"}
    variables["solidinvoice_file"] = {
        "compose": f"{base}/compose.yml",
        "ingress": f"{base}/nginx.conf",
    }
    env = Environment(undefined=StrictUndefined, autoescape=False, trim_blocks=True)
    env.filters.update(to_json=json.dumps, bool=bool)
    return env.from_string((ROLE / f"templates/{name}").read_text()).render(variables)


def test_offline_bounded_compose() -> None:
    config = yaml.safe_load(render("compose.yml.j2"))
    assert config["name"] == "cookscodeinc-solidinvoice"
    assert config["networks"] == {
        "invoice": {"driver": "bridge", "internal": True},
        "ingress": {"driver": "bridge"},
    }
    app = config["services"]["solidinvoice"]
    ingress = config["services"]["ingress"]
    assert "ports" not in app
    assert app["networks"] == ["invoice"]
    assert app["user"] == "1000:1000"
    assert app["volumes"] == ["/opt/solidinvoice/data:/etc/solidinvoice"]
    assert app["environment"]["HOME"] == "/etc/solidinvoice"
    assert app["environment"]["SOLIDINVOICE_CONFIG_DIR"] == "/etc/solidinvoice"
    assert app["command"][app["command"].index("--messenger-workers") + 1] == "0"
    assert ingress["ports"] == ["127.0.0.1:8765:8080"]
    assert ingress["networks"] == ["invoice", "ingress"]
    assert ingress["user"] == "101:101"
    assert ingress["volumes"] == [
        "/opt/solidinvoice/nginx.conf:/etc/nginx/nginx.conf:ro"
    ]
    assert ingress["depends_on"] == {"solidinvoice": {"condition": "service_healthy"}}
    for service in (app, ingress):
        assert "@sha256:" in service["image"]
        assert service["read_only"] is True
        assert service["restart"] == "no"
        assert service["cap_drop"] == ["ALL"]
        assert service["security_opt"] == ["no-new-privileges:true"]
        assert service["pids_limit"] > 0
        for key in ("privileged", "network_mode", "extra_hosts", "env_file", "devices"):
            assert key not in service
        assert "docker.sock" not in str(service)


def test_port_and_path_overrides() -> None:
    config = yaml.safe_load(
        render(
            "compose.yml.j2",
            solidinvoice_external_port=18765,
            solidinvoice_base_dir="/srv/solidinvoice",
        )
    )
    assert config["services"]["ingress"]["ports"] == ["127.0.0.1:18765:8080"]
    assert config["services"]["solidinvoice"]["volumes"] == [
        "/srv/solidinvoice/data:/etc/solidinvoice"
    ]


def test_ingress_is_not_a_general_proxy() -> None:
    config = render("nginx.conf.j2", solidinvoice_external_port=18765)
    for text in (
        "server_name localhost 127.0.0.1;",
        "return 421;",
        "location = /_mcp { return 403; }",
        "location ^~ /_mcp/ { return 403; }",
        "location ^~ /oauth/ { return 403; }",
        "location ^~ /.well-known/ { return 403; }",
        "set $invoice_upstream http://solidinvoice:8765;",
        "proxy_set_header X-Forwarded-Port 18765;",
        'proxy_set_header CF-Visitor "";',
        'proxy_set_header CF-Connecting-IP "";',
        'proxy_set_header Forwarded "";',
    ):
        assert text in config


def test_explicit_approval_and_preservation() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
    assert defaults["solidinvoice_deployment_approved"] is False
    tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
    assert "solidinvoice_deployment_approved or ansible_check_mode" in (
        tasks[0]["ansible.builtin.assert"]["that"]
    )
    for task in tasks:
        if "ansible.builtin.include_tasks" in task:
            assert "not ansible_check_mode" in task["when"]
    teardown = yaml.safe_load((ROLE / "tasks/state/teardown.yml").read_text())
    assert teardown[1]["loop"] == [
        "{{ solidinvoice_file.compose }}",
        "{{ solidinvoice_file.ingress }}",
    ]
    assert teardown[1]["ansible.builtin.file"]["state"] == "absent"
    seed = yaml.safe_load((ROLE / "tasks/configure/01_seed.yml").read_text())
    assert seed[1]["ansible.builtin.copy"]["force"] is False
    assert seed[1]["ansible.builtin.copy"]["content"].encode() == MARKER


def info(mode: int, uid: int = 0, size: int = 0, links: int = 1) -> Any:
    return SimpleNamespace(st_mode=mode, st_uid=uid, st_size=size, st_nlink=links)


def owned() -> dict[Path, Any]:
    return {
        Path("/"): info(stat.S_IFDIR | 0o755),
        Path("/opt"): info(stat.S_IFDIR | 0o755),
        BASE: info(stat.S_IFDIR | 0o700),
        BASE
        / ".cookscodeinc-solidinvoice": info(stat.S_IFREG | 0o600, size=len(MARKER)),
        BASE / "compose.yml": info(stat.S_IFREG | 0o600),
        BASE / "nginx.conf": info(stat.S_IFREG | 0o644),
        BASE / "data": info(stat.S_IFDIR | 0o700, uid=1000),
    }


def check_paths(entries: dict[Path, Any], marker: bytes = MARKER) -> str:
    def fake_lstat(path: Path) -> Any:
        if path not in entries:
            raise FileNotFoundError(str(path))
        return entries[path]

    with (
        patch.object(Path, "lstat", fake_lstat),
        patch.object(Path, "read_bytes", return_value=marker),
    ):
        return str(GUARD(BASE))


def test_fresh_and_owned_deployment() -> None:
    assert check_paths(owned()) == "owned"
    assert (
        check_paths({p: v for p, v in owned().items() if p in BASE.parents}) == "vacant"
    )


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (Path("/opt"), info(stat.S_IFLNK | 0o777)),
        (Path("/opt"), info(stat.S_IFDIR | 0o775)),
        (BASE, info(stat.S_IFDIR | 0o755)),
        (BASE, info(stat.S_IFDIR | 0o700, uid=1000)),
        (
            BASE / ".cookscodeinc-solidinvoice",
            info(stat.S_IFLNK | 0o600, size=len(MARKER)),
        ),
        (
            BASE / ".cookscodeinc-solidinvoice",
            info(stat.S_IFREG | 0o600, size=len(MARKER), links=2),
        ),
        (BASE / "compose.yml", info(stat.S_IFLNK | 0o600)),
        (BASE / "nginx.conf", info(stat.S_IFREG | 0o666)),
        (BASE / "data", info(stat.S_IFLNK | 0o700, uid=1000)),
        (BASE / "data", info(stat.S_IFDIR | 0o700)),
    ],
)
def test_reject_unsafe_path(path: Path, value: Any) -> None:
    entries = owned()
    entries[path] = value
    with pytest.raises(ValueError):
        check_paths(entries)


def test_reject_unmarked_or_unrelated_directory() -> None:
    entries = owned()
    del entries[BASE / ".cookscodeinc-solidinvoice"]
    with pytest.raises(FileNotFoundError):
        check_paths(entries)
    with pytest.raises(ValueError):
        check_paths(owned(), b"x" * len(MARKER))


def test_a_named_proxy_is_answered_as_https_and_nothing_changes_without_one() -> None:
    plain = render("nginx.conf.j2")
    assert (
        "server_name localhost 127.0.0.1;" in plain
        and "X-Forwarded-Proto http;" in plain
    )
    assert (
        "$invoice_proto" not in plain
        and "labels"
        not in yaml.safe_load(render("compose.yml.j2"))["services"]["ingress"]
    )
    named = render("nginx.conf.j2", solidinvoice_server_names=["invoice.example.com"])
    assert "server_name localhost 127.0.0.1 invoice.example.com;" in named
    assert (
        "invoice.example.com https;" in named
        and "X-Forwarded-Proto $invoice_proto;" in named
    )
    assert "return 421;" in named
    compose = render(
        "compose.yml.j2", solidinvoice_server_names=["invoice.example.com"]
    )
    assert list(yaml.safe_load(compose)["services"]["ingress"]["labels"].values()) == [
        "invoice.example.com"
    ]
    app = yaml.safe_load(compose)["services"]["solidinvoice"]["environment"]
    assert app["SOLIDINVOICE_APPLICATION_URL"] == "https://invoice.example.com"
    plain_app = yaml.safe_load(render("compose.yml.j2"))["services"]["solidinvoice"]
    assert "SOLIDINVOICE_APPLICATION_URL" not in plain_app["environment"]
