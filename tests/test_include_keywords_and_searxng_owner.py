"""Includes carry no task keywords Ansible refuses on them, and SearXNG's own files keep the image's owner."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
# Refused on include_role and include_tasks at run time; they belong under "apply".
REFUSED = {"become", "become_user", "become_method", "delegate_to", "environment"}


class Loader(yaml.SafeLoader):
    """Read task files that hold Ansible's own tags."""


Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def tasks(node: Any) -> Iterator[dict[str, Any]]:
    for item in node if isinstance(node, list) else []:
        yield item
        for key in (
            "block",
            "rescue",
            "always",
            "tasks",
            "pre_tasks",
            "post_tasks",
            "handlers",
        ):
            yield from tasks(item.get(key))


def test_includes_have_no_refused_keywords() -> None:
    files = [*ROOT.glob("roles/*/tasks/**/*.yml"), *ROOT.glob("roles/*/handlers/*.yml")]
    files += ROOT.glob("playbooks/**/*.yml")
    found = [
        f"{path.relative_to(ROOT)}: {task.get('name')}: {sorted(REFUSED & set(task))}"
        for path in files
        for task in tasks(yaml.load(path.read_text(), Loader))
        if {key.rsplit(".", 1)[-1] for key in task} & {"include_role", "include_tasks"}
        and REFUSED & set(task)
    ]
    assert found == []


def test_searxng_leaves_the_owner_of_what_the_image_takes() -> None:
    seed = yaml.load(
        (ROOT / "roles/searxng/tasks/configure/01_seed.yml").read_text(), Loader
    )
    by_path = {
        module.get("path") or module.get("dest"): module
        for task in seed
        for key, module in task.items()
        if key in ("ansible.builtin.file", "ansible.builtin.template")
    }
    for name in (
        "directory_config",
        "directory_cache",
        "file_settings",
        "file_limiter",
    ):
        group, key = name.split("_")
        module = by_path[f"{{{{ searxng_{group}.{key} }}}}"]
        assert "owner" not in module and "group" not in module, name
