# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The superseded-build cleanup of llama_cpp and skillspector, run end to end against a recording docker stand-in.
Only builds the current one replaced are removed; the current build is never touched. Never skips."""

import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PLAYBOOK = Path(sys.executable).parent / "ansible-playbook"

SUDO = """#!/bin/sh
while [ $# -gt 0 ]; do
  case "$1" in -u|-p) shift 2;; -*) shift;; *) break;; esac
done
exec "$@"
"""
# $FAKE_IMAGES: one JSON line per image (Repository, Tag); $FAKE_IDS: "<ref> <id>" lines for inspect.
DOCKER = """#!/bin/sh
echo "docker $*" >> "$FAKE_LOG"
case "$1 $2" in
  "image ls") grep "\\"Repository\\":\\"$5\\"" "$FAKE_IMAGES" || true;;
  "image inspect") line=$(grep "^$5 " "$FAKE_IDS" | tail -1); [ -n "$line" ] || exit 1; echo "${line#* }";;
  "image rm") exit 0;;
esac
"""


def run(tmp: Path, role: str, variables: dict, images: list[tuple[str, str]], ids: str = "") -> list[str]:
    bindir = tmp / "bin"
    bindir.mkdir(exist_ok=True)
    for name, text in (("sudo", SUDO), ("docker", DOCKER)):
        (bindir / name).write_text(text)
        (bindir / name).chmod(0o755)
    (tmp / "images").write_text("".join(json.dumps({"Repository": r, "Tag": t}, separators=(",", ":")) + "\n"
                                        for r, t in images))
    (tmp / "ids").write_text(ids)
    log = tmp / "log"
    log.write_text("")
    play = [{"hosts": "localhost", "gather_facts": False,
             "tasks": [{"ansible.builtin.include_role": {"name": role, "tasks_from": "configure/superseded"}}]}]
    (tmp / "play.yml").write_text(yaml.safe_dump(play))
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "ANSIBLE_ROLES_PATH": str(ROOT / "roles"),
           "ANSIBLE_BECOME_EXE": str(bindir / "sudo"), "ANSIBLE_LOCALHOST_WARNING": "False",
           "FAKE_LOG": str(log), "FAKE_IMAGES": str(tmp / "images"), "FAKE_IDS": str(tmp / "ids")}
    result = subprocess.run(
        [str(PLAYBOOK), "-i", "localhost,", "-c", "local", "-e", "ansible_python_interpreter=" + sys.executable,
         "-e", yaml.safe_dump(variables, default_flow_style=True).strip(), str(tmp / "play.yml")],
        cwd=tmp, env=env, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    return [line for line in log.read_text().splitlines() if line.startswith("docker image rm")]


def test_llama_cpp_removes_older_builds_and_keeps_the_current_one(tmp_path: Path) -> None:
    variables = {"llama_cpp_source_revision": "new", "llama_cpp_cuda_version": "12.8.1",
                 "llama_cpp_cuda_architecture": "52"}
    removed = run(tmp_path, "llama_cpp", variables, [
        ("local/llama-cpp", "new-cuda12.8.1-sm52"), ("local/llama-cpp", "old-cuda12.8.1-sm52"),
        ("local/llama-cpp", "old-cuda12.4-sm61"), ("local/llama-cpp", "<none>")])
    assert removed == ["docker image rm local/llama-cpp:old-cuda12.8.1-sm52",
                       "docker image rm local/llama-cpp:old-cuda12.4-sm61"]


def test_llama_cpp_with_only_the_current_build_removes_nothing(tmp_path: Path) -> None:
    variables = {"llama_cpp_source_revision": "new", "llama_cpp_cuda_version": "12.8.1",
                 "llama_cpp_cuda_architecture": "52"}
    assert run(tmp_path, "llama_cpp", variables, [("local/llama-cpp", "new-cuda12.8.1-sm52")]) == []


def test_skillspector_removes_the_image_a_rebuild_replaced_and_old_versions(tmp_path: Path) -> None:
    variables = {"skillspector_version": "2.13.6", "skillspector_image_before": {"rc": 0, "stdout": "sha256:old"}}
    removed = run(tmp_path, "skillspector", variables,
                  [("skillspector-local", "2.13.6"), ("skillspector-local", "2.12.0")],
                  ids="skillspector-local:2.13.6 sha256:new\n")
    assert removed == ["docker image rm sha256:old", "docker image rm skillspector-local:2.12.0"]


def test_skillspector_without_a_rebuild_removes_nothing(tmp_path: Path) -> None:
    variables = {"skillspector_version": "2.13.6", "skillspector_image_before": {"rc": 0, "stdout": "sha256:same"}}
    removed = run(tmp_path, "skillspector", variables, [("skillspector-local", "2.13.6")],
                  ids="skillspector-local:2.13.6 sha256:same\n")
    assert removed == []
