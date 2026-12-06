# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Check managed preview containment and publication contracts."""

import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "application_preview",
    Path(__file__).resolve().parents[1]
    / "roles/application_preview/files/application_preview.py",
)
assert SPEC is not None and SPEC.loader is not None
PREVIEW = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PREVIEW)


class ApplicationPreviewTest(unittest.TestCase):
    def test_refuse_invalid_alias(self) -> None:
        for alias in ("../test", "foo/bar", "UPPER", "a;exec", ""):
            with self.assertRaises(ValueError):
                PREVIEW.alias_name(alias)

    def test_unit_binds_only_loopback(self) -> None:
        name = PREVIEW.alias_name("example")
        units = PREVIEW.unit_files(name, {"alias": "example", "relay_port": 18080})
        self.assertIn(
            "ListenStream=127.0.0.1:18080", units[PREVIEW.UNITS / (name + ".socket")]
        )
        self.assertIn(
            "NoNewPrivileges=true", units[PREVIEW.UNITS / (name + ".service")]
        )

    def test_refuse_unowned_network(self) -> None:
        with patch.object(
            PREVIEW, "inspect", return_value={"Internal": True, "Labels": {}}
        ):
            with self.assertRaises(ValueError):
                PREVIEW.network("cookscodeinc-preview-example")

    def test_atomic_state(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "current.json"
            PREVIEW.atomic(path, "old")
            PREVIEW.atomic(path, "current")
            self.assertEqual(path.read_text(), "current")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
