# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only CI log relay, exercised against a fixture actions_log tree."""

import io
import json
import runpy
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / "roles" / "forgejo" / "files"
RELAY = runpy.run_path(str(FILES / "ci_log_relay.py"), run_name="relay_under_test")
ALLOWED = "cookscodeinc/bin-scripts"


def write_log(
    root: Path, repository: str, task: int, text: str, suffix: str = ".log"
) -> Path:
    path = root.joinpath(*repository.split("/"), f"{task % 256:02x}", f"{task}{suffix}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def setup(tmp_path: Path) -> dict[str, Any]:
    root = tmp_path / "actions_log"
    root.mkdir()
    # Fake decompressor: the fixture ".zst" files hold plain text.
    fake = tmp_path / "fake-zstd"
    fake.write_text("#!/bin/sh\nexec cat\n", encoding="utf-8")
    fake.chmod(0o755)
    config_file = tmp_path / "config.json"
    config_file.write_text(
        json.dumps(
            {
                "log_root": str(root),
                "repositories": [ALLOWED],
                "max_bytes": 2048,
                "zstd": str(fake),
            }
        ),
        encoding="utf-8",
    )
    return {"root": root, "config": RELAY["load_config"](config_file)}


def ask(config: dict[str, Any], request: Any) -> dict[str, Any]:
    raw = request if isinstance(request, bytes) else json.dumps(request).encode()
    out = io.BytesIO()
    RELAY["serve"](io.BytesIO(raw + b"\n"), out, config)
    return json.loads(out.getvalue())


def test_serves_a_plain_log_at_forgejos_path(setup: dict[str, Any]) -> None:
    write_log(setup["root"], ALLOWED, 435, "2026-12-06T10:02:37Z ok\n")
    assert (setup["root"] / "cookscodeinc/bin-scripts/b3/435.log").is_file()
    result = ask(setup["config"], {"repository": ALLOWED, "task": 435})
    assert result == {
        "ok": True,
        "repository": ALLOWED,
        "task": 435,
        "bytes": 24,
        "truncated": False,
        "log": "2026-12-06T10:02:37Z ok\n",
    }


def test_compressed_log_is_preferred_and_decompressed(setup: dict[str, Any]) -> None:
    write_log(setup["root"], ALLOWED, 7, "plain\n")
    write_log(setup["root"], ALLOWED, 7, "from zstd\n", ".log.zst")
    assert (
        ask(setup["config"], {"repository": ALLOWED, "task": 7})["log"] == "from zstd\n"
    )


def test_long_logs_return_the_tail(setup: dict[str, Any]) -> None:
    write_log(setup["root"], ALLOWED, 9, "x" * 5000 + "END\n")
    result = ask(setup["config"], {"repository": ALLOWED, "task": 9})
    assert result["truncated"] is True
    assert result["bytes"] == 5004
    assert len(result["log"]) == 2048
    assert result["log"].endswith("END\n")


@pytest.mark.parametrize(
    ("request_body", "error"),
    [
        (
            {"repository": "jcook3701/private", "task": 1},
            "repository is not available to the agent",
        ),
        ({"repository": ALLOWED, "task": 0}, "task must be a positive integer"),
        ({"repository": ALLOWED, "task": True}, "task must be a positive integer"),
        ({"repository": ALLOWED, "task": "1"}, "task must be a positive integer"),
        ({"repository": ALLOWED, "task": 2**60}, "task must be a positive integer"),
        (
            {"repository": ALLOWED, "task": 1, "path": "/etc"},
            "request must contain exactly repository and task",
        ),
        (
            {"repository": "../" + ALLOWED, "task": 1},
            "repository is not available to the agent",
        ),
        (b"not json", "request is not JSON"),
        (b"{" + b" " * 5000 + b"}", "request too large"),
    ],
)
def test_refuses_bad_requests(
    setup: dict[str, Any], request_body: Any, error: str
) -> None:
    assert ask(setup["config"], request_body) == {"ok": False, "error": error}


def test_unlisted_repository_logs_stay_unreachable(setup: dict[str, Any]) -> None:
    write_log(setup["root"], "jcook3701/private", 5, "secret\n")
    result = ask(setup["config"], {"repository": "jcook3701/private", "task": 5})
    assert result["ok"] is False
    # The same task number under the allowed repository is a different file.
    assert ask(setup["config"], {"repository": ALLOWED, "task": 5})["ok"] is False


def test_missing_or_running_job_is_reported(setup: dict[str, Any]) -> None:
    result = ask(setup["config"], {"repository": ALLOWED, "task": 99})
    assert result == {"ok": False, "error": RELAY["NOT_STORED"]}
    assert "still running" in RELAY["NOT_STORED"]


def test_symbolic_links_are_never_followed(
    setup: dict[str, Any], tmp_path: Path
) -> None:
    root = setup["root"]
    other = write_log(root, "jcook3701/private", 3, "secret\n")
    owner = root / "cookscodeinc"
    owner.mkdir()
    (owner / "bin-scripts").symlink_to(other.parent.parent)
    result = ask(setup["config"], {"repository": ALLOWED, "task": 3})
    assert result == {"ok": False, "error": "log path is not a plain directory"}
    shutil.rmtree(owner)
    leaf_dir = root / "cookscodeinc/bin-scripts/03"
    leaf_dir.mkdir(parents=True)
    (leaf_dir / "3.log").symlink_to(other)
    assert ask(setup["config"], {"repository": ALLOWED, "task": 3}) == {
        "ok": False,
        "error": "log is not a plain file",
    }


def test_missing_storage_is_reported(tmp_path: Path) -> None:
    config = {
        "log_root": tmp_path / "absent",
        "repositories": {ALLOWED},
        "max_bytes": 2048,
        "zstd": "true",
    }
    assert ask(config, {"repository": ALLOWED, "task": 1}) == {
        "ok": False,
        "error": "log storage is unavailable",
    }


@pytest.mark.parametrize(
    "change",
    [
        {"log_root": "relative/path"},
        {"log_root": "/srv/../etc"},
        {"repositories": []},
        {"repositories": ["no-slash"]},
        {"repositories": ["owner/../x"]},
        {"max_bytes": 10},
        {"max_bytes": 64 * 1024 * 1024},
    ],
)
def test_rejects_unsafe_configuration(tmp_path: Path, change: dict[str, Any]) -> None:
    config = {
        "log_root": "/srv/actions_log",
        "repositories": [ALLOWED],
        "max_bytes": 4096,
    }
    config.update(change)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(ValueError):
        RELAY["load_config"](path)


def test_validate_mode_and_audit_line(setup: dict[str, Any], tmp_path: Path) -> None:
    write_log(setup["root"], ALLOWED, 11, "hello\n")
    config_file = tmp_path / "config.json"
    assert RELAY["main"](["relay", "--validate", str(config_file)]) == 0
    process = subprocess.run(
        ["python3", "-I", str(FILES / "ci_log_relay.py"), str(config_file)],
        input=json.dumps({"repository": ALLOWED, "task": 11}).encode() + b"\n",
        capture_output=True,
        check=True,
    )
    assert json.loads(process.stdout)["log"] == "hello\n"
    audit = json.loads(process.stderr)
    assert audit == {"repository": ALLOWED, "task": 11, "ok": True, "bytes": 6}
    assert "hello" not in process.stderr.decode()


@pytest.mark.skipif(shutil.which("zstd") is None, reason="zstd is not installed")
def test_real_zstd_log(tmp_path: Path) -> None:
    root = tmp_path / "actions_log"
    plain = write_log(root, ALLOWED, 300, "compressed line\n")
    subprocess.run(["zstd", "-q", "--rm", str(plain)], check=True)
    config = {
        "log_root": root,
        "repositories": {ALLOWED},
        "max_bytes": 2048,
        "zstd": shutil.which("zstd"),
    }
    assert (
        ask(config, {"repository": ALLOWED, "task": 300})["log"] == "compressed line\n"
    )


def test_configuration_template_renders_a_valid_config(tmp_path: Path) -> None:
    jinja2 = pytest.importorskip("jinja2")
    templates = ROOT / "roles" / "forgejo" / "templates"
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(templates)))
    env.filters["to_nice_json"] = lambda value, indent=4: json.dumps(
        value, indent=indent, sort_keys=True
    )
    rendered = env.get_template("ci-log-relay-config.json.j2").render(
        forgejo_ci_log_relay_root="/srv/forgejo/actions_log",
        forgejo_ci_log_relay_max_bytes="1048576",
        forgejo_agent_repositories=[
            {"namespace": "cookscodeinc", "repository": "bin-scripts"},
            {"namespace": "jcook3701", "repository": "ansible-config"},
        ],
    )
    path = tmp_path / "config.json"
    path.write_text(rendered, encoding="utf-8")
    config = RELAY["load_config"](path)
    assert config["repositories"] == {
        "cookscodeinc/bin-scripts",
        "jcook3701/ansible-config",
    }
    assert config["max_bytes"] == 1048576


def test_units_are_hardened_and_scoped() -> None:
    templates = ROOT / "roles" / "forgejo" / "templates"
    service = (templates / "cookscodeinc-forgejo-ci-logs@.service.j2").read_text(
        encoding="utf-8"
    )
    for setting in (
        "PrivateNetwork=yes",
        "ProtectSystem=strict",
        "ReadOnlyPaths=/",
        "NoNewPrivileges=yes",
        "CapabilityBoundingSet=CAP_DAC_READ_SEARCH",
        "StandardInput=socket",
    ):
        assert setting in service
    socket_unit = (templates / "cookscodeinc-forgejo-ci-logs.socket.j2").read_text(
        encoding="utf-8"
    )
    assert "SocketMode=0660" in socket_unit
    assert "Accept=yes" in socket_unit
    assert (
        "ListenStream={{ forgejo_agent_host_home }}/.forgejo-ci-logs.sock"
        in socket_unit
    )
    assert "SocketGroup={{ forgejo_agent_host_user }}" in socket_unit
