# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Check managed preview containment and publication contracts."""

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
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


SECRET = "/run/app/password"
NAME = "cookscodeinc-preview-example"


class SecretFilesTest(unittest.TestCase):
    """A secret file is a read-only mount from root's folder: the manager knows its place, never its value."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        change = patch.object(PREVIEW, "ROOT", Path(scratch.name))
        change.start()
        self.addCleanup(change.stop)
        self.folder = Path(scratch.name) / (NAME + ".secrets")
        self.folder.mkdir(mode=0o700)
        self.file = self.folder / "run.app.password"
        self.write("example value")
        self.config = dict(CONFIG, secrets=[SECRET])
        real = Path.lstat

        def lstat(path: Path) -> Any:
            """The tests do not run as root: the file belongs to 65534 as far as the manager sees."""
            meta = real(path)
            if path.parent != self.folder:
                return meta
            return SimpleNamespace(
                st_mode=meta.st_mode, st_size=meta.st_size, st_uid=self.owner
            )

        self.owner = 65534
        owner = patch.object(Path, "lstat", lstat)
        owner.start()
        self.addCleanup(owner.stop)

    def write(self, value: str) -> None:
        self.file.unlink(missing_ok=True)
        self.file.write_text(value)
        self.file.chmod(0o400)

    def test_the_file_is_mounted_read_only_and_its_value_named_nowhere(self) -> None:
        PREVIEW.validate_secrets(self.config)
        calls = []
        with (
            patch.object(PREVIEW, "container", return_value=None),
            patch.object(
                PREVIEW, "docker", side_effect=lambda *args, **_: calls.append(args)
            ),
        ):
            PREVIEW.launch(self.config, "candidate", NAME)
            PREVIEW.launch(CONFIG, "candidate", NAME)
        with_file, without = calls
        self.assertEqual(
            with_file[with_file.index("--mount") + 1],
            f"type=bind,source={self.file},target={SECRET},readonly",
        )
        self.assertNotIn("example value", " ".join(with_file))
        self.assertNotIn("--mount", without)

    def test_what_is_not_roots_alone_is_refused(self) -> None:
        for wrong in (["password"], ["/run/../x"], ["/a.b"], [SECRET] * 2, SECRET):
            with self.assertRaises(ValueError):
                PREVIEW.validate_secrets(dict(CONFIG, secrets=wrong))
        with self.assertRaises(ValueError):
            PREVIEW.validate_secrets(dict(CONFIG, secrets=["/run/app/other"]))
        self.owner = 1000
        with self.assertRaises(ValueError):
            PREVIEW.validate_secrets(self.config)
        self.owner = 65534
        self.write("")
        with self.assertRaises(ValueError):
            PREVIEW.validate_secrets(self.config)
        self.write("example value")
        self.file.chmod(0o440)
        with self.assertRaises(ValueError):
            PREVIEW.validate_secrets(self.config)
        self.file.chmod(0o400)
        PREVIEW.validate_secrets(self.config)
        self.folder.chmod(0o755)
        with self.assertRaises(ValueError):
            PREVIEW.validate_secrets(self.config)

    def test_a_file_written_again_makes_another_container(self) -> None:
        first = PREVIEW.identity(self.config)
        self.assertEqual(first, PREVIEW.identity(self.config))
        self.assertNotEqual(first, PREVIEW.identity(CONFIG))
        self.write("example value")
        os.utime(self.file, ns=(1, 1))
        self.assertNotEqual(first, PREVIEW.identity(self.config))

    def test_an_application_without_one_keeps_its_container(self) -> None:
        self.assertEqual(PREVIEW.identity(CONFIG), "65907fffee0ad3ef")

    def test_only_that_mount_is_accepted_in_a_container(self) -> None:
        def info(**mount: Any) -> dict[str, Any]:
            own = {"Type": "bind", "RW": False, "Source": str(self.file)}
            return {
                "Config": {"Labels": {PREVIEW.LABEL: NAME}, "User": "65534:65534"},
                "HostConfig": {
                    "Privileged": False,
                    "ReadonlyRootfs": True,
                    "CapDrop": ["ALL"],
                    "SecurityOpt": ["no-new-privileges:true"],
                    "Memory": 268435456,
                    "PidsLimit": 64,
                    "NanoCpus": 1000000000,
                },
                "Mounts": [{**own, "Destination": SECRET, **mount}],
                "NetworkSettings": {"Networks": {NAME: {}}},
            }

        with patch.object(PREVIEW, "inspect", return_value=info()):
            self.assertIsNotNone(PREVIEW.container("candidate", NAME))
        for wrong in (
            {"RW": True},
            {"Type": "volume"},
            {"Source": "/etc/shadow"},
            {"Destination": "/run/app/other"},
        ):
            with patch.object(PREVIEW, "inspect", return_value=info(**wrong)):
                with self.assertRaises(ValueError):
                    PREVIEW.container("candidate", NAME)

    def test_a_value_is_written_once_for_the_containers_user(self) -> None:
        owners = []
        with patch.object(
            PREVIEW.os, "fchown", side_effect=lambda _, *who: owners.append(who)
        ):
            before = PREVIEW.written(NAME, SECRET)
            self.assertFalse(PREVIEW.write_secret("example", SECRET, "example value"))
            self.assertEqual(PREVIEW.written(NAME, SECRET), before)
            self.assertTrue(PREVIEW.write_secret("example", SECRET, "another"))
            PREVIEW.forget_secrets(NAME, [])
            self.assertIsNone(PREVIEW.written(NAME, SECRET))
            self.assertTrue(PREVIEW.write_secret("example", SECRET, "another"))
        self.assertEqual(self.file.read_text(), "another")
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o400)
        self.assertEqual(self.folder.stat().st_mode & 0o777, 0o700)
        self.assertEqual(owners, [(65534, 65534)] * 2)
        self.assertEqual(list(self.folder.iterdir()), [self.file])
        for path, value in (("/run/../x", "a"), (SECRET, "")):
            with self.assertRaises(ValueError):
                PREVIEW.write_secret("example", path, value)

    def test_files_that_no_setting_names_go(self) -> None:
        old = self.folder / "run.app.old"
        old.write_text("example")
        PREVIEW.forget_secrets(NAME, [SECRET])
        self.assertEqual(list(self.folder.iterdir()), [self.file])
        PREVIEW.forget_secrets(NAME, [])
        self.assertFalse(self.folder.exists())
        PREVIEW.forget_secrets(NAME, [])


if __name__ == "__main__":
    unittest.main()
