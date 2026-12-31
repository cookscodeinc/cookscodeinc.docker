# SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Local static artifact validation."""

import importlib.util
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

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
        archive.writestr("site.zip", inner.getvalue())
    return outer.getvalue()


class PagesTest(unittest.TestCase):
    def test_extract(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            PAGES.unpack(
                artifact(
                    [
                        ("index.html", b"hello"),
                        ("assets/style.css", b"body{}"),
                        (".well-known/appspecific/com.chrome.devtools.json", b"{}"),
                    ]
                ),
                path,
            )
            self.assertEqual((path / "index.html").read_bytes(), b"hello")
            self.assertEqual((path / "assets/style.css").read_bytes(), b"body{}")
            self.assertEqual(
                (
                    path / ".well-known/appspecific/com.chrome.devtools.json"
                ).read_bytes(),
                b"{}",
            )

    def test_download_uses_global_run_id(self) -> None:
        head = "a" * 40
        run = {
            "id": 1083,
            "index_in_repo": 26,
            "workflow_id": "pages.yml",
            "event": "push",
            "prettyref": "develop",
            "commit_sha": head,
            "status": "success",
        }
        with tempfile.TemporaryDirectory() as directory:
            config = {
                "base": "http://127.0.0.1:3300",
                "username": "fixture",
                "state": directory,
                "sites": [
                    {"repository": "owner/repo", "alias": "site", "branch": "develop"}
                ],
            }
            with (
                patch.object(PAGES, "session"),
                patch.dict(PAGES.CLIENT, newest_pages_run=lambda *_: run),
                patch.object(
                    PAGES,
                    "read",
                    side_effect=[
                        json.dumps({"commit": {"id": head}}).encode(),
                        artifact([("index.html", b"hello")]),
                        json.dumps({"commit": {"id": head}}).encode(),
                    ],
                ) as reader,
            ):
                self.assertEqual(PAGES.publish(config, "synthetic"), [])
                self.assertEqual(
                    reader.call_args_list[1].args[3],
                    "/owner/repo/actions/runs/1083/artifacts/pages",
                )
            self.assertEqual(
                (Path(directory) / "site/index.html").read_bytes(), b"hello"
            )

    def test_reject_wrong_outer_layout(self) -> None:
        for names in (["pages/site.zip"], ["other.zip"], ["site.zip", "extra"]):
            with self.subTest(names=names), tempfile.TemporaryDirectory() as directory:
                outer = io.BytesIO()
                with zipfile.ZipFile(outer, "w") as archive:
                    for name in names:
                        archive.writestr(name, b"invalid")
                with self.assertRaisesRegex(ValueError, "Unexpected artifact contents"):
                    PAGES.unpack(outer.getvalue(), Path(directory))

    def test_reject_unsafe_paths(self) -> None:
        for name in (
            "../outside",
            "/outside",
            "foo/../../outside",
            ".git/config",
            ".well-known/.git/config",
            "nested/.well-known/file",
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
