# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small machine for the tests of an application's own address: the real role under real Ansible.

Only what cannot run here is replaced: Docker (its command, two modules and the shared container engine), the Docker
package role, and root as the owner of files. The application is a small web server of the test that answers from the
files the role wrote, as the container would.
"""

import getpass
import grp
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
VOLUME = """
import os
from ansible.module_utils.basic import AnsibleModule
module = AnsibleModule({"name": {}, "source": {}}, supports_check_mode=True)
folder = os.environ["MACHINE"] + "/volume"
module.exit_json(changed=False, exists=os.path.isdir(folder), volume={"Mountpoint": folder})
"""
ENGINE = """
- name: Note that the containers were made anew, with their volume
  ansible.builtin.shell: >-
    test ! -e {{ lookup('env', 'MACHINE') }}/broken &&
    mkdir -p {{ lookup('env', 'MACHINE') }}/volume &&
    echo {{ container_engine_desired_state }} >> {{ lookup('env', 'MACHINE') }}/docker.log
"""
DOCKER = '#!/bin/sh\necho "$*" >> "$MACHINE/docker.log"\n'
Answer = tuple[int, dict[str, str], str]


class Machine:
    """One host with one role; `answer(method, path, body)` is the application."""

    def __init__(
        self, top: Path, role: str, answer: Callable[[str, str, bytes], Answer]
    ) -> None:
        self.top, self.role = top, role
        base = top / "collections/ansible_collections"
        ours = base / "cookscodeinc/docker/roles" / role
        shutil.copytree(ROOT / "roles" / role, ours)
        me, group = getpass.getuser(), grp.getgrgid(os.getgid()).gr_name
        for path in (ours / "tasks").rglob("*.yml"):
            text = path.read_text("utf-8").replace('owner: "root"', f'owner: "{me}"')
            text = text.replace('group: "root"', f'group: "{group}"')
            path.write_text(
                text.replace('group: "{{ vikunja_runtime_uid }}"', f'group: "{group}"'),
                "utf-8",
            )
        for name, text in {
            "community/docker/plugins/modules/docker_volume_info.py": VOLUME,
            "community/docker/plugins/modules/docker_image.py": VOLUME,
            "cookscodeinc/pkgs/roles/docker_ce/tasks/main.yml": "[]\n",
            "cookscodeinc/utils/roles/container_engine/tasks/main.yml": ENGINE,
        }.items():
            (base / name).parent.mkdir(parents=True, exist_ok=True)
            (base / name).write_text(text, "utf-8")
        (top / "bin").mkdir()
        (top / "bin/docker").write_text(DOCKER)
        (top / "bin/docker").chmod(0o755)

        class Handler(http.server.BaseHTTPRequestHandler):
            def reply(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                status, headers, text = answer(self.command, self.path, body)
                self.send_response(status)
                for name, value in {
                    "Content-Type": "application/json",
                    **headers,
                }.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(text.encode())))
                self.end_headers()
                self.wfile.write(text.encode())

            do_GET = reply  # noqa: N815 - names the standard library asks for
            do_POST = reply  # noqa: N815
            do_DELETE = reply  # noqa: N815

            def log_message(self, *_: Any) -> None:
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def play(
        self,
        entry: str = "main",
        *words: str,
        hosts: dict[str, dict[str, Any]] | None = None,
        **variables: Any,
    ) -> tuple[int, str]:
        """Run the role once; returns the exit code and what Ansible said, on one line. `hosts`: one run for each, with
        these variables besides."""
        task = {
            "ansible.builtin.include_role": {
                "name": f"cookscodeinc.docker.{self.role}",
                "tasks_from": entry,
            }
        }
        (self.top / "play.yml").write_text(
            json.dumps([{"hosts": "all", "gather_facts": False, "tasks": [task]}])
        )
        given = {
            "ansible_connection": "local",
            "ansible_python_interpreter": sys.executable,
            "ansible_become_exe": str(ROOT / "tests/lifecycle/bin/fake-sudo"),
            **variables,
        }
        (self.top / "vars.json").write_text(json.dumps(given))
        (self.top / "ansible.cfg").write_text("")
        (self.top / "hosts.json").write_text(
            json.dumps({"all": {"hosts": hosts or {"localhost": {}}}})
        )
        done = subprocess.run(
            [
                str(Path(sys.executable).parent / "ansible-playbook"),
                *(
                    "-i",
                    str(self.top / "hosts.json"),
                    "-e",
                    f"@{self.top}/vars.json",
                    str(self.top / "play.yml"),
                ),
                *words,
            ],
            cwd=self.top,
            env={
                **os.environ,
                "PATH": f"{self.top / 'bin'}:{os.environ['PATH']}",
                "MACHINE": str(self.top),
                "ANSIBLE_CONFIG": str(self.top / "ansible.cfg"),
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

    def accepted(
        self, entry: str, cases: list[dict[str, Any]], **variables: Any
    ) -> list[dict[str, Any]]:
        """Which of these settings the role does not refuse, each tried on its own."""
        hosts = {f"case-{number}": case for number, case in enumerate(cases)}
        said = self.play(entry, hosts=hosts, **variables)[1]
        recap = dict(re.findall(r"(case-\d+) : ok=.*?failed=(\d+)", said))
        assert set(recap) == set(hosts), said
        return [hosts[name] for name, failed in recap.items() if failed == "0"]

    def docker(self) -> list[str]:
        """What the role asked of Docker since the last look, in order."""
        log = self.top / "docker.log"
        lines = log.read_text().splitlines() if log.exists() else []
        log.unlink(missing_ok=True)
        return lines
