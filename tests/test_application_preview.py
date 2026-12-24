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


CONFIG: dict = {
    "alias": "example",
    "image": "sha256:" + "1" * 64,
    "revision": "a" * 40,
    "port": 4003,
    "relay_port": 18081,
    "path": "/",
    "status": 200,
    "args": [],
}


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

    def test_refuse_unsafe_tmpfs_paths(self) -> None:
        for tmpfs in (
            ["/"],
            ["data"],
            ["/data:rw,exec"],
            ["/../etc"],
            "/data",
            ["/a"] * 5,
        ):
            with self.assertRaises(ValueError):
                PREVIEW.validate_config(dict(CONFIG, tmpfs=tmpfs))

    def test_tmpfs_is_private_to_the_unprivileged_user(self) -> None:
        calls = []

        def docker(*args: str, check: bool = True) -> None:
            calls.append(args)

        with (
            patch.object(PREVIEW, "container", return_value=None),
            patch.object(PREVIEW, "docker", side_effect=docker),
        ):
            PREVIEW.launch(dict(CONFIG, tmpfs=["/data"]), "candidate", "net")
            PREVIEW.launch(CONFIG, "candidate", "net")
        with_tmpfs, without = calls
        index = with_tmpfs.index("--tmpfs")
        self.assertEqual(with_tmpfs[index + 1], "/data:" + PREVIEW.TMPFS_OPTIONS)
        self.assertIn("uid=65534", PREVIEW.TMPFS_OPTIONS)
        self.assertIn("mode=0700", PREVIEW.TMPFS_OPTIONS)
        self.assertIn("noexec", PREVIEW.TMPFS_OPTIONS)
        self.assertIn("--read-only", with_tmpfs)
        self.assertNotIn("--tmpfs", without)


if __name__ == "__main__":
    unittest.main()
