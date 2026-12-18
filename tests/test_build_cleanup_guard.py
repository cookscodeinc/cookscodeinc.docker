# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every role cleans up what it creates (decided; card 906): the creator removes what it no longer needs.

- A one-off container (detach: false) is removed when it ends (cleanup: true, or auto_remove: true).
- A role that builds an image (docker_image with source: build, or docker_image_build) also removes the builds it
  replaces, in a task file named superseded.yml that its install includes.
Compose builds are cleaned by cookscodeinc.utils.container_engine, which every compose role here deploys through.
"""

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONTAINER = ("community.docker.docker_container", "docker_container")
IMAGE = ("community.docker.docker_image", "docker_image")
IMAGE_BUILD = ("community.docker.docker_image_build", "docker_image_build")
NESTED = ("block", "rescue", "always")


def tasks(node: Any):
    if isinstance(node, list):
        for item in node:
            yield from tasks(item)
    elif isinstance(node, dict):
        yield node
        for key in NESTED:
            if key in node:
                yield from tasks(node[key])


def role_tasks() -> dict[str, list[tuple[Path, dict]]]:
    found: dict[str, list[tuple[Path, dict]]] = {}
    for path in sorted((ROOT / "roles").glob("*/tasks/**/*.yml")):
        role = path.relative_to(ROOT / "roles").parts[0]
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or []
        found.setdefault(role, []).extend((path, task) for task in tasks(data))
    return found


def test_one_off_containers_are_removed_when_they_end() -> None:
    left = []
    for role, items in role_tasks().items():
        for path, task in items:
            for key in CONTAINER:
                spec = task.get(key)
                if isinstance(spec, dict) and str(spec.get("detach", True)).lower() == "false":
                    if not (spec.get("cleanup") is True or spec.get("auto_remove") is True):
                        left.append(f"{path.relative_to(ROOT)}: {task.get('name')}")
    assert not left, f"one-off containers must set cleanup: true: {left}"


def test_roles_that_build_images_remove_the_builds_they_replace() -> None:
    missing = []
    for role, items in role_tasks().items():
        builds = any(
            any(isinstance(task.get(key), dict) and task[key].get("source") == "build" for key in IMAGE)
            or any(key in task for key in IMAGE_BUILD)
            for _, task in items
        )
        if not builds:
            continue
        superseded = ROOT / "roles" / role / "tasks/configure/superseded.yml"
        included = any("configure/superseded.yml" in str(task.get("ansible.builtin.include_tasks", ""))
                       for _, task in items)
        if not (superseded.is_file() and included):
            missing.append(role)
    assert not missing, f"roles that build images must include tasks/configure/superseded.yml: {missing}"
