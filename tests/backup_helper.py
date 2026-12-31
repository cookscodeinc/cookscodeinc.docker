# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""How the tests of the apps' backups meet the shared helper cookscodeinc.utils.container_app_backup.

The real one, with its small machine (tests/backup_standins.py of that collection), where COOKSCODEINC_COLLECTIONS names
a folder with the collections, as in ansible-config. The CI of this collection has no other collection yet, so there the
values an app's role passes and the app's own proof are tested with a stand-in of the helper (tests/hostpart).
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
UTILS = Path(os.environ.get("COOKSCODEINC_COLLECTIONS", "/nowhere")) / "utils"
STAND_IN = ROOT / "tests/hostpart/stub_collections/ansible_collections/cookscodeinc/utils"
real_helper = pytest.mark.skipif(
    not (UTILS / "roles/container_app_backup").is_dir(),
    reason="set COOKSCODEINC_COLLECTIONS to a folder with the cookscodeinc collections (utils) to run the real helper",
)
DOCKER = f"""#!{sys.executable}
import json, os, sys
stdin = sys.stdin.read() if "--interactive" in sys.argv else ""
with open(os.environ["STUB_FOLDER"] + "/docker.log", "a") as log:
    log.write(json.dumps([sys.argv[1:], stdin]) + "\\n")
# Vikunja 2.8.0 did this with the real image: without these settings it ends before it looks at the database.
if "--entrypoint=/app/vikunja/vikunja" in sys.argv:
    given = dict(word.removeprefix("--env=").split("=", 1) for word in sys.argv if word.startswith("--env="))
    folder = next(word for word in sys.argv if word.startswith("--volume=")).split(":")[1]
    if given.get("VIKUNJA_CORS_ENABLE") != "false" and "VIKUNJA_SERVICE_PUBLICURL" not in given:
        sys.exit("service.publicurl is required when cors.enable is true")
    if not given.get("VIKUNJA_FILES_BASEPATH", "").startswith(folder + "/"):
        sys.exit("Could not init file handler")
# The code is for the images that run on a copy, not for the steps with the live app.
sys.exit(int(os.environ.get("STUB_DOCKER_CODE", "0")) if sys.argv[1] == "run" else 0)
"""


def real_host(top: Path) -> Any:
    """The small machine of the helper's own tests, with this collection on it."""
    sys.path.insert(0, str(UTILS / "tests"))
    try:
        from backup_standins import Host  # noqa: PLC0415
    finally:
        sys.path.pop(0)
    return Host(top, docker=ROOT)


def include(role: str, *entry_points: str) -> list[dict[str, Any]]:
    return [
        {"ansible.builtin.include_role": {"name": f"cookscodeinc.docker.{role}", "tasks_from": entry}}
        for entry in entry_points
    ]


class StubHost:
    """Real Ansible, the app's real role, and the stand-in of the helper (or UTILS: the real one)."""

    def __init__(self, top: Path, utils: Path = STAND_IN) -> None:
        self.top, self.stand_in, self.live = top, top / "stand-in", top / "live"
        ours = top / "collections/ansible_collections/cookscodeinc"
        ours.mkdir(parents=True)
        (ours / "docker").symlink_to(ROOT)
        (ours / "utils").symlink_to(utils)
        (top / "bin").mkdir()
        (top / "bin/docker").write_text(DOCKER)
        (top / "bin/docker").chmod(0o755)

    def play(
        self, tasks: list[dict[str, Any]], *, docker_code: int = 0, verbose: bool = False, **variables: Any
    ) -> tuple[int, str]:
        (self.top / "play.yml").write_text(json.dumps([{"hosts": "localhost", "gather_facts": False, "tasks": tasks}]))
        given = {
            "ansible_connection": "local",
            "ansible_python_interpreter": str(ROOT / "tests/lifecycle/bin/module-python"),
            "ansible_become_exe": str(ROOT / "tests/lifecycle/bin/fake-sudo"),
            "stub_folder": str(self.top),
            **variables,
        }
        (self.top / "vars.json").write_text(json.dumps(given))
        program = str(Path(sys.executable).parent / "ansible-playbook")
        done = subprocess.run(
            [program, "-i", "localhost,", "-e", f"@{self.top}/vars.json", str(self.top / "play.yml")]
            + (["-v"] if verbose else []),
            cwd=self.top,
            env={
                **os.environ,
                "PATH": f"{self.top / 'bin'}:{Path(sys.executable).parent}:{os.environ['PATH']}",
                "STUB_FOLDER": str(self.top),
                "STUB_DOCKER_CODE": str(docker_code),
                "ANSIBLE_COLLECTIONS_PATH": str(self.top / "collections"),
                "ANSIBLE_NOCOLOR": "1",
                "ANSIBLE_PIPELINING": "1",
                "ANSIBLE_LOCAL_TEMP": str(self.top / "atmp"),
                "ANSIBLE_REMOTE_TEMP": str(self.top / "rtmp"),
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )
        return done.returncode, " ".join((done.stdout + done.stderr).split())

    def given(self) -> dict[str, Any]:
        """The values the app's role passed to the helper, without their common prefix."""
        found = json.loads((self.top / "given.json").read_text())
        return {name.removeprefix("container_app_backup_"): value for name, value in found.items()}

    def docker(self) -> list[tuple[list[str], str]]:
        log = self.top / "docker.log"
        return [tuple(json.loads(line)) for line in log.read_text().splitlines()] if log.exists() else []


def guide_commands(guide: Path, heading: str) -> str:
    """Every command below one heading of a guide (up to the next heading of any level), in order."""
    (text,) = re.findall(rf"^{heading}\n(.*?)(?=^#+ |\Z)", guide.read_text("utf-8"), re.MULTILINE | re.DOTALL)
    found = re.findall(r"^ *```bash\n(.*?)^ *```$", text, re.MULTILINE | re.DOTALL)
    assert found, f"no commands below {heading}"
    return "\n".join(found)


def replace_once(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, f"the guide has {old!r} {text.count(old)} times"
    return text.replace(old, new)


# The image of the small machine's app, and the one an upgrade puts in its place.
OLD, NEW = "example.invalid/app:1.2.3", "example.invalid/app:2.0.0"


def compose_file(host: Any, service: str, image: str) -> None:
    """The role's Compose file as far as the small machine's docker reads it, and the container made from it."""
    (host.deployment / "compose.yml").write_text(f'name: example\nservices:\n  {service}:\n    image: "{image}"\n')
    (host.top / "image").write_text(image)


def shell(host: Any, script: str) -> subprocess.CompletedProcess:
    """Commands of a guide on the small machine. curl only writes down what it was asked (HOST.top/curl.log)."""
    (host.bin / "curl").write_text('#!/bin/sh\necho "curl $*" >> "$BACKUP_WORLD/curl.log"\n')
    (host.bin / "curl").chmod(0o755)
    return subprocess.run(
        ["bash", "-c", script], env=host.environment, capture_output=True, text=True, check=False, timeout=60
    )


def same(one: Path, other: Path) -> bool:
    done = subprocess.run(["diff", "-r", "--no-dereference", str(one), str(other)], check=False, capture_output=True)
    return done.returncode == 0
