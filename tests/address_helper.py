# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Small machines for the tests of an application's own address: the real role under real Ansible.

Only what cannot run here is replaced: Docker (its command, two modules and the shared container engine), the Docker
package role, and root as the owner of files. The application is a small web server of the test that answers from the
files the role wrote, as the container would.

Nearly all the time of such tests is Ansible starting and running modules. So a test is a scenario: a generator that
yields the next run of the role on its own machine and gets back how it ended. together() goes on with all scenarios at
once: their next runs are machines of ONE run of ansible-playbook.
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
from collections.abc import Callable, Generator, Sequence
from pathlib import Path
from typing import Any, ClassVar, NamedTuple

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
    test ! -e $MACHINE/broken && mkdir -p $MACHINE/volume &&
    echo {{ container_engine_desired_state }} >> $MACHINE/docker.log
"""
DOCKER = '#!/bin/sh\necho "$*" >> "$MACHINE/docker.log"\n'
# Runs a module with Ansible's own code as it is installed, already compiled. A module brings the same code in an
# archive, and Python would compile it for every task: two thirds of a task's time.
PYTHON = f"""#!{sys.executable}
import sys
import ansible.module_utils.basic
import __main__
if sys.argv[1:]:
    sys.argv = sys.argv[1:]
    __main__.__file__ = sys.argv[0]
    code = open(sys.argv[0], "rb").read()
else:
    code = sys.stdin.buffer.read()
exec(compile(code, "module", "exec"), __main__.__dict__)
"""
Answer = tuple[int, dict[str, str], str]
Ended = tuple[
    int, str
]  # the exit code, and what Ansible said for this machine on one line


class Run(NamedTuple):
    """One run of the role on one machine: `words` are options of ansible-playbook."""

    machine: "Machine"
    words: tuple[str, ...]
    variables: dict[str, Any]


Scenario = Generator[
    Any, Any, None
]  # yields a Run and gets an Ended, or a list of each


class Machine:
    """One host; `answer(method, path, body)` is the application."""

    # What the role keeps in its vars, which only extra variables replace: the same for all machines of a run.
    replaced: ClassVar[dict[str, Any]] = {}

    def __init__(self, top: Path) -> None:
        self.top = top
        (top / "opt").mkdir(parents=True)
        answer = self.answer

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

    def answer(self, method: str, path: str, body: bytes) -> Answer:
        raise NotImplementedError

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def docker(self) -> list[str]:
        """What the role asked of Docker since the last look, in order."""
        log = self.top / "docker.log"
        lines = log.read_text().splitlines() if log.exists() else []
        log.unlink(missing_ok=True)
        return lines


def prepare(top: Path, role: str) -> None:
    """The collections and the stand-ins that all machines share."""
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
    for name, text in {"docker": DOCKER, "module-python": PYTHON}.items():
        (top / "bin" / name).write_text(text)
        (top / "bin" / name).chmod(0o755)
    (top / "ansible.cfg").write_text("")


def play(top: Path, role: str, entry: str, runs: Sequence[Run]) -> list[Ended]:
    """One start of ansible-playbook; every run in it is a machine of the inventory."""
    include = {"name": f"cookscodeinc.docker.{role}", "tasks_from": entry}
    book = {
        "hosts": "all",
        "gather_facts": False,
        "environment": {"MACHINE": "{{ machine }}"},
        "tasks": [{"ansible.builtin.include_role": include}],
    }
    shared = {
        "ansible_connection": "local",
        "ansible_python_interpreter": str(top / "bin/module-python"),
        "ansible_become_exe": str(ROOT / "tests/lifecycle/bin/fake-sudo"),
    }
    hosts = {
        f"machine-{number}": {"machine": str(run.machine.top), **run.variables}
        for number, run in enumerate(runs)
    }
    (top / "play.yml").write_text(json.dumps([book]))
    (top / "hosts.json").write_text(
        json.dumps({"all": {"vars": shared, "hosts": hosts}})
    )
    done = subprocess.run(
        [
            str(Path(sys.executable).parent / "ansible-playbook"),
            "-i",
            "hosts.json",
            "play.yml",
            "-e",
            json.dumps(runs[0].machine.replaced),
            *runs[0].words,
        ],
        cwd=top,
        env={
            **os.environ,
            "PATH": f"{top / 'bin'}:{os.environ['PATH']}",
            "ANSIBLE_CONFIG": str(top / "ansible.cfg"),
            "ANSIBLE_COLLECTIONS_PATH": str(top / "collections"),
            "ANSIBLE_NOCOLOR": "1",
            "ANSIBLE_FORKS": "8",
            "ANSIBLE_PIPELINING": "1",
            "ANSIBLE_LOCAL_TEMP": str(top / "atmp"),
            "ANSIBLE_REMOTE_TEMP": str(top / "rtmp"),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=600,
    )
    recap = dict(re.findall(r"(?m)^(machine-\d+) +: ok=.*?failed=(\d+)", done.stdout))
    assert set(recap) == set(hosts), done.stdout + done.stderr
    # A result begins with "ok: [NAME]" and goes on until the next result or headline.
    results = re.split(r"(?m)^(?=[a-z]+: \[|TASK |PLAY |\[)", done.stdout)
    said = {
        name: " ".join("".join(r for r in results if f": [{name}]" in r[:40]).split())
        for name in hosts
    }
    return [(int(recap[name] != "0"), said[name]) for name in hosts]


def together(
    top: Path,
    role: str,
    entry: str,
    scenarios: Sequence[tuple[Callable[[Any], Scenario], Machine]],
) -> dict[str, Exception | None]:
    """Go through all scenarios side by side; returns what went wrong in each."""
    prepare(top, role)
    going = {scenario.__name__: scenario(machine) for scenario, machine in scenarios}
    ended: dict[str, Exception | None] = {}
    answers: dict[str, Any] = dict.fromkeys(going)
    while going:
        asked: dict[str, Any] = {}
        for name, scenario in list(going.items()):
            try:
                asked[name] = scenario.send(answers[name])
            except StopIteration:
                ended[name] = None
            except Exception as problem:  # its own test raises it again
                ended[name] = problem
            if name in ended:
                del going[name]
        flat = [
            run
            for wish in asked.values()
            for run in (wish if isinstance(wish, list) else [wish])
        ]
        results: dict[int, Ended] = {}
        for words in {run.words for run in flat}:
            group = [run for run in flat if run.words == words]
            results.update(
                zip(map(id, group), play(top, role, entry, group), strict=True)
            )
        answers = {
            name: (
                [results[id(run)] for run in wish]
                if isinstance(wish, list)
                else results[id(wish)]
            )
            for name, wish in asked.items()
        }
    for _, machine in scenarios:
        machine.close()
    return ended
