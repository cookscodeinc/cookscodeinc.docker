# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The live_site role: neutral defaults, never the Cloudflare API, secrets only from the owner's files."""

from pathlib import Path

import yaml

ROLE = Path(__file__).resolve().parents[1] / "roles" / "live_site"


def load(relative: str) -> object:
    return yaml.safe_load((ROLE / relative).read_text(encoding="utf-8"))


def task_text() -> str:
    return "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted((ROLE / "tasks").rglob("*.yml"))
    )


def test_defaults_name_no_site() -> None:
    """Reusable by anyone: nothing about one host, domain, account or repository."""
    defaults = load("defaults/main.yml")
    assert isinstance(defaults, dict)
    for name in (
        "live_site_name",
        "live_site_host",
        "live_site_forgejo_api",
        "live_site_forgejo_user",
    ):
        assert defaults[name] == "", name
    assert defaults["live_site_port"] == 0
    assert defaults["live_site_tunnel_state"] == "unchanged"
    assert defaults["live_site_branch"] == "main"


def test_every_default_has_a_spec() -> None:
    defaults = load("defaults/main.yml")
    spec = load("meta/argument_specs.yml")["argument_specs"]["main"]["options"]
    assert isinstance(defaults, dict)
    assert sorted(defaults) == sorted(spec)


def test_never_the_cloudflare_api_and_no_token_in_the_role() -> None:
    text = task_text()
    assert "api.cloudflare.com" not in text
    assert "cloudflared tunnel create" not in text
    assert "TUNNEL_TOKEN=" not in (ROLE / "templates" / "tunnel.service.j2").read_text(
        encoding="utf-8"
    )
    assert "EnvironmentFile={{ live_site_tunnel_env }}" in (
        ROLE / "templates" / "tunnel.service.j2"
    ).read_text(encoding="utf-8")


def test_forgejo_secret_never_logged() -> None:
    for relative in ("tasks/configure/03_release.yml",):
        tasks = load(relative)
        assert isinstance(tasks, list)
        for task in tasks:
            body = yaml.safe_dump(task)
            if (
                "_live_site_forgejo_secret" in body
                and "slurp" not in body
                and "block" not in task
            ):
                assert task.get("no_log") is True, task["name"]


def test_data_files_never_replace_and_tunnel_waits_for_the_site() -> None:
    data = load("tasks/configure/04_data.yml")
    assert isinstance(data, list)
    assert data[0]["ansible.builtin.copy"]["force"] is False
    configure = load("tasks/configure/main.yml")
    assert isinstance(configure, list)
    start = next(
        task
        for task in configure
        if task["ansible.builtin.include_tasks"] == "05_start.yml"
    )
    assert start["when"] == "_live_site_owner_files_ready | bool"
    assert "_live_site_owner_files_ready | bool" in (
        ROLE / "tasks/configure/06_tunnel.yml"
    ).read_text(encoding="utf-8")


def test_site_listens_only_where_probed() -> None:
    start = (ROLE / "tasks/configure/05_start.yml").read_text(encoding="utf-8")
    assert (
        'url: "http://127.0.0.1:{{ live_site_port }}{{ live_site_probe_path }}"'
        in start
    )
