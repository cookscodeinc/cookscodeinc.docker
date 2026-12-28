# SPDX-FileCopyrightText: Copyright © 2026, Cook's Code, Inc.
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Paperclip's provider for Kubernetes and its way to the cluster: off by default, pinned, and nothing opened to others."""

import json
import re
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, StrictUndefined

from test_paperclip_role import ROLE, render as compose

PLUGINS = ROLE / "files/plugins"
SOCKETS = {"paperclip_model_socket_dir": "/run/gateway", "paperclip_cluster_socket_dir": "/run/cluster-door"}


def proxy(**settings: str) -> str:
    values = yaml.safe_load((ROLE / "defaults/main.yml").read_text()) | settings
    env = Environment(undefined=StrictUndefined, autoescape=False, trim_blocks=True)
    return env.from_string((ROLE / "templates/model.conf.j2").read_text()).render(values)


def with_workers(**settings: object) -> dict:
    # The helper of the role's own test knows the paths the role always has.
    text = (ROLE / "templates/compose.yml.j2").read_text()
    values = yaml.safe_load((ROLE / "defaults/main.yml").read_text()) | settings
    values["paperclip_directory"] = {"data": "/opt/paperclip/data", "plugins": "/opt/paperclip/plugins"}
    values["paperclip_file"] = {name: f"/opt/paperclip/{name}" for name in ("secrets", "ingress", "model")}
    env = Environment(undefined=StrictUndefined, autoescape=False, trim_blocks=True)
    env.filters |= {"to_json": json.dumps, "bool": bool}
    return yaml.safe_load(env.from_string(text).render(values))["services"]


def test_off_by_default() -> None:
    services = compose()["services"]
    assert set(services) == {"paperclip", "ingress"}
    assert services["paperclip"]["volumes"] == ["/opt/paperclip/data:/paperclip"]


def test_the_way_to_the_cluster_has_room_for_many_calls_at_once() -> None:
    """A call holds two connections: Paperclip's and the one to the socket. 64 of them were too few for fifteen tasks; a
    container starts with a limit of 1024 open files."""
    (room,) = re.findall(r"worker_connections (\d+);", proxy(**SOCKETS))
    assert 15 * 8 * 2 <= int(room) < 1000


def test_the_way_to_the_cluster_brings_the_provider_read_only() -> None:
    mount = "/opt/paperclip/plugins:/plugins:ro"
    assert mount in with_workers(paperclip_cluster_socket_dir="/run/cluster-door")["paperclip"]["volumes"]
    assert mount not in with_workers(paperclip_model_socket_dir="/run/gateway")["paperclip"]["volumes"]


@pytest.mark.parametrize("name", sorted(SOCKETS))
def test_one_proxy_for_either_way(name: str) -> None:
    model = with_workers(**{name: SOCKETS[name]})["model"]
    assert model["network_mode"] == "service:paperclip" and "ports" not in model
    assert len(model["volumes"]) == 2 and model["volumes"][1].startswith(SOCKETS[name] + ":")
    config = proxy(**{name: SOCKETS[name]})
    assert ("stream {" in config) == (name == "paperclip_cluster_socket_dir")
    assert ("http {" in config) == (name == "paperclip_model_socket_dir")
    assert config.count("{") == config.count("}")


def test_the_ways_are_for_paperclip_alone() -> None:
    listeners = [line.split()[1] for line in proxy(**SOCKETS).splitlines() if line.strip().startswith("listen ")]
    assert sorted(listeners) == ["127.0.0.1:3188;", "127.0.0.1:6443;"]


def test_every_package_is_pinned_and_none_runs_a_script() -> None:
    wanted = json.loads((PLUGINS / "package.json").read_text())["dependencies"]
    packages = json.loads((PLUGINS / "package-lock.json").read_text())["packages"]
    assert packages.pop("")["dependencies"] == wanted
    for name, one in packages.items():
        assert one["resolved"].startswith("https://registry.npmjs.org/"), name
        assert one["integrity"].startswith("sha512-") and not one.get("hasInstallScript"), name
    tasks = yaml.safe_load((ROLE / "tasks/configure/04_plugins.yml").read_text())
    command = tasks[-1]["block"][0]["ansible.builtin.command"]["argv"]
    assert command[command.index("ci") + 1] == "--ignore-scripts" and "--cap-drop=ALL" in command


def test_the_provider_names_its_work_folder_in_both_places() -> None:
    tasks = yaml.safe_load((ROLE / "tasks/configure/04_plugins.yml").read_text())
    change = next(one for one in tasks[-1]["block"] if "ansible.builtin.replace" in one)
    words = change["ansible.builtin.replace"]
    before = "  const a = {\n    nativeFileSyncUnsupported: x,\n  };\n  const b = {\n      nativeFileSyncUnsupported: y,\n  };\n"
    after, times = re.subn(words["regexp"], words["replace"], before, flags=re.MULTILINE)
    assert times == 2 and after.count('remoteCwd: "/workspace",') == 2
    assert "2 replacements made" in change["failed_when"]
