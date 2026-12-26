# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Verify the office is a private, read-only view of fresh status aliases."""

import hashlib
import http.client
import io
import json
import os
import runpy
import tarfile
import time
from collections.abc import Iterator
from pathlib import Path
from threading import Thread
from typing import Any

import pytest
import yaml
from jinja2 import Environment, StrictUndefined

ROLE = Path(__file__).resolve().parents[1] / "roles/cubicle"
MODULE = runpy.run_path(str(ROLE / "files/status_server.py"))
EXTRACTOR = runpy.run_path(str(ROLE / "files/prepare_assets.py"))
REGISTRY = {
    "company": "Example office",
    "agents": {"engineer": {"name": "Example Engineer", "role": "engineering"}},
}


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value))
    path.chmod(0o644)


@pytest.mark.parametrize(
    "observation,expected",
    [
        ({"observed_at": 100, "state": "running"}, "running"),
        ({"observed_at": 70, "state": "queued"}, "waiting"),
        ({"observed_at": 69, "state": "running"}, "paused"),
        ({"observed_at": 101, "state": "running"}, "paused"),
        ({"observed_at": 100, "state": "unknown"}, "paused"),
        ({"observed_at": True, "state": "running"}, "paused"),
        ({"observed_at": 100, "state": "failed", "prompt": "private"}, "error"),
    ],
)
def test_feed_only_exposes_registered_status(
    observation: dict[str, Any], expected: str
) -> None:
    result = MODULE["build_feed"](REGISTRY, {"engineer": observation}, 100)
    assert result == {
        "company": "Example office",
        "agents": [
            {
                "id": "engineer",
                "name": "Example Engineer",
                "role": "Engineering",
                "status": expected,
            }
        ],
    }


def test_registry_validation_rejects_unknown_or_unsafe_alias() -> None:
    with pytest.raises(ValueError):
        MODULE["build_feed"](REGISTRY, {"other": {}}, 100)
    with pytest.raises(ValueError):
        MODULE["validate_registry"]({"company": "<script>", "agents": {}})
    with pytest.raises(ValueError):
        MODULE["validate_registry"](
            {
                "company": "Example",
                "agents": {
                    "engineer": {
                        "name": "Example",
                        "role": "engineering",
                        "token": "private",
                    },
                },
            }
        )


@pytest.fixture
def office(tmp_path: Path) -> Iterator[Any]:
    assets = tmp_path / "assets"
    status = tmp_path / "status"
    status.mkdir()
    for name in set(MODULE["ASSETS"].values()):
        target = assets / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("reviewed synthetic asset")
    write_json(status / "registry.json", REGISTRY)
    write_json(
        status / "observations.json",
        {
            "engineer": {
                "observed_at": int(time.time()),
                "state": "running",
                "task": "private",
            }
        },
    )
    with MODULE["OfficeServer"](("127.0.0.1", 0), assets, status, 0) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=5)
            assert not thread.is_alive()


def request(
    server: Any, method: str, path: str, host: str | None = None
) -> tuple[int, dict[str, str], bytes]:
    host_name, port = server.server_address
    conn = http.client.HTTPConnection(host_name, port, timeout=5)
    try:
        headers = {} if host is None else {"Host": host}
        conn.request(method, path, headers=headers)
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        conn.close()


def test_read_only_http_and_stale_status(office: Any) -> None:
    status, headers, body = request(office, "GET", "/api/feed/0")
    assert status == 200 and json.loads(body)["agents"][0]["status"] == "running"
    assert b"private" not in body
    assert headers["Cache-Control"] == "no-store"
    assert "connect-src 'self'" in headers["Content-Security-Policy"]
    assert request(office, "HEAD", "/api/feed/0")[2] == b""
    config = json.loads(request(office, "GET", "/config.json")[2])
    assert config["sources"] == [
        {"kind": "feed", "label": "Agents", "path": "/api/feed/0"}
    ]
    assert request(office, "GET", "/")[0] == 200
    assert request(office, "GET", "/LICENSE")[0] == 200
    assert request(office, "GET", "/?embed=paperclip")[0] == 404
    assert request(office, "GET", "/api/feed/0", "external.example")[0] == 403
    for path in (
        "/api/cubicle/dispatch",
        "/api/cubicle/github",
        "/api/cubicle/update",
        "/api/telegram",
        "/api/companies",
        "/status/registry.json",
        "/../registry.json",
    ):
        assert request(office, "GET", path)[0] == 404
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            assert request(office, method, path)[0] == 405
    write_json(
        office.status / "observations.json",
        {"engineer": {"observed_at": 1, "state": "running"}},
    )
    assert (
        json.loads(request(office, "GET", "/api/feed/0")[2])["agents"][0]["status"]
        == "paused"
    )
    (office.status / "observations.json").write_text("malformed")
    assert (
        json.loads(request(office, "GET", "/api/feed/0")[2])["agents"][0]["status"]
        == "paused"
    )
    (office.status / "observations.json").unlink()
    (office.status / "observations.json").symlink_to(office.status / "registry.json")
    assert (
        json.loads(request(office, "GET", "/api/feed/0")[2])["agents"][0]["status"]
        == "paused"
    )


def test_pinned_asset_extraction_never_installs_server_code(tmp_path: Path) -> None:
    archive = tmp_path / "fixture.tgz"
    with tarfile.open(archive, "w:gz") as out:
        for name in (*EXTRACTOR["FILES"], "bin/cubicle.js"):
            content = name.encode()
            info = tarfile.TarInfo("package/" + name)
            info.size = len(content)
            out.addfile(info, io.BytesIO(content))
    with pytest.raises(ValueError, match="digest"):
        EXTRACTOR["install"](archive, tmp_path / "assets")
    install = EXTRACTOR["install"]
    install.__globals__["SHA256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
    old_mask = os.umask(0o077)
    try:
        assert install(archive, tmp_path / "assets") is True
        assert install(archive, tmp_path / "assets") is False
    finally:
        os.umask(old_mask)
    assert not (tmp_path / "assets/bin").exists()
    assert (tmp_path / "assets/public/index.html").stat().st_mode & 0o777 == 0o644
    assert (tmp_path / "assets/public").stat().st_mode & 0o777 == 0o755
    (tmp_path / "assets/public/index.html").write_text("changed")
    with pytest.raises(ValueError, match="differs"):
        install(archive, tmp_path / "assets")


def test_compose_has_only_read_only_mounts_and_private_networks() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
    defaults.update(
        cubicle_directory={
            "assets": "/opt/cubicle/assets",
            "status": "/opt/cubicle/status",
        },
        cubicle_file={
            "server": "/opt/cubicle/status_server.py",
            "ingress": "/opt/cubicle/nginx.conf",
        },
        role_path=str(ROLE),
    )
    environment = Environment(undefined=StrictUndefined, autoescape=False)
    environment.filters["to_json"] = json.dumps
    environment.filters["bool"] = bool
    environment.filters["hash"] = lambda value, algorithm: hashlib.new(
        algorithm, value.encode()
    ).hexdigest()

    def lookup(plugin: str, path: str) -> str:
        assert plugin == "ansible.builtin.file"
        assert Path(path) == ROLE / "files/status_server.py"
        return Path(path).read_text()

    data = yaml.safe_load(
        environment.from_string((ROLE / "templates/compose.yml.j2").read_text()).render(
            defaults, lookup=lookup
        )
    )
    assert data["networks"]["office"]["internal"] is True
    services = data["services"]
    assert services["office"]["networks"] == ["office"]
    assert "ports" not in services["office"]
    assert services["ingress"]["ports"] == ["127.0.0.1:3200:8080"]
    for service in services.values():
        assert service["read_only"] is True
        assert service["cap_drop"] == ["ALL"]
        assert service["security_opt"] == ["no-new-privileges:true"]
        assert all(volume.endswith(":ro") for volume in service["volumes"])
        assert "@sha256:" in service["image"]
    assert defaults["cubicle_deploy_approved"] is False
    assert "limit_except GET" in (ROLE / "templates/nginx.conf.j2").read_text()


@pytest.mark.parametrize("clock", [True, False])
def test_feed_rejects_boolean_clock(clock: bool) -> None:
    with pytest.raises(ValueError, match="Invalid observation clock"):
        MODULE["build_feed"](REGISTRY, {}, clock)


def test_asset_install_parses_only_authenticated_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = tmp_path / "fixture.tgz"
    replacement = tmp_path / "replacement.tgz"
    extractor = runpy.run_path(str(ROLE / "files/prepare_assets.py"))
    for path, prefix in ((archive, b"verified:"), (replacement, b"unverified:")):
        with tarfile.open(path, "w:gz") as out:
            for name in extractor["FILES"]:
                content = prefix + name.encode()
                info = tarfile.TarInfo("package/" + name)
                info.size = len(content)
                out.addfile(info, io.BytesIO(content))
    install = extractor["install"]
    monkeypatch.setitem(
        install.__globals__, "SHA256", hashlib.sha256(archive.read_bytes()).hexdigest()
    )
    real_read = Path.read_bytes
    replaced = False

    def replace_after_read(path: Path) -> bytes:
        nonlocal replaced
        result = real_read(path)
        if path == archive and not replaced:
            replacement.replace(archive)
            replaced = True
        return result

    monkeypatch.setattr(Path, "read_bytes", replace_after_read)
    assert install(archive, tmp_path / "assets") is True
    assert replaced
    assert (tmp_path / "assets/public/index.html").read_bytes() == (
        b"verified:public/index.html"
    )


def test_only_listed_names_are_added_to_the_accepted_hosts(office: Any) -> None:
    assert request(office, "GET", "/api/feed/0", host="office.example.com")[0] == 403
    office.hosts |= {"office.example.com"}
    assert request(office, "GET", "/api/feed/0", host="office.example.com")[0] == 200
    assert request(office, "GET", "/api/feed/0", host="other.example.com")[0] == 403


def test_the_listed_names_reach_the_server(tmp_path: Path) -> None:
    assets = tmp_path / "assets"
    for name in set(MODULE["ASSETS"].values()):
        target = assets / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("reviewed synthetic asset")
    write_json(tmp_path / "registry.json", REGISTRY)
    with MODULE["OfficeServer"](
        ("127.0.0.1", 0), assets, tmp_path, 3200, ("office.example.com",)
    ) as server:
        assert server.hosts == {
            "office.example.com",
            "localhost:3200",
            "127.0.0.1:3200",
        }
