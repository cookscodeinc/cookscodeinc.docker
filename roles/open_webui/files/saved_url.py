# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Replace the one address that Open WebUI keeps in its database: saved_url.py DATABASE ADDRESS

Open WebUI's documentation changes a single stored setting with
  UPDATE config SET value = json('...') WHERE key = '...'
while it runs; it reads the row anew each time. This does that for the key webui.url and nothing else. Older versions
keep all settings in one document and read it at the start only: there the address is changed in the admin settings.
"""

import json
import sqlite3
import sys


def replace(database: str, address: str) -> None:
    connection = sqlite3.connect(f"file:{database}?mode=rw", uri=True, timeout=30)
    try:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(config)")}
        if not {"key", "value"} <= columns:
            raise ValueError(
                "this version keeps its settings in another form; set the address in its admin settings"
            )
        with connection:
            done = connection.execute(
                "UPDATE config SET value = json(?) WHERE key = 'webui.url'",
                (json.dumps(address),),
            ).rowcount
        if done != 1:
            raise ValueError("its database holds no address to replace")
    finally:
        connection.close()


if __name__ == "__main__":
    try:
        replace(*sys.argv[1:])
    except (ValueError, sqlite3.Error) as error:
        print(f"Open WebUI's stored address was not changed: {error}", file=sys.stderr)
        sys.exit(1)
