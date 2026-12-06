# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Local static artifact validation."""

import importlib.util
import io
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "pages_publish", ROOT / "roles/forgejo/files/pages_publish.py"
)
assert SPEC is not None and SPEC.loader is not None
PAGES = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PAGES)


def artifact(entries: list[tuple[str | zipfile.ZipInfo, bytes]]) -> bytes:
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as archive:
        for name, content in entries:
            archive.writestr(name, content)
    outer = io.BytesIO()
    with zipfile.ZipFile(outer, "w") as archive:
        archive.writestr("pages/site.zip", inner.getvalue())
    return outer.getvalue()


class PagesTest(unittest.TestCase):
    def test_extract(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            PAGES.unpack(
                artifact([("index.html", b"hello"), ("assets/style.css", b"body{}")]),
                path,
            )
            self.assertEqual((path / "index.html").read_bytes(), b"hello")
            self.assertEqual((path / "assets/style.css").read_bytes(), b"body{}")

    def test_reject_unsafe_paths(self) -> None:
        for name in (
            "../outside",
            "/outside",
            "foo/../../outside",
            ".git/config",
            "a\\b",
        ):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                with self.assertRaises(ValueError):
                    PAGES.unpack(artifact([(name, b"x")]), Path(directory))

    def test_reject_missing_index(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                PAGES.unpack(artifact([("not-index.html", b"x")]), Path(directory))

    def test_reject_symlink(self) -> None:
        entry = zipfile.ZipInfo("index.html")
        entry.create_system = 3
        entry.external_attr = 0o120777 << 16
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                PAGES.unpack(artifact([(entry, b"/etc/passwd")]), Path(directory))


if __name__ == "__main__":
    unittest.main()
