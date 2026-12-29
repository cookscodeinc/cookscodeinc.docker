# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline checks for the forgejo role's maintenance_token entry point."""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/forgejo"
ENTRY = ROLE / "tasks/maintenance_token"
PARTS = ("token.yml", "issue.yml", "state/install.yml", "state/uninstall.yml")


def load(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def tasks(part: str) -> dict[str, dict[str, Any]]:
    return {task["name"]: task for task in load(ENTRY / part)}


def test_entry_point_has_its_files_settings_and_states() -> None:
    """The entry point exists, has an argument spec and a guide, and dispatches present / absent / teardown."""
    for part in PARTS:
        assert (ENTRY / part).is_file(), part
    specs = load(ROLE / "meta/argument_specs.yml")["argument_specs"]
    assert "maintenance_token" in specs
    options = specs["main"]["options"]
    assert options["forgejo_maintenance_token_state"]["choices"] == ["present", "absent", "teardown"]
    defaults = load(ROLE / "defaults/main.yml")
    names = {name for name in defaults if name.startswith("forgejo_maintenance_token_")}
    assert names == {name for name in options if name.startswith("forgejo_maintenance_token_")}
    for name in names:
        assert options[name]["default"] == defaults[name], name
    main = (ROLE / "tasks/maintenance_token.yml").read_text(encoding="utf-8")
    assert "maintenance_token/state/install.yml" in main and "maintenance_token/state/uninstall.yml" in main
    assert '["absent", "teardown"]' in main
    assert "docs/maintenance_token.md" in (ROLE / "README.md").read_text(encoding="utf-8")
    assert (ROLE / "docs/maintenance_token.md").is_file()


def test_defaults_are_neutral_and_off() -> None:
    """Nothing is issued until a site turns it on and names the file and its owner."""
    defaults = load(ROLE / "defaults/main.yml")
    assert defaults["forgejo_maintenance_token_state"] == "absent"
    assert defaults["forgejo_maintenance_token_name"] == "maintenance"
    assert defaults["forgejo_maintenance_token_scopes"] == ["write:repository"]
    for name in ("file", "owner", "url", "admin_user", "admin_email"):
        assert defaults[f"forgejo_maintenance_token_{name}"] == "", name
    assert defaults["forgejo_maintenance_token_cli"] == []
    for path in [ROLE / "tasks/maintenance_token.yml", ROLE / "docs/maintenance_token.md", *ENTRY.rglob("*.yml")]:
        text = path.read_text(encoding="utf-8")
        for word in ("192.168.", "10.0.0.", "/home/"):
            assert word not in text, f"{path.relative_to(ROOT)}: {word}"


def test_present_needs_an_absolute_file_and_an_owner() -> None:
    """The preflight refuses present while the file or the owner is empty, or the path is not absolute."""
    preflight = load(ROLE / "tasks/maintenance_token.yml")[0]
    that = preflight["ansible.builtin.assert"]["that"]
    assert 'forgejo_maintenance_token_state != "present" or forgejo_maintenance_token_file is match("^/.+[^/]$")' in that
    assert 'forgejo_maintenance_token_state != "present" or forgejo_maintenance_token_owner | length > 0' in that


def test_the_session_is_opened_and_always_closed() -> None:
    """The administrator session is opened first and closed in the always part, also after a failure."""
    main = load(ROLE / "tasks/maintenance_token.yml")
    opened, managed = main[1], main[2]
    assert opened["ansible.builtin.include_tasks"]["file"] == "admin_session.yml"
    assert opened["vars"]["forgejo_admin_session_state"] == "present"
    closed = managed["always"][-1]
    assert closed["ansible.builtin.include_tasks"]["file"] == "admin_session.yml"
    assert "'teardown' if forgejo_maintenance_token_state == 'teardown' else 'absent'" in (
        closed["vars"]["forgejo_admin_session_state"]
    )
    uri = managed["module_defaults"]["ansible.builtin.uri"]
    assert uri["url_password"] == "{{ forgejo_admin_session_password }}" and uri["force_basic_auth"] is True


def test_no_task_that_carries_the_value_logs_it() -> None:
    """Every task that sees the token's value or the session password has no_log."""
    for part in PARTS:
        for name, task in tasks(part).items():
            text = yaml.safe_dump(task)
            if "ansible.builtin.uri" in task or "__forgejo_maintenance_token_issued" in text:
                assert task.get("no_log") is True, f"{part}: {name}"
    forget = load(ROLE / "tasks/maintenance_token.yml")[2]["always"][0]
    assert forget["ansible.builtin.set_fact"] == {"__forgejo_maintenance_token_issued": {}}
    assert forget["no_log"] is True


def test_present_revokes_issues_and_writes_a_private_file() -> None:
    """present revokes the old tokens before it issues one, and the file is the owner's alone."""
    install = load(ENTRY / "state/install.yml")
    assert install[0]["ansible.builtin.include_tasks"] == "maintenance_token/token.yml"
    assert install[1]["ansible.builtin.include_tasks"] == "maintenance_token/issue.yml"
    steps = tasks("state/install.yml")
    written = steps["Write the token file"]
    copy = written["ansible.builtin.copy"]
    assert copy["content"] == "{{ __forgejo_maintenance_token_issued.json.sha1 }}\n"
    assert copy["dest"] == "{{ forgejo_maintenance_token_file }}"
    assert copy["mode"] == "0600"
    assert copy["owner"] == "{{ forgejo_maintenance_token_owner }}"
    assert copy["group"] == "{{ getent_passwd[forgejo_maintenance_token_owner][2] }}"
    assert steps["Read the owner's primary group"]["ansible.builtin.getent"] == {
        "database": "passwd",
        "key": "{{ forgejo_maintenance_token_owner }}",
    }
    assert written["become"] is True
    folder = steps["Create the folder of the token file"]
    assert folder["ansible.builtin.file"]["mode"] == "0700"
    assert folder["when"] == "not __forgejo_maintenance_token_folder.stat.exists"
    issue = tasks("issue.yml")["Issue the maintenance token"]["ansible.builtin.uri"]
    assert issue["method"] == "POST" and issue["status_code"] == 201
    assert issue["body"]["scopes"] == "{{ forgejo_maintenance_token_scopes }}"
    assert issue["body"]["name"].startswith("{{ forgejo_maintenance_token_name }}-")
    assert "length != 1" in steps["Accept: exactly one maintenance token exists"]["failed_when"]


def test_absent_revokes_and_removes_the_file() -> None:
    """absent and teardown revoke every token whose name starts with the name, and remove the file."""
    uninstall = load(ENTRY / "state/uninstall.yml")
    assert uninstall[0]["ansible.builtin.include_tasks"] == "maintenance_token/token.yml"
    steps = tasks("state/uninstall.yml")
    removed = steps["Remove the token file"]
    assert removed["ansible.builtin.file"] == {"path": "{{ forgejo_maintenance_token_file }}", "state": "absent"}
    assert "length != 0" in steps["Accept: no maintenance token is left"]["failed_when"]
    revoke = tasks("token.yml")["Revoke the maintenance tokens"]
    assert revoke["ansible.builtin.uri"]["method"] == "DELETE"
    assert "selectattr('name', 'match', __forgejo_maintenance_token_managed)" in revoke["loop"]
    managed = load(ROLE / "vars/main.yml")["__forgejo_maintenance_token_managed"]
    assert managed == "^{{ forgejo_maintenance_token_name | regex_escape }}"


def test_playbook_syntax(tmp_path: Path) -> None:
    """The entry point loads in a playbook."""
    collections = tmp_path / "ansible_collections/cookscodeinc"
    collections.mkdir(parents=True)
    (collections / "docker").symlink_to(ROOT)
    playbook = tmp_path / "play.yml"
    include = {"name": "cookscodeinc.docker.forgejo", "tasks_from": "maintenance_token"}
    playbook.write_text(
        yaml.safe_dump([{"hosts": "all", "gather_facts": False, "tasks": [{"ansible.builtin.include_role": include}]}]),
        encoding="utf-8",
    )
    path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
    playbook_cmd = shutil.which("ansible-playbook", path=path)
    assert playbook_cmd, "ansible-playbook is not on PATH (install the project venv); this test never skips"
    env = dict(os.environ, ANSIBLE_COLLECTIONS_PATH=str(tmp_path), ANSIBLE_LOCAL_TEMP=str(tmp_path / "tmp"), PATH=path)
    result = subprocess.run(
        [playbook_cmd, "-i", "localhost,", "--syntax-check", str(playbook)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
