# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Enroll a restricted Forgejo account for local artifact downloads.

Used by the static preview (the defaults) and by the local Flatpak mirror, which passes its own ``credential``
(password file) and ``group`` (the system group that may read it).
"""

import json
import os
import pwd
import runpy
import secrets
import stat
import sys
from pathlib import Path
from typing import Any


def enroll(config: dict[str, Any]) -> bool:
    helper = runpy.run_path(str(Path(__file__).with_name("forgejo_client.py")))
    client = helper["Client"]
    username = helper["validate_name"](config["username"])
    admin = client.basic(
        config["port"], config["admin_username"], config["admin_password"]
    )
    _, identity = admin.request("GET", "/api/v1/user", {200})
    if identity["is_admin"] is not True:
        raise ValueError("Expected administrator")
    path = Path(config.get("credential", "/etc/cookscodeinc-forgejo-pages/password"))
    group = config.get("group", "forgejo-pages")
    changed = False
    status, _ = admin.request("GET", f"/api/v1/users/{username}", {200, 404})
    if path.exists():
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) != 0o640
        ):
            raise ValueError("Unexpected preview credential permissions")
        if status == 404:
            raise ValueError("Missing preview identity; recovery required")
        password = path.read_text().strip()
    else:
        if status != 404:
            raise ValueError("Existing preview identity requires recovery")
        password = secrets.token_urlsafe(48)
        admin.request(
            "POST",
            "/api/v1/admin/users",
            {201},
            {
                "username": username,
                "email": config["email"],
                "password": password,
                "source_id": 0,
                "login_name": username,
                "admin": False,
                "restricted": True,
                "must_change_password": False,
                "visibility": "private",
            },
        )
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(password)
            os.fchown(stream.fileno(), 0, pwd.getpwnam(group).pw_gid)
            os.fchmod(stream.fileno(), 0o640)
        changed = True
    reader = client.basic(config["port"], username, password)
    _, current = reader.request("GET", "/api/v1/user", {200})
    if current["login"] != username or current["is_admin"] or not current["restricted"]:
        raise ValueError("Preview identity is not restricted")
    for site in config["sites"]:
        owner, repo = map(helper["validate_name"], site["repository"].split("/"))
        root = f"/api/v1/repos/{owner}/{repo}"
        _, existing = admin.request("GET", root, {200})
        if existing["full_name"].lower() != site["repository"].lower():
            raise ValueError("Unexpected repository")
        status, current = reader.request("GET", root, {200, 403, 404})
        if status == 200 and (
            current["permissions"]["push"] or current["permissions"]["admin"]
        ):
            raise ValueError("Refusing unexpected write privilege")
        if status != 200:
            admin.request(
                "PUT",
                root + "/collaborators/" + username,
                {204},
                {"permission": "read"},
            )
            changed = True
        _, current = reader.request("GET", root, {200})
        permissions = current["permissions"]
        if not permissions["pull"] or permissions["push"] or permissions["admin"]:
            raise ValueError("Preview account permission mismatch")
    return changed


if __name__ == "__main__":
    print(json.dumps({"changed": enroll(json.load(sys.stdin))}))
