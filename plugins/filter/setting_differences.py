# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Name the settings in which two YAML settings texts differ. Names only: a value never leaves this filter."""

from collections.abc import Mapping
from typing import Any

import yaml


def _walk(wanted: Any, found: Any, path: str) -> list[str]:
    if isinstance(wanted, Mapping) and isinstance(found, Mapping):
        lines: list[str] = []
        for key in sorted({*wanted, *found}, key=str):
            name = f"{path}.{key}" if path else str(key)
            if key not in found:
                lines.append(f"{name}: only in the role's settings")
            elif key not in wanted:
                lines.append(f"{name}: only in the file")
            else:
                lines += _walk(wanted[key], found[key], name)
        return lines
    return [] if wanted == found else [f"{path}: different"]


def setting_differences(wanted: str, found: str) -> list[str]:
    """Compare the role's rendering with the file on the machine, as settings: comments and order do not count."""
    try:
        current = yaml.safe_load(str(found))
    except yaml.YAMLError:
        current = None
    if not isinstance(current, Mapping):
        return ["the whole file: it cannot be read as YAML settings"]
    return _walk(yaml.safe_load(str(wanted)), current, "")


class FilterModule:
    """Filters of cookscodeinc.docker for settings files."""

    def filters(self) -> dict[str, Any]:
        return {"setting_differences": setting_differences}
