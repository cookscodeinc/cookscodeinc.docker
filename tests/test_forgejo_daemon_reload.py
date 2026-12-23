# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every role in the collection reloads systemd only when a unit file changed.

On the Forgejo host a daemon-reload stalled PID 1 for about 45 s; D-Bus dropped its connection, systemd lost
track of logind and stopped it, and the owner's desktop session ended (manual run, 2026-12-08). A run that
changes no unit must therefore never reload systemd: every daemon_reload in a task is either templated on a
registered change, or the task runs only `when:` something changed. Handlers run only on a change.
"""

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLES = ROOT / "roles"


def tasks_in(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for task in items or []:
        found.append(task)
        for key in ("block", "rescue", "always"):
            found += tasks_in(task.get(key, []))
    return found


def test_no_unconditional_daemon_reload() -> None:
    offenders = []
    for path in sorted(ROLES.glob("*/tasks/**/*.yml")):
        for task in tasks_in(yaml.safe_load(path.read_text(encoding="utf-8")) or []):
            if not isinstance(task, dict):
                continue
            module = task.get("ansible.builtin.systemd_service") or task.get("ansible.builtin.systemd")
            if not isinstance(module, dict) or "daemon_reload" not in module:
                continue
            reload = module["daemon_reload"]
            if reload is True and not task.get("when"):
                offenders.append(f"{path.relative_to(ROOT)}: {task.get('name')}")
            elif isinstance(reload, str):
                assert "changed" in reload, f"{path.relative_to(ROOT)}: {task.get('name')}: {reload}"
    assert not offenders, "daemon_reload without a change condition: " + "; ".join(offenders)
