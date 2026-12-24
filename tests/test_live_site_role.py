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


# live_site_extra_artifacts: built sites of other repositories put into the release.
import io  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import runpy  # noqa: E402
import zipfile  # noqa: E402

import pytest  # noqa: E402

EXTRA = runpy.run_path(
    str(ROLE / "files" / "extra_artifact.py"), run_name="extra_artifact"
)


def zipped(
    files: dict[str, bytes],
    outer_name: str = "site.zip",
    modes: dict[str, int] | None = None,
) -> bytes:
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as archive:
        for name, data in files.items():
            info = zipfile.ZipInfo(name)
            if modes and name in modes:
                info.external_attr = modes[name] << 16
            archive.writestr(info, data)
    outer = io.BytesIO()
    with zipfile.ZipFile(outer, "w") as archive:
        archive.writestr(outer_name, inner.getvalue())
    return outer.getvalue()


SITE = zipped(
    {
        "index.html": b"<h1>Client</h1>",
        "about/index.html": b"a",
        ".well-known/security.txt": b"s",
    }
)


def test_extra_artifacts_default_to_none_and_are_specified() -> None:
    defaults = load("defaults/main.yml")
    assert isinstance(defaults, dict) and defaults["live_site_extra_artifacts"] == []
    spec = load("meta/argument_specs.yml")["argument_specs"]["main"]["options"][
        "live_site_extra_artifacts"
    ]
    assert sorted(spec["options"]) == ["artifact", "branch", "path", "repository"]
    assert all(option["required"] for option in spec["options"].values())


def test_extra_artifacts_go_in_before_the_build_and_never_carry_the_password() -> None:
    tasks = load("tasks/configure/03_release.yml")
    assert isinstance(tasks, list)
    (task,) = [task for task in tasks if "ansible.builtin.script" in task]
    command = task["ansible.builtin.script"]["cmd"]
    assert command.startswith("extra_artifact.py")
    assert "--password-file {{ live_site_forgejo_password_file | quote }}" in command
    assert "_live_site_forgejo_secret" not in command
    assert task["loop"] == "{{ live_site_extra_artifacts }}"


def test_extract_site_unpacks_owner_only(tmp_path: Path) -> None:
    EXTRA["extract_site"](SITE, tmp_path / "site")
    assert (tmp_path / "site/about/index.html").read_bytes() == b"a"
    assert (tmp_path / "site/.well-known/security.txt").is_file()
    assert (tmp_path / "site/index.html").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    "data",
    [
        zipped({"../escape.html": b"x", "index.html": b"x"}),
        zipped({"/abs.html": b"x", "index.html": b"x"}),
        zipped({"assets/.hidden": b"x", "index.html": b"x"}),
        zipped({"index.html": b"x", "link": b"/etc/passwd"}, modes={"link": 0o120777}),
        zipped({"about.html": b"no index"}),
        zipped({"index.html": b"x"}, outer_name="other.zip"),
    ],
)
def test_extract_site_refuses_unsafe_artifacts(tmp_path: Path, data: bytes) -> None:
    with pytest.raises(ValueError):
        EXTRA["extract_site"](data, tmp_path / "site")


def test_a_newer_run_replaces_the_site_and_the_same_run_is_not_fetched_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runs = {"id": 41}
    fetched: list[str] = []
    artifacts = {41: SITE, 42: zipped({"index.html": b"newer"})}

    class Forgejo:
        def __init__(
            self, base: str, username: str, password: str, repository: str
        ) -> None:
            assert password == "synthetic-password"

        def api(self, path: str) -> dict:
            assert path == "/actions/runs"
            return {
                "workflow_runs": [
                    {
                        "id": runs["id"],
                        "index_in_repo": 5,
                        "workflow_id": "pages.yml",
                        "event": "push",
                        "prettyref": "develop",
                        "status": "success",
                    },
                    {
                        "id": 999,
                        "index_in_repo": 9,
                        "workflow_id": "pages.yml",
                        "event": "push",
                        "prettyref": "main",
                        "status": "success",
                    },
                ]
            }

        def sign_in(self) -> None:
            pass

        def web(self, path: str) -> bytes:
            fetched.append(path)
            return artifacts[int(path.split("/")[-3])]

    monkeypatch.setitem(EXTRA["main"].__globals__, "Forgejo", Forgejo)
    secret = tmp_path / "password"
    secret.write_text("synthetic-password\n")
    dest = tmp_path / "release" / "_clients" / "example-site"
    argv = [
        "--forgejo",
        "http://forgejo.example.test",
        "--user",
        "reader",
        "--password-file",
        str(secret),
        "--repository",
        "example-org/example-site",
        "--branch",
        "develop",
        "--artifact",
        "client-preview",
        "--dest",
        str(dest),
        "--owner",
        f"{os.getuid()}:{os.getgid()}",
    ]
    assert EXTRA["main"](argv) == {"changed": True, "run": 41, "reason": "unpacked"}
    assert fetched == [
        "/example-org/example-site/actions/runs/41/artifacts/client-preview"
    ]
    assert (dest / "about/index.html").is_file()
    assert EXTRA["main"](argv)["changed"] is False and len(fetched) == 1
    runs["id"] = 42
    assert EXTRA["main"](argv)["changed"] is True
    assert (dest / "index.html").read_bytes() == b"newer" and not (
        dest / "about"
    ).exists()
    assert (
        not dest.with_name("example-site.new").exists()
        and not dest.with_name("example-site.old").exists()
    )
    assert "synthetic-password" not in json.dumps(EXTRA["main"](argv))
