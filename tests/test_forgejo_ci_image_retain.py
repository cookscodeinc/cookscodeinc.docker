# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""ci_image keeps the current list plus the previous run's images and removes the rest (decided, option B).

Runs retain_host.yml against a stand-in docker: only images an earlier run recorded as created by this role are
removed; a tag in the same repository that the role never recorded (made by hand) stays, as do other repositories and
untagged images; an image Docker refuses (in use) is reported and kept. The full
lifecycle (tests/lifecycle/run_image.sh) also proves a base the role did not import is never touched.
"""

import os
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles" / "forgejo"
PLAYBOOK = Path(sys.executable).parent / "ansible-playbook"

DOCKER = """#!/bin/sh
if [ "$2" = "ls" ]; then
  printf '%s\\n' cookscodeinc/ci-wine:new cookscodeinc/ci-wine:old cookscodeinc/ci-wine:older \\
    cookscodeinc/rust:base1 cookscodeinc/rust:base0 rust:1.100 '<none>:<none>' other/thing:1 \\
    cookscodeinc/ci-python311:handmade
  exit 0
fi
if [ "$2" = "rm" ]; then
  echo "$3" >> "$(dirname "$0")/removed"
  [ "$3" = "cookscodeinc/ci-wine:older" ] && exit 1
  exit 0
fi
"""


def test_only_older_tags_in_the_owned_repositories_are_removed(tmp_path: Path) -> None:
    docker = tmp_path / "docker"
    docker.write_text(DOCKER)
    docker.chmod(0o755)
    play = [
        {
            "hosts": "localhost",
            "gather_facts": False,
            "vars": {},
            "tasks": [
                {
                    "ansible.builtin.include_tasks": str(ROLE / "tasks/ci_image/retain_host.yml"),
                    "vars": {
                        "__retain_docker": str(docker),
                        "__retain_become": False,
                        "__retain_keep": ["cookscodeinc/ci-wine:new", "cookscodeinc/rust:base1"],
                        "__retain_previous": {"names": ["cookscodeinc/ci-wine:old"], "bases": []},
                        "__retain_created": ["cookscodeinc/ci-wine:new", "cookscodeinc/ci-wine:old",
                                             "cookscodeinc/ci-wine:older", "cookscodeinc/rust:base1",
                                             "cookscodeinc/rust:base0", "cookscodeinc/ci-wine:gone"],
                        "__retain_where": "test",
                    },
                },
                {"ansible.builtin.copy": {"content": "{{ __forgejo_ci_image_still_created | to_json }}",
                                          "dest": str(tmp_path / "still.json")}},
            ],
        }
    ]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play))
    env = {**os.environ, "ANSIBLE_LOCALHOST_WARNING": "False", "ANSIBLE_NOCOLOR": "1"}
    result = subprocess.run(
        [str(PLAYBOOK), "-i", "localhost,", "-c", "local", str(tmp_path / "play.yml")],
        cwd=tmp_path, env=env, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    removed = (tmp_path / "removed").read_text().split()
    assert removed == ["cookscodeinc/ci-wine:older", "cookscodeinc/rust:base0"]
    assert "cookscodeinc/ci-python311:handmade" not in removed
    assert "Kept (in use): ['cookscodeinc/ci-wine:older']" in result.stdout
    # Still recorded: present and not removed (the in-use one stays recorded; a recorded tag already gone drops out).
    import json
    assert json.loads((tmp_path / "still.json").read_text()) == [
        "cookscodeinc/ci-wine:new", "cookscodeinc/ci-wine:old", "cookscodeinc/ci-wine:older", "cookscodeinc/rust:base1"]


def test_retain_runs_after_present_runs_and_is_a_setting() -> None:
    tasks = yaml.safe_load((ROLE / "tasks/ci_image.yml").read_text())
    retain = next(t for t in tasks if t.get("ansible.builtin.include_tasks") == "ci_image/retain.yml")
    assert "forgejo_ci_image_retain" in retain["when"] and 'forgejo_ci_image_state == "present"' in retain["when"]
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
    assert defaults["forgejo_ci_image_retain"] is True
    assert defaults["forgejo_ci_image_record_dir"].startswith("/var/lib/")


def test_guest_keeps_images_and_bases_controller_keeps_bases() -> None:
    """The guest builds the images from the bases, so it keeps both; the controller only pulls bases."""
    text = (ROLE / "tasks/ci_image/retain.yml").read_text()
    assert "__forgejo_ci_image_current.names + __forgejo_ci_image_current.bases + __forgejo_ci_image_foreign_bases" in text
    assert '__retain_keep: "{{ __forgejo_ci_image_current.bases + __forgejo_ci_image_foreign_bases }}"' in text
    # Read and written on each side, in separate files (a guest and a controller can share a filesystem in tests).
    assert text.count("/applied.json") == 2 and text.count("/applied-controller.json") == 2
