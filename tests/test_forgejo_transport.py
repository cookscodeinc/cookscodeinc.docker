# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The forgejo role's HTTP transport: the Unix-socket backend and the loopback front (entry point transport).

The templates render, for the default settings, byte for byte the units and the tmpfiles entry already running on
the Forgejo host (sha256 below, from the owner's host on 2026-12-08), so taking them over changes nothing and never
reloads systemd. The compose template keeps TCP as the default and, with forgejo_http_transport unix, carries what
the hand-made compose.override.yml carried.
"""

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/forgejo"
LIVE = {
    "socket": "993ad4532bf4c3cba777f66f7dfaa673b25e43e64a181d5fbc2b4d64980471d9",
    "service": "f79ff7bebc00c4e9aa2fd9a2cdf53129a2aa38ccf0e09de0dbad0753610f46c9",
    "backend.tmpfiles.conf": "0696bca7e9eab583418e20088338685968720316cb469cd95a9a41eaa0adb61e",
}


def load(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def render(tmp_path: Path, templates: dict[str, str], extra: dict[str, Any]) -> dict[str, str]:
    """Render role templates with the role defaults plus extra, through ansible-playbook (Ansible's own rules)."""
    defaults = load(ROLE / "defaults/main.yml")
    tasks = [
        {"ansible.builtin.template": {"src": str(ROLE / "templates" / src), "dest": str(tmp_path / name)}}
        for name, src in templates.items()
    ]
    play = [{"hosts": "localhost", "gather_facts": False, "vars": {**defaults, **extra}, "tasks": tasks}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play), encoding="utf-8")
    path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
    playbook = shutil.which("ansible-playbook", path=path)
    assert playbook, "ansible-playbook is not on PATH (install the project venv); this test never skips"
    env = dict(os.environ, PATH=path, ANSIBLE_LOCAL_TEMP=str(tmp_path / "t"), ANSIBLE_REMOTE_TEMP=str(tmp_path / "r"))
    result = subprocess.run(
        [playbook, "-c", "local", "-i", "localhost,", "-e", f"ansible_python_interpreter={sys.executable}",
         str(tmp_path / "play.yml")],
        env=env, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-2000:]
    return {name: (tmp_path / name).read_text(encoding="utf-8") for name in templates}


def test_transport_files_match_the_running_host_byte_for_byte(tmp_path: Path) -> None:
    out = render(tmp_path, {name: f"transport/{name}.j2" for name in LIVE}, {})
    for name, digest in LIVE.items():
        assert hashlib.sha256(out[name].encode()).hexdigest() == digest, name


def test_front_reaches_only_the_backend_socket() -> None:
    service = (ROLE / "templates/transport/service.j2").read_text(encoding="utf-8")
    for line in ("DynamicUser=yes", "RestrictAddressFamilies=AF_UNIX", "IPAddressDeny=any", "CapabilityBoundingSet="):
        assert line in service
    assert "ListenStream={{ forgejo_bind_ip }}:{{ forgejo_http_port }}" in (
        ROLE / "templates/transport/socket.j2"
    ).read_text(encoding="utf-8")


def test_compose_keeps_tcp_by_default_and_carries_the_unix_socket_on_request(tmp_path: Path) -> None:
    (tmp_path / "tcp").mkdir()
    (tmp_path / "unix").mkdir()
    tcp = render(tmp_path / "tcp", {"compose": "compose.yml.j2"}, {})
    unix = render(tmp_path / "unix", {"compose": "compose.yml.j2"}, {"forgejo_http_transport": "unix"})
    web_tcp = yaml.safe_load(tcp["compose"])["services"]["web"]
    web_unix = yaml.safe_load(unix["compose"])["services"]["web"]
    assert web_tcp["ports"] == ["127.0.0.1:3300:3000", "127.0.0.1:2322:2222"]
    assert "FORGEJO__server__PROTOCOL" not in web_tcp["environment"]
    assert web_unix["ports"] == ["127.0.0.1:2322:2222"]
    assert web_unix["environment"]["FORGEJO__server__PROTOCOL"] == "http+unix"
    assert web_unix["environment"]["FORGEJO__server__HTTP_ADDR"] == "/run/forgejo-backend/http.sock"
    assert web_unix["environment"]["FORGEJO__server__UNIX_SOCKET_PERMISSION"] == "660"
    assert "/run/cookscodeinc-forgejo-backend:/run/forgejo-backend" in web_unix["volumes"]


def test_transport_is_an_entry_point_with_the_shared_options() -> None:
    specs = load(ROLE / "meta/argument_specs.yml")["argument_specs"]
    assert specs["transport"]["options"] == specs["main"]["options"]
    for name in ("forgejo_http_transport", "forgejo_transport_state", "forgejo_transport_backend_dir",
                 "forgejo_transport_group", "forgejo_transport_unit", "forgejo_transport_owner_uid"):
        assert name in specs["main"]["options"], name
    tasks = (ROLE / "tasks/transport.yml").read_text(encoding="utf-8")
    assert 'daemon_reload: "{{ __forgejo_transport_units is changed }}"' in tasks
