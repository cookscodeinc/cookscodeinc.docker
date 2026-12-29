# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline tests for the program that builds application previews inside the guest."""

import io
import runpy
import tarfile
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / "roles/application_preview/files/app_preview"
GUEST = runpy.run_path(str(FILES / "stage_guest.py"))
BASE = "python:3.11.14-slim-bookworm@sha256:" + "6" * 64
CONFIG = {
    "dockerfile": "docker/Dockerfile",
    "base_reference": BASE,
    "base_tag": "python:3.11.14-slim-bookworm",
}


def archive(entries: Mapping[str, bytes | None], links: tuple[str, ...] = ()) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            if data is None:
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                tar.addfile(info)
            else:
                info.size = len(data)
                info.mode = 0o644
                tar.addfile(info, io.BytesIO(data))
        for name in links:
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            tar.addfile(info)
    return buffer.getvalue()


def test_extract_single_tree(tmp_path: Path) -> None:
    data = archive(
        {
            "repo/": None,
            "repo/docker/Dockerfile": b"FROM x\n",
            "repo/run.sh": b"#!/bin/sh\n",
        }
    )
    root = GUEST["extract"](data, tmp_path)
    assert root == tmp_path / "repo"
    assert (root / "docker/Dockerfile").read_bytes() == b"FROM x\n"


@pytest.mark.parametrize(
    ("entries", "links"),
    [
        ({"repo/../escape": b"x"}, ()),
        ({"/abs": b"x"}, ()),
        ({"one/a": b"x", "two/b": b"y"}, ()),
        ({"repo/a": b"x"}, ("repo/link",)),
    ],
)
def test_extract_rejects_unsafe_archives(
    tmp_path: Path, entries: dict[str, bytes], links: tuple[str, ...]
) -> None:
    with pytest.raises(ValueError):
        GUEST["extract"](archive(entries, links), tmp_path)


def test_offline_dockerfile_replaces_only_the_pinned_base(tmp_path: Path) -> None:
    (tmp_path / "docker").mkdir()
    (tmp_path / "docker/Dockerfile").write_text(f"# comment\nFROM {BASE}\nRUN true\n")
    assert (
        GUEST["offline_dockerfile"](tmp_path, CONFIG)
        == "# comment\nFROM python:3.11.14-slim-bookworm\nRUN true\n"
    )


@pytest.mark.parametrize(
    "dockerfile",
    [
        "FROM python:3.12-slim\n",
        f"FROM {BASE}\nFROM {BASE}\n",
        f"FROM {BASE} AS build\n",
    ],
)
def test_offline_dockerfile_refuses_other_bases(
    tmp_path: Path, dockerfile: str
) -> None:
    (tmp_path / "docker").mkdir()
    (tmp_path / "docker/Dockerfile").write_text(dockerfile)
    with pytest.raises(ValueError):
        GUEST["offline_dockerfile"](tmp_path, CONFIG)


DATA = {
    "path": "/srv/data",
    "source": "example-data",
    "samples": [
        {"path": "lists/one.json", "content": '["sample"]'},
        {"path": "two.txt", "content": ""},
    ],
}


def test_the_data_is_the_revisions_own_or_the_samples(tmp_path: Path) -> None:
    source = tmp_path / "src"
    (source / "example-data/notes").mkdir(parents=True)
    (source / "example-data/notes/one.md").write_text("own")
    for name in ("own", "sampled", "only-samples"):
        (tmp_path / name).mkdir()
    GUEST["stage_data"](source, tmp_path / "own", DATA)
    own = tmp_path / "own/data"
    assert [p.relative_to(own).as_posix() for p in own.rglob("*") if p.is_file()] == [
        "notes/one.md"
    ]
    # Another folder, or a file of that name, is not the data.
    (tmp_path / "other").mkdir()
    (tmp_path / "other/example-data").write_text("a file")
    GUEST["stage_data"](tmp_path / "other", tmp_path / "sampled", DATA)
    sampled = tmp_path / "sampled/data"
    assert (sampled / "lists/one.json").read_text() == '["sample"]'
    assert (sampled / "two.txt").read_text() == ""
    settings = {key: value for key, value in DATA.items() if key != "source"}
    GUEST["stage_data"](source, tmp_path / "only-samples", settings)
    assert (tmp_path / "only-samples/data/two.txt").is_file()
    assert GUEST["MAX_ARCHIVE"] >= 256 * 1024 * 1024


def zipped(
    entries: dict[str, bytes | None],
    outer_name: str = "site.zip",
    modes: dict[str, int] | None = None,
) -> bytes:
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as archive:
        for name, data in entries.items():
            info = zipfile.ZipInfo(name)
            if modes and name in modes:
                info.external_attr = modes[name] << 16
            archive.writestr(info, data or b"")
    outer = io.BytesIO()
    with zipfile.ZipFile(outer, "w") as archive:
        archive.writestr(outer_name, inner.getvalue())
    return outer.getvalue()


SITE = zipped(
    {
        "index.html": b"<h1>HQ</h1>",
        "sign-in/employees/index.html": b"x",
        ".well-known/security.txt": b"y",
    }
)


def guest_config() -> dict[str, Any]:
    return {
        "base_reference": BASE,
        "base_tag": "python:3.11.14-slim-bookworm",
        "base_layers": ["sha256:" + "3" * 64],
        "apps": [
            {
                "alias": "example-app",
                "dockerfile": "docker/Dockerfile",
                "image": "cookscodeinc-app-preview/example-app",
                "data": DATA,
                "secret_files": ["/run/app/password"],
                "site_artifact": "",
                "port": 4000,
                "relay_port": 18080,
                "health_path": "/protected",
                "health_status": 401,
                "args": ["--container"],
                "tmpfs": [],
            },
            {
                "alias": "example-site-portal",
                "dockerfile": "docker/Portal.Dockerfile",
                "image": "cookscodeinc-app-preview/example-site-portal",
                "site_artifact": "pages",
                "port": 4003,
                "relay_port": 18081,
                "health_path": "/sign-in/employees",
                "health_status": 200,
                "args": ["--container"],
                "tmpfs": ["/data"],
            },
        ],
    }


def test_guest_merges_shared_settings_into_each_application() -> None:
    config = guest_config()
    plain, portal = GUEST["applications"](config)
    assert plain["base_reference"] == BASE and portal["base_reference"] == BASE
    assert (
        GUEST["application"](config, None)["alias"] == "example-app"
    )  # an older host program
    assert (
        GUEST["application"](config, "example-site-portal")["dockerfile"]
        == "docker/Portal.Dockerfile"
    )
    with pytest.raises(ValueError):
        GUEST["application"](config, "missing")


@pytest.mark.parametrize(
    "change",
    [
        {"data": {"path": "/data"}},
        {"data": {"source": "example-data"}},
        {"data": {"path": "data", "source": "example-data"}},
        {"data": {"path": "/data", "source": "../outside"}},
        {"data": {"path": "/data", "source": "/etc"}},
        {"data": {"path": "/data", "samples": [{"path": "../x", "content": ""}]}},
        {"data": {"path": "/data", "samples": [{"path": "x"}]}},
        {"data": {"path": "/data", "samples": [{"path": "x", "content": ""}] * 2}},
        {"data": {"path": "/data", "source": "example-data", "owner": "0"}},
        {"secret_files": "/run/app/password"},
        {"secret_files": ["run/app/password"]},
        {"secret_files": ["/run/../etc/shadow"]},
        {"site_artifact": "zip"},
        {"tmpfs": ["relative"]},
        {"alias": "example-app"},
        {"alias": "../x"},
    ],
)
def test_guest_refuses_bad_application_settings(change: dict[str, Any]) -> None:
    config = guest_config()
    config["apps"][1].update(change)
    with pytest.raises(ValueError):
        GUEST["applications"](config)


def test_history_moves_to_the_first_application_and_is_kept(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setitem(GUEST["migrate"].__globals__, "STATE", tmp_path)
    (tmp_path / "history.json").write_text(
        '{"current": "' + "a" * 40 + '", "deployments": [], "held": []}'
    )
    GUEST["migrate"]("example-app")
    assert not (tmp_path / "history.json").exists()
    assert GUEST["read_history"]("example-app")["current"] == "a" * 40
    assert GUEST["read_history"]("example-site-portal") == {
        "current": None,
        "deployments": [],
        "held": [],
    }
    # A second move never overwrites an existing per-application history.
    (tmp_path / "history.json").write_text(
        '{"current": null, "deployments": [], "held": []}'
    )
    GUEST["migrate"]("example-app")
    assert (tmp_path / "history.json").exists()
    assert GUEST["read_history"]("example-app")["current"] == "a" * 40
    GUEST["write_history"](
        "example-site-portal", {"current": "b" * 40, "deployments": [], "held": []}
    )
    assert (tmp_path / "example-site-portal" / "history.json").is_file()


def test_extract_site_into_the_build_context(tmp_path: Path) -> None:
    GUEST["extract_site"](SITE, tmp_path / "_site")
    assert (tmp_path / "_site/index.html").read_bytes() == b"<h1>HQ</h1>"
    assert (tmp_path / "_site/.well-known/security.txt").is_file()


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
        GUEST["extract_site"](data, tmp_path / "_site")


def test_payload_reads_source_then_site_exactly() -> None:
    stream = io.BytesIO(b"SOURCESITE")
    assert GUEST["read_payload"]({"size": 6, "site_size": 4}, stream) == (
        b"SOURCE",
        b"SITE",
    )
    assert GUEST["read_payload"]({"size": 6}, io.BytesIO(b"SOURCE")) == (b"SOURCE", b"")
    with pytest.raises(ValueError):
        GUEST["read_payload"]({"size": 6, "site_size": 4}, io.BytesIO(b"SOURCESITE!"))
    with pytest.raises(ValueError):
        GUEST["read_payload"]({"size": 6, "site_size": 5}, io.BytesIO(b"SOURCESITE"))


def test_manager_request_names_tmpfs_and_secret_files_only_when_set() -> None:
    plain, portal = GUEST["applications"](guest_config())
    request = GUEST["manager_request"]("a" * 40, "sha256:" + "1" * 64, plain)
    assert "tmpfs" not in request and request["secrets"] == ["/run/app/password"]
    request = GUEST["manager_request"]("a" * 40, "sha256:" + "1" * 64, portal)
    assert (
        request["tmpfs"] == ["/data"]
        and request["relay_port"] == 18081
        and request["alias"] == "example-site-portal"
        and "secrets" not in request
    )


def build_with(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, app: dict[str, Any], site: bytes
) -> list[str]:
    """Run build() with Docker replaced; return the preview layer Dockerfile."""
    layers: list[str] = []
    names = GUEST["build"].__globals__

    def run(*argv: str, **kwargs: Any) -> str:
        if argv[:2] == ("docker", "build") and "-f" not in argv:
            layers.append((Path(argv[-1]) / "Dockerfile").read_text())
            layers.append(
                " ".join(
                    sorted(p.name for p in Path(argv[-1]).rglob("*") if p.is_file())
                )
            )
        if argv[:2] == ("docker", "build") and "-f" in argv:
            context = Path(argv[-1])
            layers.append("site:" + str((context / "_site/index.html").is_file()))
        return ""

    monkeypatch.setitem(names, "STATE", tmp_path)
    monkeypatch.setitem(names, "run", run)
    monkeypatch.setitem(names, "verify_base", lambda config: None)
    monkeypatch.setitem(names, "image_id", lambda reference: "sha256:" + "4" * 64)
    source = archive(
        {"repo/": None, "repo/" + app["dockerfile"]: f"FROM {BASE}\n".encode()}
    )
    assert GUEST["build"]("a" * 40, source, site, app) == "sha256:" + "4" * 64
    return layers


def test_build_adds_the_data_only_where_an_application_has_some(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plain, portal = GUEST["applications"](guest_config())
    layers = build_with(monkeypatch, tmp_path, plain, b"")
    assert layers[0] == "site:False"
    assert layers[1].splitlines() == [
        f"FROM {plain['image']}:{'a' * 40}",
        "USER 0:0",
        "COPY --chown=65534:65534 data /srv/data",
        "RUN find /srv/data -type d -exec chmod 0500 {} + "
        "&& find /srv/data -type f -exec chmod 0400 {} +",
        "USER 65534:65534",
        f"LABEL inc.cookscode.preview.revision={'a' * 40}",
    ]
    # The build context holds the samples and nothing about the secret file.
    assert layers[2] == "Dockerfile one.json two.txt"
    portal_layers = build_with(monkeypatch, tmp_path, portal, SITE)
    assert portal_layers[0] == "site:True"
    assert (
        portal_layers[1]
        == f"FROM {portal['image']}:{'a' * 40}\nLABEL inc.cookscode.preview.revision={'a' * 40}\n"
    )


def test_build_requires_the_site_exactly_where_configured(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plain, portal = GUEST["applications"](guest_config())
    with pytest.raises(ValueError):
        build_with(monkeypatch, tmp_path, portal, b"")
    with pytest.raises(ValueError):
        build_with(monkeypatch, tmp_path, plain, SITE)


CLIENT_SITE = zipped({"index.html": b"<h1>Client</h1>", "about/index.html": b"a"})


def guest_portal_with_extras() -> dict[str, Any]:
    config = guest_config()
    config["apps"][1]["extra_paths"] = ["_clients/example-site"]
    return GUEST["applications"](config)[1]


@pytest.mark.parametrize(
    "paths",
    [
        ["_site"],
        ["_site/x"],
        ["../x"],
        ["/abs"],
        [".hidden"],
        ["a", "a"],
        ["x"] * 11,
        "a",
    ],
)
def test_guest_refuses_bad_extra_paths(paths: Any) -> None:
    config = guest_config()
    config["apps"][1]["extra_paths"] = paths
    with pytest.raises(ValueError):
        GUEST["applications"](config)


def test_payload_reads_extras_after_the_site() -> None:
    header = {
        "size": 6,
        "site_size": 4,
        "extras": [{"path": "_clients/example-site", "size": 6}],
    }
    stream = io.BytesIO(b"SOURCESITECLIENT")
    assert GUEST["read_payload"](header, stream) == (b"SOURCE", b"SITE")
    assert GUEST["read_extras"](header, stream) == [
        ("_clients/example-site", b"CLIENT")
    ]
    with pytest.raises(ValueError):
        GUEST["read_extras"](
            {"extras": [{"path": "x", "size": 9}]}, io.BytesIO(b"SHORT")
        )
    with pytest.raises(ValueError):
        GUEST["read_extras"]({"extras": [{"path": "x", "size": 0}]}, io.BytesIO(b""))


def test_build_unpacks_each_extra_artifact_into_its_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    portal = guest_portal_with_extras()
    seen: list[bool] = []
    names = GUEST["build"].__globals__

    def run(*argv: str, **kwargs: Any) -> str:
        if argv[:2] == ("docker", "build") and "-f" in argv:
            context = Path(argv[-1])
            seen.append((context / "_clients/example-site/about/index.html").is_file())
        return ""

    monkeypatch.setitem(names, "STATE", tmp_path)
    monkeypatch.setitem(names, "run", run)
    monkeypatch.setitem(names, "verify_base", lambda config: None)
    monkeypatch.setitem(names, "image_id", lambda reference: "sha256:" + "4" * 64)
    source = archive(
        {"repo/": None, "repo/docker/Portal.Dockerfile": f"FROM {BASE}\n".encode()}
    )
    GUEST["build"](
        "a" * 40, source, SITE, portal, [("_clients/example-site", CLIENT_SITE)]
    )
    assert seen == [True]
    with pytest.raises(ValueError):
        GUEST["build"](
            "a" * 40, source, SITE, portal, [("_clients/other", CLIENT_SITE)]
        )
    taken = archive(
        {
            "repo/": None,
            "repo/docker/Portal.Dockerfile": f"FROM {BASE}\n".encode(),
            "repo/_clients/example-site/index.html": b"committed",
        }
    )
    with pytest.raises(ValueError):
        GUEST["build"](
            "a" * 40, taken, SITE, portal, [("_clients/example-site", CLIENT_SITE)]
        )


def test_the_files_that_the_preview_machine_gets_stay_where_they_are() -> None:
    """The role that makes the machine takes them from these places: another place is a breaking change."""
    role = ROOT / "roles/application_preview/files"
    places = ["app_preview/stage_guest.py", "application_preview.py"]
    assert places == sorted(
        p.relative_to(role).as_posix()
        for p in role.rglob("*")
        if p.is_file() and p.suffix != ".pyc"
    )
