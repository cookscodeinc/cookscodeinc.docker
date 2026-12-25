# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The static preview publisher and server against a fake Forgejo (tests/fixtures/fake_forgejo.py).

Exercises the real publisher path (web login, bounded API reads without redirects, artifact download over the web
route, extraction, atomic symlink switch, old-version cleanup) and the host-name server, including what happens
when a listed repository is renamed in Forgejo before the site list is updated.
"""

import base64
import http.server
import importlib.util
import json
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def load_module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


FAKE = load_module("fake_forgejo", ROOT / "tests/fixtures/fake_forgejo.py")
PUBLISH = load_module("pages_publish", ROOT / "roles/forgejo/files/pages_publish.py")
SERVE = load_module("pages_serve", ROOT / "roles/forgejo/files/pages_serve.py")

SITES = ["owner/website", "owner/hq", "personal/home"]
READER = "forgejo-pages"
PASSWORD = "synthetic-reader-password"


@pytest.fixture
def forgejo(tmp_path: Path) -> Any:
    """A running fake Forgejo with three repositories and the restricted preview reader enrolled on all of them."""
    state_path = tmp_path / "forgejo.json"
    state = FAKE.new_state(SITES)
    state["users"][READER] = {"password": PASSWORD, "admin": False, "restricted": True}
    for repo in state["repos"].values():
        repo["collaborators"].append(READER)
    FAKE.save(state_path, state)
    with FAKE.FakeForgejo(state_path) as server:
        server.state_path = state_path
        yield server


def config(
    forgejo: Any, tmp_path: Path, sites: list[tuple[str, str]]
) -> dict[str, Any]:
    state = tmp_path / "published"
    state.mkdir(exist_ok=True)
    return {
        "base": f"http://127.0.0.1:{forgejo.port}",
        "username": READER,
        "state": str(state),
        "sites": [
            {"repository": repo, "alias": alias, "branch": "develop"}
            for repo, alias in sites
        ],
    }


def served(published: Path, alias: str) -> str:
    return (published / alias / "index.html").read_text(encoding="utf-8")


def test_publish_serves_every_site_and_repeats_without_change(
    forgejo: Any, tmp_path: Path
) -> None:
    cfg = config(
        forgejo,
        tmp_path,
        [("owner/website", "site"), ("owner/hq", "hq"), ("personal/home", "home")],
    )
    published = Path(cfg["state"])
    assert PUBLISH.publish(cfg, PASSWORD) == []
    for alias, repo in (
        ("site", "owner/website"),
        ("hq", "owner/hq"),
        ("home", "personal/home"),
    ):
        assert served(published, alias) == f"<html>{repo} revision 1</html>"
        assert (published / alias).is_symlink()
    before = {path.name: path.lstat().st_mtime_ns for path in published.iterdir()}
    PUBLISH.publish(cfg, PASSWORD)
    assert {
        path.name: path.lstat().st_mtime_ns for path in published.iterdir()
    } == before


def test_new_revision_replaces_the_old_version(forgejo: Any, tmp_path: Path) -> None:
    cfg = config(forgejo, tmp_path, [("owner/website", "site")])
    published = Path(cfg["state"])
    PUBLISH.publish(cfg, PASSWORD)
    first = (published / "site").resolve().name
    state = FAKE.load(forgejo.state_path)
    state["repos"]["owner/website"]["revision"] = 2
    state["repos"]["owner/website"]["run_id"] = 2000
    state["repos"]["owner/website"]["site"]["index.html"] = "<html>second</html>"
    FAKE.save(forgejo.state_path, state)
    PUBLISH.publish(cfg, PASSWORD)
    assert served(published, "site") == "<html>second</html>"
    assert not (published / first).exists()


@pytest.mark.parametrize("secure", [False, True])
def test_the_sign_in_holds_when_forgejo_marks_its_cookies_secure(
    forgejo: Any, tmp_path: Path, secure: bool
) -> None:
    state = FAKE.load(forgejo.state_path)
    FAKE.save(forgejo.state_path, state | {"secure_cookies": secure})
    cfg = config(forgejo, tmp_path, [("owner/website", "site")])
    result = as_installed(tmp_path, cfg)
    assert (result.returncode, result.stderr) == (0, "")
    assert served(Path(cfg["state"]), "site") == "<html>owner/website revision 1</html>"


def test_a_revision_that_is_not_built_yet_keeps_the_last_version(
    forgejo: Any, tmp_path: Path
) -> None:
    cfg = config(forgejo, tmp_path, [("owner/website", "site")])
    published = Path(cfg["state"])
    assert PUBLISH.publish(cfg, PASSWORD) == []
    first = (published / "site").resolve()
    state = FAKE.load(forgejo.state_path)
    state["repos"]["owner/website"] |= {"revision": 2, "built": 1}
    FAKE.save(forgejo.state_path, state)
    assert PUBLISH.publish(cfg, PASSWORD) == []
    assert (published / "site").resolve() == first and first.is_dir()


def test_reader_without_access_publishes_nothing(forgejo: Any, tmp_path: Path) -> None:
    state = FAKE.load(forgejo.state_path)
    state["repos"]["owner/website"]["collaborators"].remove(READER)
    FAKE.save(forgejo.state_path, state)
    cfg = config(forgejo, tmp_path, [("owner/website", "site")])
    assert PUBLISH.publish(cfg, PASSWORD) == [
        "site (owner/website): failed: HTTP Error 404: Not Found"
    ]
    assert not (Path(cfg["state"]) / "site").exists()


def test_renamed_repository_fails_until_the_site_list_names_the_new_name(
    forgejo: Any, tmp_path: Path
) -> None:
    """The window between the Forgejo rename and the Ansible run: only that site stops refreshing."""
    old = [("owner/website", "site"), ("owner/hq", "hq")]
    cfg = config(forgejo, tmp_path, old)
    published = Path(cfg["state"])
    PUBLISH.publish(cfg, PASSWORD)

    state = FAKE.load(forgejo.state_path)
    FAKE.rename(state, "owner/website", "owner/renamed")
    state["repos"]["owner/hq"]["revision"] = 2
    state["repos"]["owner/hq"]["run_id"] = 2000
    state["repos"]["owner/hq"]["site"]["index.html"] = "<html>hq two</html>"
    FAKE.save(forgejo.state_path, state)

    assert PUBLISH.publish(cfg, PASSWORD) == [
        "site (owner/website): failed: HTTP Error 404: Not Found"
    ]
    # Nothing is lost: its published content stays served, and the sites after it are refreshed.
    assert served(published, "site") == "<html>owner/website revision 1</html>"
    assert served(published, "hq") == "<html>hq two</html>"

    new = config(forgejo, tmp_path, [("owner/renamed", "renamed"), ("owner/hq", "hq")])
    PUBLISH.publish(new, PASSWORD)
    assert served(published, "renamed") == "<html>owner/website revision 1</html>"
    assert served(published, "hq") == "<html>hq two</html>"
    # The old alias stays on disk until the role prunes it (tasks/pages.yml, forgejo_pages_prune_stale).
    assert (published / "site").is_symlink()


@pytest.fixture
def busy(forgejo: Any) -> Any:
    """The first repository has 600 check runs, each with an event of 128 KiB: over 64 MiB as one list."""
    state = FAKE.load(forgejo.state_path)
    state["repos"]["owner/website"]["checks"] = 600
    FAKE.save(forgejo.state_path, state)
    return forgejo


def as_installed(
    tmp_path: Path, cfg: dict[str, Any]
) -> subprocess.CompletedProcess[str]:
    """Run the publisher as its unit does, from a folder that holds only the files the role installs."""
    tasks = yaml.safe_load((ROOT / "roles/forgejo/tasks/pages.yml").read_text())
    (install,) = [task for task in tasks if task["name"] == "Install preview programs"]
    assert install["loop"].index("pages_client.py") < install["loop"].index(
        "pages_publish.py"
    )
    programs = tmp_path / "programs"
    programs.mkdir()
    for name in install["loop"]:
        shutil.copy(ROOT / "roles/forgejo/files" / name, programs)
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    (tmp_path / "password").write_text(PASSWORD + "\n")
    return subprocess.run(
        [
            sys.executable,
            "-I",
            str(programs / "pages_publish.py"),
            str(tmp_path / "config.json"),
            str(tmp_path / "password"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_whole_list_of_a_busy_repository_is_more_than_the_publisher_accepts(
    busy: Any,
) -> None:
    base = f"http://127.0.0.1:{busy.port}"
    auth = "Basic " + base64.b64encode(f"{READER}:{PASSWORD}".encode()).decode()
    path = "/api/v1/repos/owner/website/actions/runs"
    with pytest.raises(ValueError, match="Response exceeds size limit"):
        PUBLISH.read(urllib.request.build_opener(), base, auth, path)


def test_a_busy_repository_is_published_and_so_are_the_sites_after_it(
    busy: Any, tmp_path: Path
) -> None:
    cfg = config(busy, tmp_path, [("owner/website", "site"), ("owner/hq", "hq")])
    result = as_installed(tmp_path, cfg)
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    published = Path(cfg["state"])
    assert served(published, "site") == "<html>owner/website revision 1</html>"
    assert served(published, "hq") == "<html>owner/hq revision 1</html>"


def test_a_failed_site_ends_the_run_as_failed_and_is_named(
    forgejo: Any, tmp_path: Path
) -> None:
    cfg = config(forgejo, tmp_path, [("owner/gone", "gone"), ("owner/hq", "hq")])
    result = as_installed(tmp_path, cfg)
    assert result.returncode == 1
    assert result.stderr == "gone (owner/gone): failed: HTTP Error 404: Not Found\n"
    assert served(Path(cfg["state"]), "hq") == "<html>owner/hq revision 1</html>"


def test_an_answer_that_breaks_off_does_not_stop_the_sites_after_it(
    forgejo: Any, tmp_path: Path
) -> None:
    state = FAKE.load(forgejo.state_path)
    state["repos"]["owner/website"]["breaks_off"] = True
    FAKE.save(forgejo.state_path, state)
    cfg = config(forgejo, tmp_path, [("owner/website", "site"), ("owner/hq", "hq")])
    (line,) = PUBLISH.publish(cfg, PASSWORD)
    assert line.startswith("site (owner/website): failed: IncompleteRead(")
    published = Path(cfg["state"])
    assert served(published, "hq") == "<html>owner/hq revision 1</html>"
    assert not (published / "site").exists()


def test_server_answers_only_configured_host_names(
    forgejo: Any, tmp_path: Path
) -> None:
    cfg = config(forgejo, tmp_path, [("owner/website", "renamed")])
    PUBLISH.publish(cfg, PASSWORD)
    server = SERVE.PreviewServer(("127.0.0.1", 0), SERVE.Handler)
    server.root = Path(cfg["state"])
    server.aliases = {"renamed"}
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]

    def status(host: str) -> int:
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/", headers={"Host": host}
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return int(response.status)
        except urllib.error.HTTPError as error:
            return error.code

    try:
        assert status(f"renamed.localhost:{port}") == 200
        assert status(f"site.localhost:{port}") == 404
        assert status(f"unexpected.localhost:{port}") == 404
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_server_forwards_an_application_host_name(tmp_path: Path) -> None:
    class Application(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = f"{self.headers.get('Host')} {self.path}".encode()
            self.send_response(401 if self.path == "/locked" else 200)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("WWW-Authenticate", 'Basic realm="application"')
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            pass

    application = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Application)
    upstream = application.server_address[1]
    server = SERVE.PreviewServer(("127.0.0.1", 0), SERVE.Handler)
    server.root = tmp_path
    server.aliases = set()
    server.apps = {"portal": upstream}
    threads = [
        threading.Thread(target=item.serve_forever, daemon=True)
        for item in (application, server)
    ]
    for thread in threads:
        thread.start()
    port = server.server_address[1]

    def fetch(host: str, path: str) -> tuple[int, str, str | None]:
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}", headers={"Host": host}
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read().decode(), None
        except urllib.error.HTTPError as error:
            challenge = error.headers.get("WWW-Authenticate")
            return error.code, error.read().decode(), challenge

    try:
        assert fetch(f"portal.localhost:{port}", "/api?x=1") == (
            200,
            f"127.0.0.1:{upstream} /api?x=1",
            None,
        )
        status, _, challenge = fetch(f"portal.localhost:{port}", "/locked")
        assert (status, challenge) == (401, 'Basic realm="application"')
        assert fetch(f"other.localhost:{port}", "/")[0] == 404
        application.shutdown()
        application.server_close()
        assert fetch(f"portal.localhost:{port}", "/")[0] == 502
    finally:
        server.shutdown()
        server.server_close()
        for thread in threads:
            thread.join(timeout=5)


def test_fake_cli_behaves_like_the_administrator_session_needs(tmp_path: Path) -> None:
    state = FAKE.new_state(SITES, admin="ansible-admin")
    listing = FAKE.cli(
        state, ["admin", "user", "list", "--config", "x", "--admin"]
    ).splitlines()
    assert listing[0].split()[1] == "Username" and [
        row.split()[1] for row in listing[1:]
    ] == ["ansible-admin"]
    FAKE.cli(
        state,
        [
            "admin",
            "user",
            "change-password",
            "--username",
            "ansible-admin",
            "--password",
            "p2",
        ],
    )
    assert state["users"]["ansible-admin"]["password"] == "p2"
    FAKE.cli(
        state,
        [
            "admin",
            "user",
            "create",
            "--admin",
            "--username",
            "second",
            "--password",
            "p3",
        ],
    )
    assert state["users"]["second"]["admin"] is True
