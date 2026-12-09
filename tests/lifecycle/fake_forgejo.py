#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""In-memory fake of the Forgejo 15 API parts used by the forgejo_* roles, for offline lifecycle tests.

Usage: fake_forgejo.py PORT_FILE   (serves on 127.0.0.1, writes the chosen port to PORT_FILE)

Models: users (admin, restricted, password), access tokens (scopes, repository limit; token management needs the
user's own basic auth, as in Forgejo), repositories (private, has_actions), organization teams, collaborators,
Actions secrets (values write-only), git smart-HTTP ref advertisement for ls-remote. POST /_cli runs the fake
Forgejo CLI (argv in JSON); GET /_state dumps the state without secrets or passwords.
"""

import base64
import json
import re
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

LOCK = threading.Lock()
STATE: dict[str, Any] = {
    "users": {},  # name -> {admin, restricted, password, email, prohibit_login}
    "orgs": ["example"],
    "repos": {},  # "owner/name" -> {private, has_actions}
    "collab": {},  # "owner/name" -> {user: permission}
    "teams": {},  # id -> {org, name, permission, members: [], repos: []}
    "tokens": {},  # user -> [{id, name, sha1, scopes, repos}]
    "secrets": {},  # "owner/name" -> {NAME: value}
    "redirects": {},  # "owner/old" -> "owner/new" after a rename (Forgejo redirects the previous name)
    "next_id": 1,
    "log": [],  # (method, path) of changing requests
}


def next_id() -> int:
    STATE["next_id"] += 1
    return STATE["next_id"]


def cli(argv: list[str]) -> tuple[int, str]:  # noqa: PLR0911, PLR0912 - one flat dispatcher
    """The subset of `forgejo` CLI calls used by forgejo_admin_session."""
    args, skip = [], False
    for a in argv:  # drop --config X / --work-path X wherever they are
        if skip:
            skip = False
        elif a in ("--config", "--work-path"):
            skip = True
        else:
            args.append(a)
    if args == ["--version"]:
        return 0, "forgejo version 15.0.12+gitea-1.22.0 (fake)\n"

    def opt(name: str) -> str:
        return args[args.index(name) + 1]

    users = STATE["users"]
    if args[:3] == ["admin", "user", "list"]:
        rows = ["ID   Username   Email   IsActive   IsAdmin   2FA"]
        for i, (name, u) in enumerate(sorted(users.items()), 1):
            if "--admin" in args and not u["admin"]:
                continue
            rows.append(f"{i}  {name}  {u['email']}  true  {str(u['admin']).lower()}  false")
        return 0, "\n".join(rows) + "\n"
    if args[:3] == ["admin", "user", "create"]:
        name = opt("--username")
        if name in users:
            return 1, "user already exists\n"
        users[name] = {
            "admin": "--admin" in args,
            "restricted": False,
            "password": opt("--password"),
            "email": opt("--email"),
            "prohibit_login": False,
        }
        return 0, f"New user '{name}' has been successfully created!\n"
    if args[:3] == ["admin", "user", "change-password"]:
        name = opt("--username")
        if name not in users:
            return 1, "user does not exist\n"
        users[name]["password"] = opt("--password")
        return 0, f"{name}'s password has been successfully updated!\n"
    if args[:3] == ["admin", "user", "delete"]:
        name = opt("--username")
        if name not in users:
            return 1, "user does not exist\n"
        delete_user(name)
        return 0, ""
    return 2, f"unsupported fake CLI call {args}\n"


def delete_user(name: str) -> None:
    STATE["users"].pop(name, None)
    STATE["tokens"].pop(name, None)
    for members in STATE["collab"].values():
        members.pop(name, None)
    for team in STATE["teams"].values():
        if name in team["members"]:
            team["members"].remove(name)


def permission(user: str, repo: str) -> str:
    u = STATE["users"].get(user)
    if u is None or repo not in STATE["repos"]:
        return "none"
    if u["admin"] or repo.split("/", 1)[0] == user:
        return "admin"
    perms = [STATE["collab"].get(repo, {}).get(user)]
    perms += [t["permission"] for t in STATE["teams"].values() if user in t["members"] and repo in t["repos"]]
    order = ["none", "read", "write", "admin"]
    return max((p for p in perms if p), key=order.index, default="none")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:
        pass

    def reply(self, status: int, body: Any = None, headers: dict[str, str] | None = None) -> None:
        data = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        self.send_response(status)
        for key, value in (headers or {"Content-Type": "application/json"}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def auth(self) -> tuple[str | None, dict | None, bool]:
        """(user, token or None, basic). Unknown credentials -> (None, None, False) and the caller answers 401."""
        header = self.headers.get("Authorization", "")
        if header.startswith("token "):
            sha = header[6:]
            for user, tokens in STATE["tokens"].items():
                for token in tokens:
                    if token["sha1"] == sha:
                        return user, token, False
            return None, None, False
        if header.startswith("Basic "):
            name, _, password = base64.b64decode(header[6:]).decode().partition(":")
            for user, tokens in STATE["tokens"].items():
                for token in tokens:
                    if token["sha1"] == password:
                        return user, token, False
            u = STATE["users"].get(name)
            if u and not u["prohibit_login"] and secrets.compare_digest(u["password"], password):
                return name, None, True
        return None, None, False

    def body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"{}")

    def handle_any(self, method: str) -> None:
        with LOCK:
            try:
                self.route(method)
            except Exception as error:  # a fake: report, never crash
                self.reply(500, {"message": repr(error)})

    def do_GET(self) -> None:
        self.handle_any("GET")

    def do_POST(self) -> None:
        self.handle_any("POST")

    def do_PUT(self) -> None:
        self.handle_any("PUT")

    def do_PATCH(self) -> None:
        self.handle_any("PATCH")

    def do_DELETE(self) -> None:
        self.handle_any("DELETE")

    def route(self, method: str) -> None:  # noqa: PLR0911, PLR0912, PLR0915 - one flat router
        url = urlparse(self.path)
        path = url.path
        if path == "/_cli" and method == "POST":
            code, out = cli(self.body()["argv"])
            return self.reply(200, {"rc": code, "out": out})
        if path == "/_state":
            view = {k: v for k, v in STATE.items() if k not in ("users", "tokens", "secrets")}
            view["users"] = {n: {k: v for k, v in u.items() if k != "password"} for n, u in STATE["users"].items()}
            view["tokens"] = {u: [t["name"] for t in ts] for u, ts in STATE["tokens"].items()}
            view["secrets"] = {r: sorted(s) for r, s in STATE["secrets"].items()}
            return self.reply(200, view)
        if path == "/_seed" and method == "POST":
            seed = self.body()
            STATE["users"].update(seed.get("users", {}))
            STATE["repos"].update(seed.get("repos", {}))
            for repo, members in seed.get("collab", {}).items():
                STATE["collab"].setdefault(repo, {}).update(members)
            return self.reply(200, {})
        if method != "GET":
            STATE["log"].append([method, path])

        if m := re.fullmatch(r"/([^/]+)/([^/]+)\.git/info/refs", path):
            user, token, _ = self.auth()
            repo = f"{m[1]}/{m[2]}"
            allowed = (
                user
                and permission(user, repo) != "none"
                and (token is None or (not token["repos"] or repo in token["repos"]))
            )
            if not allowed:
                return self.reply(401, b"", {"WWW-Authenticate": 'Basic realm="Gitea"'})
            ref = f"{'1' * 40} refs/heads/main\0multi_ack\n".encode()
            pkt = lambda b: f"{len(b) + 4:04x}".encode() + b  # noqa: E731
            data = pkt(b"# service=git-upload-pack\n") + b"0000" + pkt(ref) + b"0000"
            return self.reply(200, data, {"Content-Type": "application/x-git-upload-pack-advertisement"})

        if not path.startswith("/api/v1/"):
            return self.reply(404, {"message": "not found"})
        api = path[len("/api/v1") :]
        user, token, basic = self.auth()
        if user is None:
            return self.reply(401, {"message": "unauthorized"})
        me = STATE["users"][user]
        if token is not None:
            if method != "GET":
                return self.reply(403, {"message": "token scope does not allow writes"})
            if not api.startswith("/repos/") and api != "/user":
                return self.reply(403, {"message": "token scope"})
        is_admin = me["admin"] and token is None

        if api == "/user":
            return self.reply(200, {"login": user, "is_admin": me["admin"], "restricted": me["restricted"]})
        if api == "/user/repos":
            return self.reply(
                200,
                [{"full_name": r} for r in sorted(STATE["repos"]) if permission(user, r) != "none" and not me["admin"]],
            )
        if m := re.fullmatch(r"/users/([^/]+)", api):
            u = STATE["users"].get(m[1])
            if u is None or not is_admin:
                return self.reply(404, {"message": "user not found"})
            return self.reply(
                200,
                {
                    "login": m[1],
                    "is_admin": u["admin"],
                    "restricted": u["restricted"],
                    "prohibit_login": u["prohibit_login"],
                },
            )
        if m := re.fullmatch(r"/users/([^/]+)/tokens(?:/([^/]+))?", api):
            if not basic or user != m[1]:
                return self.reply(401, {"message": "basic auth of the user required"})
            tokens = STATE["tokens"].setdefault(user, [])
            if method == "GET" and not m[2]:
                return self.reply(200, [{"id": t["id"], "name": t["name"], "scopes": t["scopes"]} for t in tokens])
            if method == "POST" and not m[2]:
                data = self.body()
                if any(t["name"] == data["name"] for t in tokens):
                    return self.reply(400, {"message": "access token name has been used already"})
                repos = [f"{r['owner']}/{r['name']}" for r in data.get("repositories") or []]
                token = {
                    "id": next_id(),
                    "name": data["name"],
                    "sha1": secrets.token_hex(20),
                    "scopes": data.get("scopes", []),
                    "repos": repos,
                }
                tokens.append(token)
                return self.reply(201, {"id": token["id"], "name": token["name"], "sha1": token["sha1"]})
            if method == "DELETE" and m[2]:
                keep = [t for t in tokens if str(t["id"]) != m[2] and t["name"] != m[2]]
                found = len(keep) != len(tokens)
                STATE["tokens"][user] = keep
                return self.reply(204 if found else 404)
        if api == "/admin/users" and method == "POST":
            if not is_admin:
                return self.reply(403, {})
            data = self.body()
            if data["username"] in STATE["users"]:
                return self.reply(422, {"message": "user already exists"})
            STATE["users"][data["username"]] = {
                "admin": False,
                "restricted": bool(data.get("restricted")),
                "password": data["password"],
                "email": data["email"],
                "prohibit_login": False,
            }
            return self.reply(201, {"login": data["username"]})
        if m := re.fullmatch(r"/admin/users/([^/]+)", api):
            if not is_admin:
                return self.reply(403, {})
            u = STATE["users"].get(m[1])
            if u is None:
                return self.reply(404, {})
            if method == "PATCH":
                data = self.body()
                for key in ("admin", "restricted", "password", "prohibit_login"):
                    if key in data:
                        u[key] = data[key]
                return self.reply(200, {"login": m[1]})
            if method == "DELETE":
                delete_user(m[1])
                return self.reply(204)
        if m := re.fullmatch(r"/(?:orgs|admin/users)/([^/]+)/repos", api):
            if not is_admin:
                return self.reply(403, {})
            full = f"{m[1]}/{self.body()['name']}"
            STATE["repos"][full] = {"private": True, "has_actions": False}
            return self.reply(201, {"full_name": full})
        if m := re.fullmatch(r"/orgs/([^/]+)/teams", api):
            if method == "GET":
                return self.reply(
                    200, [{"id": int(i), "name": t["name"]} for i, t in STATE["teams"].items() if t["org"] == m[1]]
                )
            data = self.body()
            team_id = str(next_id())
            STATE["teams"][team_id] = {
                "org": m[1],
                "name": data["name"],
                "permission": data["permission"],
                "members": [],
                "repos": [],
            }
            return self.reply(201, {"id": int(team_id), "name": data["name"]})
        if m := re.fullmatch(r"/teams/([0-9]+)", api):
            return self.reply(204 if STATE["teams"].pop(m[1], None) else 404)
        if m := re.fullmatch(r"/teams/([0-9]+)/members/([^/]+)", api):
            team = STATE["teams"][m[1]]
            if method == "PUT":
                team["members"].append(m[2])
                return self.reply(204)
            return self.reply(200 if m[2] in team["members"] else 404, {"login": m[2]})
        if m := re.fullmatch(r"/teams/([0-9]+)/repos/([^/]+/[^/]+)", api):
            team = STATE["teams"][m[1]]
            if method == "PUT":
                team["repos"].append(m[2])
                return self.reply(204)
            return self.reply(200 if m[2] in team["repos"] else 404, {})
        if m := re.fullmatch(r"/repos/([^/]+/[^/]+)(/.*)?", api):
            repo, rest = m[1], m[2] or ""
            perm = permission(user, repo)
            if token is not None and token["repos"] and repo not in token["repos"]:
                perm = "none"
            if repo not in STATE["repos"] and repo in STATE["redirects"]:  # as in Forgejo, after a rename
                return self.reply(307, b"", {"Location": f"/api/v1/repos/{STATE['redirects'][repo]}{rest}"})
            if repo not in STATE["repos"] or perm == "none":
                return self.reply(404, {"message": "not found"})
            info = STATE["repos"][repo]
            info.setdefault("id", next_id())  # stable identity, kept across a rename (as in Forgejo)
            info.setdefault("default_delete_branch_after_merge", False)
            if rest == "" and method == "GET":
                return self.reply(200, {"full_name": repo, **info})
            if rest == "" and method == "PATCH":
                if perm != "admin":
                    return self.reply(403, {})
                data = self.body()
                if data.get("name") and data["name"] != repo.split("/", 1)[1]:
                    new = f"{repo.split('/', 1)[0]}/{data['name']}"
                    if new in STATE["repos"]:
                        return self.reply(422, {"message": "repository already exists"})
                    STATE["repos"][new] = STATE["repos"].pop(repo)
                    STATE["redirects"][repo] = new
                    repo = new
                info.update({k: v for k, v in data.items() if k in info and k != "id"})
                return self.reply(200, {"full_name": repo, **info})
            if rest == "/branches":
                return self.reply(200, [{"name": "main"}])
            if cm := re.fullmatch(r"/collaborators/([^/]+)/permission", rest):
                return self.reply(200, {"permission": permission(cm[1], repo)})
            if cm := re.fullmatch(r"/collaborators/([^/]+)", rest):
                if perm != "admin":
                    return self.reply(403, {})
                members = STATE["collab"].setdefault(repo, {})
                if method == "GET":
                    return self.reply(204 if cm[1] in members else 404)
                if method == "PUT":
                    members[cm[1]] = self.body().get("permission", "write")
                    return self.reply(204)
                if method == "DELETE":
                    return self.reply(204 if members.pop(cm[1], None) else 404)
            if rest == "/actions/secrets" and is_admin:
                return self.reply(200, [{"name": n} for n in sorted(STATE["secrets"].get(repo, {}))])
            if sm := re.fullmatch(r"/actions/secrets/([A-Za-z0-9_]+)", rest):
                if not is_admin:
                    return self.reply(403, {})
                store = STATE["secrets"].setdefault(repo, {})
                name = sm[1].upper()
                if method == "PUT":
                    existed = name in store
                    store[name] = self.body()["data"]
                    return self.reply(204 if existed else 201)
                if method == "DELETE":
                    return self.reply(204 if store.pop(name, None) is not None else 404)
        return self.reply(404, {"message": f"fake: no route for {method} {api}"})


def main(port_file: str) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    with open(port_file, "w", encoding="utf-8") as handle:
        handle.write(str(server.server_address[1]))
    server.serve_forever()


if __name__ == "__main__":
    main(sys.argv[1])
