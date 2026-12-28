# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keep read-only package accounts for clients of Forgejo's registry (entry point package_reader).

Reads one JSON object on stdin:
  {"port": 3300, "admin_username": ..., "admin_password": ..., "team": "mirror-readers",
   "prefix": "pkg-", "email_domain": "localhost.invalid", "credential_dir": "/etc/...",
   "reserved_usernames": ["forgejo-mirror"],
   "readers": [{"name": "test-vm", "owners": ["org"], "repositories": ["org/app"], "state": "present"}]}

For each reader with state present: a restricted account of its own, <prefix><name> (password in the root-only file
<credential_dir>/<name>/password on this host; the folder <credential_dir>/<name> must exist), that is a member of the read-only packages team in exactly the listed owner organizations; membership of that team
in any other organization is removed. The account must then be able to list the packages of every listed owner.
One account per client, so one client's access can be withdrawn or replaced without touching the others or the
mirror's own reader. A reader may also read the code of exactly the listed repositories (as a read collaborator, the way
ci_read_credentials does it); every other repository is taken from it. State absent deletes the account and its credential
file.
Prints {"changed": bool, "readers": [{"name", "username", "owners", "repositories", "state", "changed"}]}; never prints a
password.
"""

import json
import re
import runpy
import stat
import sys
from pathlib import Path
from typing import Any

# The account enrolment, the read-only team and the API client are the file mirror's.
FILE_MIRROR = runpy.run_path(str(Path(__file__).with_name("file_mirror.py")))
Api = FILE_MIRROR["Api"]
ApiError = FILE_MIRROR["ApiError"]
require = FILE_MIRROR["require"]
validate_name = FILE_MIRROR["validate_name"]
enroll_reader = FILE_MIRROR["enroll_reader"]
grant_packages = FILE_MIRROR["grant_packages"]

KNOWN = {"name", "owners", "repositories", "state"}
PAGE = 50
DOMAIN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")


def check_reader(reader: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    require(isinstance(reader, dict), "Each reader must be a mapping")
    unknown = set(reader) - KNOWN
    require(not unknown, f"Unknown reader settings {sorted(unknown)}")
    name = validate_name(reader.get("name"), "reader name")
    username = validate_name(f"{config['prefix']}{name}", f"{name}: account name")
    require(len(username) <= 40, f"{name}: the account name {username} is longer than 40 characters")
    state = str(reader.get("state", "present"))
    require(state in ("present", "absent"), f"{name}: state must be present or absent")
    domain = str(config["email_domain"])
    require(DOMAIN.fullmatch(domain) is not None, "Invalid email domain")
    folder = Path(str(config["credential_dir"]))
    require(folder.is_absolute(), "The credential folder must be an absolute path")
    owners = reader.get("owners", [])
    require(isinstance(owners, list), f"{name}: owners must be a list")
    owners = [validate_name(owner, f"{name}: owner") for owner in owners]
    require(len(owners) == len({owner.lower() for owner in owners}), f"{name}: an owner is listed twice")
    require(state == "absent" or bool(owners), f"{name}: list at least one owner organization")
    repositories = reader.get("repositories", [])
    require(isinstance(repositories, list), f"{name}: repositories must be a list")
    for repository in repositories:
        parts = str(repository).split("/")
        require(len(parts) == 2, f"{name}: a repository is written OWNER/NAME, not {repository!r}")
        for part in parts:
            validate_name(part, f"{name}: repository")
    require(
        len(repositories) == len({repository.lower() for repository in repositories}),
        f"{name}: a repository is listed twice",
    )
    return {
        "name": name,
        "username": username,
        "email": f"{username}@{domain}",
        "credential": str(folder / name / "password"),
        "owners": owners,
        "repositories": repositories,
        "state": state,
    }


def organizations(admin: Any) -> list[str]:
    """Every organization on the server (administrator list, paged)."""
    names: list[str] = []
    page = 1
    while True:
        _, items = admin.json("GET", f"/api/v1/admin/orgs?limit={PAGE}&page={page}", {200})
        names.extend(str(item.get("username") or item.get("name")) for item in items or [])
        if len(items or []) < PAGE:
            return names
        page += 1
        require(page <= 200, "Too many organizations to check")


def withdraw(admin: Any, owner: str, team_name: str, username: str) -> bool:
    """Take the reader out of the read-only team of one organization; True when it was a member."""
    _, teams = admin.json("GET", f"/api/v1/orgs/{owner}/teams?limit=50", {200})
    team = next((item for item in teams or [] if item.get("name") == team_name), None)
    if team is None:
        return False
    status, _ = admin.json("GET", f"/api/v1/teams/{team['id']}/members/{username}", {200, 404})
    if status == 404:
        return False
    admin.json("DELETE", f"/api/v1/teams/{team['id']}/members/{username}", {204})
    return True


def remove(admin: Any, reader: dict[str, Any]) -> bool:
    """Delete the account and its credential file; True when either existed."""
    path = Path(reader["credential"])
    status, found = admin.json("GET", f"/api/v1/users/{reader['username']}", {200, 404})
    changed = False
    if status == 200:
        require(
            not found.get("is_admin") and found.get("restricted") is not False,
            f"{reader['username']} is not a restricted reader account; not deleted",
        )
        admin.json("DELETE", f"/api/v1/admin/users/{reader['username']}?purge=true", {204})
        changed = True
    if path.is_symlink() or path.exists():
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode), f"{path} is not a regular file; not removed")
        path.unlink()
        changed = True
    return changed


def keep_repositories(admin: Any, client: Any, reader: dict[str, Any]) -> bool:
    """Let the account read the code of exactly the listed repositories, and prove it."""
    changed = False
    username = reader["username"]
    for repository in reader["repositories"]:
        path = f"/api/v1/repos/{repository}/collaborators/{username}"
        status, found = admin.json("GET", f"{path}/permission", {200, 403, 404})
        if status != 200 or (found or {}).get("permission") != "read":
            admin.json("PUT", path, {204}, {"permission": "read"})
            changed = True
    listed = {repository.lower() for repository in reader["repositories"]}
    page = 1
    seen: list[str] = []
    while True:
        _, items = client.json("GET", f"/api/v1/user/repos?limit={PAGE}&page={page}", {200})
        seen.extend(str(item["full_name"]) for item in items or [])
        if len(items or []) < PAGE:
            break
        page += 1
        require(page <= 200, "Too many repositories to check")
    for repository in seen:
        path = f"/api/v1/repos/{repository}/collaborators/{username}"
        # The packages team can show a repository without its code; only a collaborator is taken away here.
        if repository.lower() not in listed and admin.json("GET", path, {204, 404})[0] == 204:
            admin.json("DELETE", path, {204})
            changed = True
    for repository in reader["repositories"]:
        try:
            client.json("GET", f"/api/v1/repos/{repository}/branches?limit=1", {200})
        except ApiError as error:
            raise ApiError(f"{reader['name']}: the account cannot read the code of {repository} ({error})") from error
    return changed


def keep(admin: Any, port: int, team: str, reader: dict[str, Any], every_owner: list[str]) -> bool:
    """Create or verify the account, give it exactly the listed owners, and prove it can read them."""
    password, changed = enroll_reader(admin, port, reader)
    listed = {owner.lower() for owner in reader["owners"]}
    for owner in reader["owners"]:
        changed |= grant_packages(admin, owner, team, reader["username"])
    for owner in every_owner:
        if owner.lower() not in listed:
            changed |= withdraw(admin, owner, team, reader["username"])
    client = Api(port, reader["username"], password)
    for owner in reader["owners"]:
        try:
            client.json("GET", f"/api/v1/packages/{owner}?limit=1", {200})
        except ApiError as error:
            raise ApiError(f"{reader['name']}: the account cannot read the packages of {owner} ({error})") from error
    return changed | keep_repositories(admin, client, reader)


def run(config: dict[str, Any]) -> dict[str, Any]:
    port = int(config["port"])
    admin = Api(port, config["admin_username"], config["admin_password"])
    _, me = admin.json("GET", "/api/v1/user", {200})
    require(me.get("is_admin") is True, "The Forgejo account given is not an administrator")
    team = validate_name(config["team"], "reader team")
    readers = [check_reader(reader, config) for reader in config["readers"]]
    for key in ("name", "username"):
        values = [reader[key].lower() for reader in readers]
        require(len(values) == len(set(values)), f"Two readers share one {key}")
    reserved = {str(name).lower() for name in config.get("reserved_usernames", [])}
    reserved.add(str(config["admin_username"]).lower())
    for reader in readers:
        require(
            reader["username"].lower() not in reserved,
            f"{reader['name']}: {reader['username']} is another account's name",
        )
    every_owner = organizations(admin) if any(r["state"] == "present" for r in readers) else []
    results = []
    for reader in readers:
        if reader["state"] == "absent":
            changed = remove(admin, reader)
        else:
            changed = keep(admin, port, team, reader, every_owner)
        results.append(
            {
                "name": reader["name"],
                "username": reader["username"],
                "owners": reader["owners"],
                "repositories": reader["repositories"],
                "state": reader["state"],
                "changed": changed,
            }
        )
    return {"changed": any(item["changed"] for item in results), "readers": results}


def main() -> int:
    try:
        print(json.dumps(run(json.load(sys.stdin))))
    except (ValueError, KeyError, OSError) as error:
        print(json.dumps({"failed": True, "msg": str(error)}))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
