# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apply settings to existing Forgejo organizations (entry point organizations).

Reads one JSON object on stdin:
  {"port": 3300, "admin_username": ..., "admin_password": ...,
   "organizations": [{"name": "example", "visibility": "public", "full_name": ..., "description": ...,
                      "website": ...}]}
Only the keys given for an organization are managed. An organization that does not exist is an error: this never
creates, renames or deletes one. Prints {"changed": bool, "organizations": [{"name", "changed", "fields"}]}.
"""

import json
import runpy
import sys
from pathlib import Path
from typing import Any

API = runpy.run_path(str(Path(__file__).with_name("forgejo_api.py")))
Api = API["Api"]
require = API["require"]
validate_name = API["validate_name"]

VISIBILITY = {"public", "limited", "private"}
FIELDS = ("visibility", "full_name", "description", "website")


def apply(config: dict[str, Any]) -> dict[str, Any]:
    admin = Api(int(config["port"]), config["admin_username"], config["admin_password"])
    _, me = admin.json("GET", "/api/v1/user", {200})
    require(
        me.get("is_admin") is True, "The Forgejo account given is not an administrator"
    )
    results = []
    names = [org.get("name") for org in config["organizations"]]
    require(len(names) == len(set(names)), "An organization is listed twice")
    for org in config["organizations"]:
        name = validate_name(org.get("name"), "organization")
        unknown = set(org) - {"name", *FIELDS}
        require(not unknown, f"{name}: unknown settings {sorted(unknown)}")
        if "visibility" in org:
            require(
                org["visibility"] in VISIBILITY,
                f"{name}: visibility must be public, limited or private",
            )
        for field in ("full_name", "description", "website"):
            if field in org:
                require(
                    isinstance(org[field], str) and len(org[field]) <= 255,
                    f"{name}: invalid {field}",
                )
        status, current = admin.json("GET", f"/api/v1/orgs/{name}", {200, 404})
        require(
            status == 200,
            f"{name}: the organization does not exist (this entry point never creates one)",
        )
        wanted = {field: org[field] for field in FIELDS if field in org}
        differ = {
            field: value
            for field, value in wanted.items()
            if current.get(field) != value
        }
        if differ:
            _, updated = admin.json("PATCH", f"/api/v1/orgs/{name}", {200}, differ)
            for field, value in differ.items():
                require(
                    updated.get(field) == value, f"{name}: {field} did not take effect"
                )
        results.append(
            {"name": name, "changed": bool(differ), "fields": sorted(differ)}
        )
    return {
        "changed": any(result["changed"] for result in results),
        "organizations": results,
    }


def main() -> int:
    try:
        print(json.dumps(apply(json.load(sys.stdin))))
    except (ValueError, KeyError, OSError) as error:
        print(json.dumps({"failed": True, "msg": str(error)}))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
