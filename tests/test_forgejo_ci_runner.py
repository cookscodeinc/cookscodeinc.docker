# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""forgejo_ci_runner: takeover proof by rendering, and change listing.

The role must take over a guest enrolled by the earlier one-off playbooks without changing it. These tests render
the role's files (entry point "render") and the files those playbooks installed (their content expressions, copied
verbatim below) from the same values, and require them byte-identical; then require that a capacity change touches
exactly one line and is the only change the role reports. Never skips.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/forgejo"

# Values of the kind the earlier playbooks used (example addresses, names and paths).
VALUES = {
    "server_url": "http://192.0.2.65:13300/",
    "labels": ["ci-bootstrap:docker://example.invalid/forgejo:15-rootless"],
    "user": "ci-runner",
    "home": "/var/lib/example-ci-runner",
    "config": "/etc/example-ci-runner.json",
    "unit": "example-ci-runner",
    "unit_description": "Example dedicated Forgejo CI runner",
}

# The earlier one-off playbooks' content expressions, verbatim (runner enrollment), with their inputs
# mapped to VALUES.
ORIGINAL = r"""
- hosts: localhost
  gather_facts: false
  vars:
    runner_registration: {json: {uuid: "00000000-0000-0000-0000-000000000000", token: "render-placeholder"}}
  tasks:
    - ansible.builtin.copy:
        dest: "{{ out }}/runner.json"
        content: |
          {{ {'log': {'level': 'info'}, 'runner': {'capacity': 1, 'timeout': '3h', 'shutdown_timeout': '2m', 'labels': forgejo_ci_labels}, 'cache': {'enabled': false}, 'container': {'privileged': false, 'valid_volumes': [], 'docker_host': '-', 'force_pull': false}, 'server': {'connections': {'cookscodeinc': {'url': forgejo_ci_server_url, 'uuid': runner_registration.json.uuid, 'token': runner_registration.json.token}}}} | to_nice_json }}
    - ansible.builtin.copy:
        dest: "{{ out }}/runner.service"
        content: |
          [Unit]
          Description=Example dedicated Forgejo CI runner
          After=docker.service network-online.target
          Requires=docker.service
          [Service]
          User=ci-runner
          Group=ci-runner
          SupplementaryGroups=docker
          WorkingDirectory=/var/lib/example-ci-runner
          Environment=DOCKER_HOST=unix:///var/run/docker.sock
          ExecStart=/usr/local/bin/forgejo-runner daemon --config /etc/example-ci-runner.json
          Restart=on-failure
          RestartSec=5
          NoNewPrivileges=yes
          PrivateTmp=yes
          UMask=0077
          [Install]
          WantedBy=multi-user.target
"""


def role_vars(capacity: int) -> dict:
    v = VALUES
    return {
        "forgejo_ci_runner_capacity": capacity,
        "forgejo_ci_runner_labels": v["labels"],
        "forgejo_ci_runner_server_url": v["server_url"],
        "forgejo_ci_runner_connection": "cookscodeinc",
        "forgejo_ci_runner_user": v["user"],
        "forgejo_ci_runner_group": v["user"],
        "forgejo_ci_runner_runners": [
            {"name": "example-native-ci", "config": v["config"], "home": v["home"], "unit": v["unit"],
             "unit_description": v["unit_description"]}
        ],
        "forgejo_ci_runner_forgejo_host": "localhost",
        "forgejo_ci_runner_forgejo_url": "http://127.0.0.1:3000",
        "forgejo_ci_runner_admin_cli": ["forgejo"],
        "forgejo_ci_runner_admin_user": "ansible-admin",
        "forgejo_ci_runner_admin_email": "ansible-admin@example.invalid",
    }


def playbook(tmp: Path, name: str, text: str, extra: dict, ok: bool = True) -> subprocess.CompletedProcess:
    path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
    command = shutil.which("ansible-playbook", path=path)
    assert command, "ansible-playbook is not on PATH (install the project venv); this test never skips"
    (tmp / f"{name}.yml").write_text(text, encoding="utf-8")
    (tmp / f"{name}.json").write_text(json.dumps(extra), encoding="utf-8")
    env = dict(os.environ, ANSIBLE_COLLECTIONS_PATH=str(tmp / "coll"), ANSIBLE_LOCAL_TEMP=str(tmp / "atmp"), PATH=path,
               ANSIBLE_NOCOLOR="1")
    result = subprocess.run(
        [command, "-i", "localhost,", "-c", "local", "-e", f"@{tmp / name}.json", str(tmp / f"{name}.yml")],
        env=env, capture_output=True, text=True, check=False,
    )
    if ok:
        assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-2000:]
    return result


def render(tmp: Path, capacity: int) -> Path:
    out = tmp / f"role-{capacity}"
    out.mkdir()
    text = yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": [
        {"ansible.builtin.include_role": {"name": "cookscodeinc.docker.forgejo", "tasks_from": "ci_runner/render"}}]}])
    playbook(tmp, f"render-{capacity}", text, dict(role_vars(capacity), forgejo_ci_runner_render_dir=str(out)))
    return out


def setup(tmp_path: Path) -> None:
    coll = tmp_path / "coll/ansible_collections/cookscodeinc"
    coll.mkdir(parents=True)
    (coll / "docker").symlink_to(ROOT)


def test_takeover_renders_the_installed_files_byte_for_byte(tmp_path: Path) -> None:
    setup(tmp_path)
    original = tmp_path / "original"
    original.mkdir()
    playbook(tmp_path, "original", ORIGINAL, {
        "out": str(original), "forgejo_ci_labels": VALUES["labels"], "forgejo_ci_server_url": VALUES["server_url"]})
    role = render(tmp_path, 1)
    pairs = {"runner.json": "example-ci-runner.json", "runner.service": "example-ci-runner.service"}
    for old, new in pairs.items():
        assert (role / new).read_bytes() == (original / old).read_bytes(), new


def test_capacity_changes_one_line_only(tmp_path: Path) -> None:
    setup(tmp_path)
    one, two = render(tmp_path, 1), render(tmp_path, 2)
    assert (one / "example-ci-runner.service").read_bytes() == (two / "example-ci-runner.service").read_bytes()
    before = (one / "example-ci-runner.json").read_text().splitlines()
    after = (two / "example-ci-runner.json").read_text().splitlines()
    assert [(a, b) for a, b in zip(before, after, strict=True) if a != b] == [('        "capacity": 1,', '        "capacity": 2,')]
    assert json.loads((two / "example-ci-runner.json").read_text())["runner"]["capacity"] == 2


def test_change_listing_names_only_the_capacity(tmp_path: Path) -> None:
    """compose.yml reports runner.capacity against a live configuration that differs only there, nothing else."""
    setup(tmp_path)
    live = json.loads((render(tmp_path, 1) / "example-ci-runner.json").read_text())
    report = tmp_path / "changes.json"
    tasks = [
        {"ansible.builtin.include_role": {"name": "cookscodeinc.docker.forgejo", "tasks_from": "ci_runner/render"},
         "vars": {"forgejo_ci_runner_render_dir": str(tmp_path)}},
        {"ansible.builtin.set_fact": {"__forgejo_ci_runner_live_config": live,
                                      "__runner": "{{ __forgejo_ci_runner_plan[0] }}"}},
        {"ansible.builtin.include_role": {"name": "cookscodeinc.docker.forgejo",
                                          "tasks_from": "ci_runner/guest/compose.yml"}},
        {"ansible.builtin.copy": {"dest": str(report), "content": "{{ __forgejo_ci_runner_changes | to_json }}",
                                  "mode": "0600"}},
    ]
    text = yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": tasks}])
    playbook(tmp_path, "changes", text, role_vars(2))
    assert json.loads(report.read_text()) == ["runner.capacity"]
    playbook(tmp_path, "same", text, role_vars(1))
    assert json.loads(report.read_text()) == []


def test_job_env_adds_runner_envs_and_is_listed_as_a_change(tmp_path: Path) -> None:
    """forgejo_ci_runner_job_env lands in runner.envs only, and an existing runner reports it as runner.envs."""
    setup(tmp_path)
    live = json.loads((render(tmp_path, 1) / "example-ci-runner.json").read_text())
    assert "envs" not in live["runner"]
    env = {"COOKSCODEINC_FORGEJO_URL": "http://192.0.2.65:13300", "COOKSCODEINC_CLA_ACCOUNTS": '{"allowlist": []}'}
    report = tmp_path / "changes.json"
    config = tmp_path / "config.json"
    tasks = [
        {"ansible.builtin.include_role": {"name": "cookscodeinc.docker.forgejo", "tasks_from": "ci_runner/render"},
         "vars": {"forgejo_ci_runner_render_dir": str(tmp_path)}},
        {"ansible.builtin.set_fact": {"__forgejo_ci_runner_live_config": live,
                                      "__runner": "{{ __forgejo_ci_runner_plan[0] }}"}},
        {"ansible.builtin.include_role": {"name": "cookscodeinc.docker.forgejo",
                                          "tasks_from": "ci_runner/guest/compose.yml"}},
        {"ansible.builtin.copy": {"dest": str(report), "content": "{{ __forgejo_ci_runner_changes | to_json }}",
                                  "mode": "0600"}},
        {"ansible.builtin.copy": {"dest": str(config), "mode": "0600",
                                  "content": "{{ __forgejo_ci_runner_config.runner | to_json }}"}},
    ]
    text = yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": tasks}])
    playbook(tmp_path, "envs", text, dict(role_vars(1), forgejo_ci_runner_job_env=env))
    assert json.loads(report.read_text()) == ["runner.envs"]
    runner = json.loads(config.read_text())
    assert runner["envs"] == env
    assert {k: v for k, v in runner.items() if k != "envs"} == live["runner"]


FLATPAK_RUNNER = {"name": "example-flatpak-ci", "privileged": True, "capacity": 1,
                  "labels": ["example-flatpak:docker://example.invalid/flatpak:50"],
                  "config": "/etc/example-flatpak-runner.json", "home": "/var/lib/example-flatpak-runner",
                  "unit": "example-flatpak-runner"}


def render_with(tmp: Path, name: str, runners: list, ok: bool = True) -> tuple[Path, subprocess.CompletedProcess]:
    out = tmp / name
    out.mkdir()
    text = yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": [
        {"ansible.builtin.include_role": {"name": "cookscodeinc.docker.forgejo", "tasks_from": "ci_runner/render"}}]}])
    extra = dict(role_vars(2), forgejo_ci_runner_render_dir=str(out),
                 forgejo_ci_runner_runners=role_vars(2)["forgejo_ci_runner_runners"] + runners)
    return out, playbook(tmp, name, text, extra, ok)


def test_a_privileged_runner_changes_only_its_own_configuration(tmp_path: Path) -> None:
    """The existing runner renders byte for byte as before; only the added runner's containers are privileged."""
    setup(tmp_path)
    before = (render(tmp_path, 2) / "example-ci-runner.json").read_bytes()
    out, _ = render_with(tmp_path, "with-flatpak", [FLATPAK_RUNNER])
    assert (out / "example-ci-runner.json").read_bytes() == before
    ordinary = json.loads(before)
    assert ordinary["container"]["privileged"] is False
    flatpak = json.loads((out / "example-flatpak-runner.json").read_text())
    assert flatpak["container"]["privileged"] is True
    assert flatpak["runner"]["labels"] == FLATPAK_RUNNER["labels"]
    assert flatpak["container"]["valid_volumes"] == []


def test_a_privileged_runner_may_not_share_a_label(tmp_path: Path) -> None:
    """An ordinary job must never be able to land in a privileged container."""
    setup(tmp_path)
    shared = dict(FLATPAK_RUNNER, labels=["ci-bootstrap:docker://example.invalid/other:1"])
    _, result = render_with(tmp_path, "shared", [shared], ok=False)
    assert result.returncode != 0
    assert "answered by a privileged and an unprivileged runner: ci-bootstrap" in result.stdout
    _, result = render_with(tmp_path, "not-bool", [dict(FLATPAK_RUNNER, privileged="yes")], ok=False)
    assert result.returncode != 0
    assert "privileged true or false" in result.stdout
