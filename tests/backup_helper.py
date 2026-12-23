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
real_helper = pytest.mark.skipif(
    not (UTILS / "roles/container_app_backup").is_dir(),
    reason="set COOKSCODEINC_COLLECTIONS to a folder with the cookscodeinc collections (utils) to run the real helper",
)
DOCKER = f"""#!{sys.executable}
import json, os, sys
stdin = sys.stdin.read() if "--interactive" in sys.argv else ""
with open(os.environ["STUB_FOLDER"] + "/docker.log", "a") as log:
    log.write(json.dumps([sys.argv[1:], stdin]) + "\\n")
sys.exit(int(os.environ.get("STUB_DOCKER_CODE", "0")))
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
    """Real Ansible, the app's real role, and the stand-in of the helper."""

    def __init__(self, top: Path) -> None:
        self.top, self.stand_in = top, top / "stand-in"
        ours = top / "collections/ansible_collections/cookscodeinc"
        ours.mkdir(parents=True)
        (ours / "docker").symlink_to(ROOT)
        (ours / "utils").symlink_to(ROOT / "tests/hostpart/stub_collections/ansible_collections/cookscodeinc/utils")
        (top / "bin").mkdir()
        (top / "bin/docker").write_text(DOCKER)
        (top / "bin/docker").chmod(0o755)

    def play(self, tasks: list[dict[str, Any]], *, docker_code: int = 0, **variables: Any) -> tuple[int, str]:
        (self.top / "play.yml").write_text(json.dumps([{"hosts": "localhost", "gather_facts": False, "tasks": tasks}]))
        given = {
            "ansible_connection": "local",
            "ansible_python_interpreter": sys.executable,
            "ansible_become_exe": str(ROOT / "tests/lifecycle/bin/fake-sudo"),
            "stub_folder": str(self.top),
            **variables,
        }
        (self.top / "vars.json").write_text(json.dumps(given))
        program = str(Path(sys.executable).parent / "ansible-playbook")
        done = subprocess.run(
            [program, "-i", "localhost,", "-e", f"@{self.top}/vars.json", str(self.top / "play.yml")],
            cwd=self.top,
            env={
                **os.environ,
                "PATH": f"{self.top / 'bin'}:{os.environ['PATH']}",
                "STUB_FOLDER": str(self.top),
                "STUB_DOCKER_CODE": str(docker_code),
                "ANSIBLE_COLLECTIONS_PATH": str(self.top / "collections"),
                "ANSIBLE_NOCOLOR": "1",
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


def restore_commands(guide: Path) -> str:
    """Every command of a guide's "How to restore", in order."""
    text = guide.read_text("utf-8").split("## How to restore", 1)[1].split("\n## ", 1)[0]
    return "\n".join(re.findall(r"^ *```bash\n(.*?)^ *```$", text, re.MULTILINE | re.DOTALL))


def replace_once(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, f"the guide has {old!r} {text.count(old)} times"
    return text.replace(old, new)
