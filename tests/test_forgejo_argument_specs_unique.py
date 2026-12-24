# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every entry point and option in the forgejo role's argument specs is defined once (Ansible keeps only the last)."""

from pathlib import Path

import yaml

SPECS = Path(__file__).resolve().parents[1] / "roles/forgejo/meta/argument_specs.yml"


class UniqueKeyLoader(yaml.SafeLoader):
    pass


def _no_duplicates(loader: UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        assert key not in seen, f"duplicate key {key!r} at line {key_node.start_mark.line + 1}"
        seen.add(key)
    return loader.construct_mapping(node, deep)


UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _no_duplicates)


def test_argument_specs_have_no_duplicate_keys() -> None:
    specs = yaml.load(SPECS.read_text(encoding="utf-8"), Loader=UniqueKeyLoader)
    assert "client" in specs["argument_specs"]
