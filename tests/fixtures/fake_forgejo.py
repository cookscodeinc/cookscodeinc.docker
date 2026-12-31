# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small stand-in for the parts of Forgejo that the static preview publisher uses.

It answers only what roles/forgejo/files/pages_identity.py, pages_publish.py and the role's acceptance
tasks ask for, on the loopback interface, with synthetic data:

- the web login (a CSRF cookie, then a session cookie) and the web artifact download of a pages run; with
  ``secure_cookies`` in the state both cookies are marked Secure, as Forgejo does when its ROOT_URL is https;
- for the local Flatpak mirror: ``/api/v1/repos/<owner>/<repo>/releases/latest`` and the web download of a release
  asset (``/<owner>/<repo>/releases/download/<tag>/<name>``), from a repository's optional ``releases`` list
  (``{"tag_name", "draft", "prerelease", "assets": {name: base64 content}}``, newest last);
- the API routes ``/api/v1/user``, ``/api/v1/users/<name>``, ``/api/v1/admin/users``,
  ``/api/v1/repos/<owner>/<repo>`` (with the caller's permissions), ``.../collaborators/<name>``,
  ``.../branches/<branch>`` and ``.../actions/runs`` (listed as Forgejo 15 does, see ``listed_runs``; a repository's
  optional ``checks`` is a number of check runs of pull requests around its pages run, each with a large event; its
  optional ``built`` is the revision of that pages run while the branch is already ahead of it; with ``breaks_off``
  the artifact's answer ends in the middle);
- a command line (``cli``) that behaves like ``forgejo admin user list|create|change-password|delete`` for
  the administrator session role, and ``rename`` to rename a repository the way the Forgejo web UI does
  (the old name stops answering; collaborators move with the repository).

All state is one JSON file, so the server, the command line and a test can share it. Run it as a script:

    fake_forgejo.py --state state.json init --repo owner/repo [--repo ...]
    fake_forgejo.py --state state.json serve --port 3300
    fake_forgejo.py --state state.json cli admin user list --admin
    fake_forgejo.py --state state.json rename owner/old owner/new
"""

import argparse
import base64
import contextlib
import hashlib
import http.server
import io
import itertools
import json
import re
import sys
import threading
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote_plus, urlsplit

BRANCH = "develop"


def load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def save(path: Path, state: dict[str, Any]) -> None:
    path.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")


def make_repo(name: str, run_id: int, revision: int = 1) -> dict[str, Any]:
    """A repository with one successful pages run on its develop branch."""
    return {
        "collaborators": [],
        "revision": revision,
        "run_id": run_id,
        "site": {"index.html": f"<html>{name} revision {revision}</html>"},
    }


def head_of(name: str, repo: dict[str, Any]) -> str:
    """A stable 40-hex head per repository content (not per name, so a rename keeps the head)."""
    return hashlib.sha1(f"{repo['run_id']}:{repo['revision']}".encode()).hexdigest()


# The filters of Forgejo's list of runs, and the field of a run that each one compares.
RUN_FILTERS = {
    "workflow_id": "workflow_id",
    "event": "event",
    "status": "status",
    "ref": "ref",
    "head_sha": "commit_sha",
}


def listed_runs(
    runs: list[dict[str, Any]],
    path: str,
    ignores: tuple[str, ...] = (),
    oldest_first: bool = False,
) -> dict[str, Any]:
    """The answer of Forgejo 15 to .../actions/runs, as measured on 15.0.12.

    The newest run comes first. Without "page" every run is listed, whatever "limit" says; a page holds 30 runs
    unless "limit" asks for another number, and never more than 50. "ref" takes the full name only. A parameter
    the server does not know (here also: `ignores`) changes nothing.
    """
    query = parse_qsl(urlsplit(path).query)
    asked = {key: value for key, value in query if key not in ignores}
    found = [
        run
        for run in sorted(
            runs, key=lambda run: run["index_in_repo"], reverse=not oldest_first
        )
        if all(
            ({"ref": "refs/heads/" + run["prettyref"]} | run)[field] == asked[name]
            for name, field in RUN_FILTERS.items()
            if name in asked
        )
    ]
    total = len(found)
    if "page" in asked:
        size = min(int(asked.get("limit", 30)), 50)
        start = (int(asked["page"]) - 1) * size
        found = found[start : start + size]
    return {
        "workflow_runs": [
            {key: value for key, value in run.items() if key != "ref"} for run in found
        ],
        "total_count": total,
    }


def runs_of(repo: dict[str, Any], head: str) -> list[dict[str, Any]]:
    """The successful pages run of a revision, and `checks` runs of pull requests, half of them newer."""
    index = repo["run_id"] - 900
    pages = {
        "id": repo["run_id"],
        "index_in_repo": index,
        "workflow_id": "pages.yml",
        "event": "push",
        "prettyref": BRANCH,
        "commit_sha": head,
        "status": "success",
    }
    checks = repo.get("checks", 0)
    first = max(1, index - checks // 2)
    return [pages] + [
        pages
        | {
            "id": 500000 + number,
            "index_in_repo": number,
            "workflow_id": "native-quality.yml",
            "event": "pull_request",
            "prettyref": "#3",
            "ref": "refs/pull/3/head",
            "event_payload": "x" * (128 * 1024),
        }
        for number in range(first, first + checks + 1)
        if number != index
    ]


def artifact(repo: dict[str, Any]) -> bytes:
    """The Forgejo pages artifact: an outer zip that holds site.zip."""
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as archive:
        for path, content in sorted(repo["site"].items()):
            archive.writestr(path, content)
    outer = io.BytesIO()
    with zipfile.ZipFile(outer, "w") as archive:
        archive.writestr("site.zip", inner.getvalue())
    return outer.getvalue()


def new_state(
    repositories: list[str], admin: str = "fake-admin", password: str = "fake-pass"
) -> dict[str, Any]:
    return {
        "users": {admin: {"password": password, "admin": True, "restricted": False}},
        "repos": {
            name: make_repo(name, 1000 + number)
            for number, name in enumerate(repositories)
        },
        "log": [],
    }


def rename(state: dict[str, Any], old: str, new: str) -> None:
    """Rename a repository: same id, runs and collaborators, and the old name answers 404 afterwards."""
    if old not in state["repos"] or new in state["repos"]:
        raise SystemExit("rename: unknown source or existing target")
    state["repos"][new] = state["repos"].pop(old)
    state["log"].append(f"rename {old} {new}")


def cli(state: dict[str, Any], argv: list[str]) -> str:
    """The administrator CLI subset: --version, admin user list/create/change-password/delete."""
    if argv == ["--version"]:
        return "Forgejo version 15.0.0-fake\n"
    if argv[:2] != ["admin", "user"] or len(argv) < 3:
        raise SystemExit("fake forgejo: unsupported command")
    action, rest = argv[2], argv[3:]
    pairs = dict(itertools.pairwise(rest))
    users = state["users"]
    if action == "list":
        rows = ["ID Username Email IsActive IsAdmin 2FA"]
        for number, (login, user) in enumerate(sorted(users.items()), start=1):
            if "--admin" in rest and not user["admin"]:
                continue
            rows.append(
                f"{number} {login} {login}@fake.invalid true {str(user['admin']).lower()} false"
            )
        return "\n".join(rows) + "\n"
    name = pairs.get("--username", "")
    if action == "create":
        if name in users:
            raise SystemExit("fake forgejo: user already exists")
        users[name] = {
            "password": pairs["--password"],
            "admin": "--admin" in rest,
            "restricted": False,
        }
    elif action == "change-password":
        if name not in users:
            raise SystemExit("fake forgejo: unknown user")
        users[name]["password"] = pairs["--password"]
    elif action == "delete":
        users.pop(name, None)
    else:
        raise SystemExit("fake forgejo: unsupported admin user action")
    return ""


class Handler(http.server.BaseHTTPRequestHandler):
    """One request per connection; state is read and written through the shared file."""

    protocol_version = "HTTP/1.0"
    state_path: Path
    lock = threading.Lock()

    def log_message(self, *args: Any) -> None:
        return

    # -- helpers -----------------------------------------------------------------------------------
    def send(
        self,
        status: int,
        body: bytes = b"",
        ctype: str = "application/json",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def json(self, status: int, payload: Any) -> None:
        self.send(status, json.dumps(payload).encode())

    def body(self) -> bytes:
        return self.rfile.read(int(self.headers.get("Content-Length", "0") or 0))

    @staticmethod
    def cookie(state: dict[str, Any], value: str) -> str:
        marks = "; Path=/; HttpOnly; SameSite=Lax"
        return value + marks + ("; Secure" if state.get("secure_cookies") else "")

    def caller(self, state: dict[str, Any]) -> str | None:
        """The signed-in user, from basic authorization or the web session cookie."""
        header = self.headers.get("Authorization", "")
        if header.startswith("Basic "):
            login, _, password = base64.b64decode(header[6:]).decode().partition(":")
            user = state["users"].get(login)
            return login if user and user["password"] == password else None
        match = re.search(r"(?:^|; )session=([^;]+)", self.headers.get("Cookie", ""))
        if match and match[1] in state["users"]:
            return match[1]
        return None

    @staticmethod
    def level(
        state: dict[str, Any], login: str, repo: dict[str, Any]
    ) -> dict[str, bool] | None:
        user = state["users"][login]
        if user["admin"]:
            return {"pull": True, "push": True, "admin": True}
        if login in repo["collaborators"]:
            return {"pull": True, "push": False, "admin": False}
        return None

    # -- routes ------------------------------------------------------------------------------------
    def do_GET(self) -> None:
        with self.lock:
            state = load(self.state_path)
            path = self.path.split("?", 1)[0]
            if path == "/api/healthz":
                return self.json(200, {"status": "pass"})
            if path == "/user/login":
                return self.send(
                    200,
                    b"<html>login</html>",
                    "text/html",
                    {"Set-Cookie": self.cookie(state, "_csrf=fake-csrf")},
                )
            login = self.caller(state)
            if path.startswith("/api/v1/"):
                return self.api_get(state, login, path[len("/api/v1/") :])
            match = re.fullmatch(
                r"/([^/]+)/([^/]+)/actions/runs/(\d+)/artifacts/pages", path
            )
            if match:
                return self.web_artifact(state, login, match)
            match = re.fullmatch(r"/([^/]+)/([^/]+)/releases/download/([^/]+)/([^/]+)", path)
            if match:
                return self.web_release_asset(state, login, match)
            return self.send(404)

    def web_release_asset(
        self, state: dict[str, Any], login: str | None, match: "re.Match[str]"
    ) -> None:
        repo = state["repos"].get(f"{match[1]}/{match[2]}")
        if repo is None or login is None or self.level(state, login, repo) is None:
            return self.send(404)
        for release in repo.get("releases", []):
            if release["tag_name"] == unquote_plus(match[3]):
                content = release["assets"].get(unquote_plus(match[4]))
                if content is not None:
                    return self.send(200, base64.b64decode(content), "application/octet-stream")
        return self.send(404)

    def web_artifact(
        self, state: dict[str, Any], login: str | None, match: "re.Match[str]"
    ) -> None:
        repo = state["repos"].get(f"{match[1]}/{match[2]}")
        if repo is None or login is None or self.level(state, login, repo) is None:
            return self.send(404)
        if int(match[3]) != repo["run_id"]:
            return self.send(404)
        if repo.get("breaks_off"):  # stopped in the middle of an answer in pieces
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self.wfile.write(b"ff\r\nonly the beginning")
            return None
        return self.send(200, artifact(repo), "application/zip")

    def api_get(  # noqa: PLR0911
        self, state: dict[str, Any], login: str | None, route: str
    ) -> None:
        if login is None:
            return self.json(401, {"message": "unauthorized"})
        user = state["users"][login]
        if route == "user":
            return self.json(
                200,
                {
                    "login": login,
                    "is_admin": user["admin"],
                    "restricted": user["restricted"],
                },
            )
        match = re.fullmatch(r"users/([^/]+)", route)
        if match:
            known = match[1] in state["users"]
            return self.json(
                200 if known else 404, {"login": match[1]} if known else {}
            )
        match = re.fullmatch(
            r"repos/([^/]+/[^/]+)(?:/(branches/[^/]+|actions/runs|releases/latest))?", route
        )
        if not match:
            return self.json(404, {})
        name, tail = match[1], match[2]
        repo = state["repos"].get(name)
        permissions = self.level(state, login, repo) if repo else None
        if repo is None or permissions is None:
            return self.json(404, {})
        head = head_of(name, repo)
        if tail is None:
            return self.json(200, {"full_name": name, "permissions": permissions})
        if tail == "releases/latest":
            published = [
                r for r in repo.get("releases", []) if not r.get("draft") and not r.get("prerelease")
            ]
            if not published:
                return self.json(404, {"message": "not found"})
            latest = published[-1]
            return self.json(
                200,
                {
                    "tag_name": latest["tag_name"],
                    "draft": False,
                    "prerelease": False,
                    "assets": [{"name": name} for name in sorted(latest["assets"])],
                },
            )
        if tail.startswith("branches/"):
            if tail != f"branches/{BRANCH}":
                return self.json(404, {})
            return self.json(200, {"commit": {"id": head}})
        with contextlib.suppress(ConnectionError):  # a program stops reading at its limit
            built = head_of(name, repo | {"revision": repo.get("built", repo["revision"])})
            self.json(200, listed_runs(runs_of(repo, built), self.path))

    def do_POST(self) -> None:
        with self.lock:
            state = load(self.state_path)
            path = self.path.split("?", 1)[0]
            data = self.body()
            if path == "/user/login":
                fields = dict(
                    pair.split("=", 1)
                    for pair in data.decode().split("&")
                    if "=" in pair
                )
                name, password = unquote_plus(
                    fields.get("user_name", "")
                ), unquote_plus(fields.get("password", ""))
                user = state["users"].get(name)
                if not user or user["password"] != password:
                    return self.send(200, b"<html>invalid</html>", "text/html")
                return self.send(
                    303,
                    b"",
                    "text/html",
                    {
                        "Set-Cookie": self.cookie(state, f"session={name}"),
                        "Location": "/",
                    },
                )
            login = self.caller(state)
            if (
                path == "/api/v1/admin/users"
                and login
                and state["users"][login]["admin"]
            ):
                payload = json.loads(data)
                if payload["username"] in state["users"]:
                    return self.json(422, {})
                state["users"][payload["username"]] = {
                    "password": payload["password"],
                    "admin": bool(payload.get("admin")),
                    "restricted": bool(payload.get("restricted")),
                }
                save(self.state_path, state)
                return self.json(201, {"login": payload["username"]})
            return self.send(404)

    def do_PUT(self) -> None:
        with self.lock:
            state = load(self.state_path)
            login = self.caller(state)
            self.body()
            match = re.fullmatch(
                r"/api/v1/repos/([^/]+/[^/]+)/collaborators/([^/]+)",
                self.path.split("?", 1)[0],
            )
            if (
                match
                and login
                and state["users"][login]["admin"]
                and match[1] in state["repos"]
            ):
                collaborators = state["repos"][match[1]]["collaborators"]
                if match[2] not in collaborators:
                    collaborators.append(match[2])
                save(self.state_path, state)
                return self.send(204)
            return self.send(404)


class FakeForgejo:
    """The server on a loopback port, for tests: ``with FakeForgejo(state_path) as fake: fake.port``."""

    def __init__(self, state_path: Path, port: int = 0) -> None:
        handler = type(
            "BoundHandler",
            (Handler,),
            {"state_path": state_path, "lock": threading.Lock()},
        )
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "FakeForgejo":
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--state", type=Path, required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init")
    init.add_argument("--repo", action="append", default=[])
    serve = sub.add_parser("serve")
    serve.add_argument("--port", type=int, required=True)
    mv = sub.add_parser("rename")
    mv.add_argument("old")
    mv.add_argument("new")
    if len(argv) > 2 and argv[0] == "--state" and argv[2] == "cli":
        # The administrator CLI takes its own options (--version, --admin ...): parse nothing here.
        state_path = Path(argv[1])
        state = load(state_path)
        sys.stdout.write(cli(state, argv[3:]))
        save(state_path, state)
        return 0
    args = parser.parse_args(argv)
    if args.command == "init":
        save(args.state, new_state(args.repo))
    elif args.command == "serve":
        Handler.state_path = args.state
        http.server.ThreadingHTTPServer(
            ("127.0.0.1", args.port), Handler
        ).serve_forever()
    elif args.command == "rename":
        state = load(args.state)
        rename(state, args.old, args.new)
        save(args.state, state)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
