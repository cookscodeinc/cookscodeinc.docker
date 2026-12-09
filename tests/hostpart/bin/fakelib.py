# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared state of the fake libvirt host (virsh, nft, ss, sysctl, systemctl): one JSON file in $FAKE_STATE."""

import json
import os
import sys

PATH = os.path.join(os.environ["FAKE_STATE"], "state.json")


def load():
    with open(PATH, encoding="utf-8") as handle:
        return json.load(handle)


def save(state):
    with open(PATH, "w", encoding="utf-8") as handle:
        json.dump(state, handle, indent=1, sort_keys=True)


def fail(message, code=1):
    print(message, file=sys.stderr)
    sys.exit(code)
