# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Test the hosted Compose fixture and smoke script without a local daemon."""

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tests/smoke_operations_compose.sh"
FIXTURE = ROOT / "tests/fixtures/operations_policy/runtime-compose.yml"


def test_fixed_runtime_fixture() -> None:
    data = yaml.safe_load(FIXTURE.read_text())
    assert set(data) == {"services"}
    assert set(data["services"]) == {"probe"}
    probe = data["services"]["probe"]
    ingress = yaml.safe_load((ROOT / "roles/paperclip/defaults/main.yml").read_text())
    assert probe["image"] == ingress["paperclip_ingress_image"]
    assert probe["user"] == "20001:20001"
    assert probe["read_only"] is True
    assert probe["network_mode"] == "none"
    assert probe["cap_drop"] == ["ALL"]
    assert probe["security_opt"] == ["no-new-privileges:true"]
    assert probe["mem_limit"] == "128m"
    assert probe["cpus"] == 0.5
    assert probe["pids_limit"] == 64
    assert set(probe) == {
        "image",
        "user",
        "read_only",
        "network_mode",
        "cap_drop",
        "security_opt",
        "mem_limit",
        "cpus",
        "pids_limit",
        "tmpfs",
        "entrypoint",
        "command",
    }
    assert probe["tmpfs"] == ["/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777"]
    assert probe["entrypoint"] == ["/bin/sh", "-ec"]
    assert "$$(id -u)" in probe["command"][0]


# This mock implements only the exact expected command sequence. It never
# invokes a container engine or accesses a socket.
MOCK = r"""
import json
import os
import sys
from pathlib import Path

root = Path(os.environ["FIXTURE_ROOT"])
mode = os.environ["FIXTURE_MODE"]
args = sys.argv[1:]
state = root / "container"
project = root / "project"
with (root / "calls").open("a") as log:
    log.write(json.dumps(args) + "\n")

if args[0] == "compose":
    name = args[args.index("-p") + 1]
    if project.exists():
        assert project.read_text() == name
    else:
        project.write_text(name)
    command = args[args.index("-f") + 2]
    if command in ("config", "pull"):
        pass
    elif command == "up":
        state.touch()
        if mode == "up_failed":
            sys.exit(42)
    elif command == "ps":
        assert state.exists()
        print("a" * 64)
    elif command == "down":
        if mode == "down_failed":
            sys.exit(43)
        if mode != "leftover":
            state.unlink(missing_ok=True)
    else:
        sys.exit(98)
elif args[0] in ("ps", "network", "volume"):
    assert "--filter" in args
    assert args[-1].startswith("label=com.docker.compose.project=operations-smoke-")
    if mode == "lookup_failed":
        sys.exit(44)
    if args[0] == "ps" and (state.exists() or mode == "collision"):
        print("a" * 64)
elif args[0] == "inspect":
    assert args[-1] == "a" * 64
    assert state.exists()
    values = {
        '{{index .Config.Labels "com.docker.compose.project"}}': project.read_text(),
        '{{index .Config.Labels "com.docker.compose.service"}}': "probe",
        "{{.State.ExitCode}}": "0",
        "{{.State.Status}}": "exited",
        "{{.Config.User}}": "20001:20001",
        "{{.HostConfig.NetworkMode}}": "none",
        "{{.HostConfig.ReadonlyRootfs}}": "true",
        "{{.HostConfig.Privileged}}": "false",
        "{{json .HostConfig.CapDrop}}": '["ALL"]',
        "{{json .HostConfig.SecurityOpt}}": '["no-new-privileges:true"]',
        "{{.HostConfig.PidsLimit}}": "64",
        "{{.HostConfig.Memory}}": "134217728",
        "{{.HostConfig.NanoCpus}}": "500000000",
        "{{len .HostConfig.PortBindings}}": "0",
        "{{len .HostConfig.Binds}}": "0",
        "{{len .HostConfig.Devices}}": "0",
        "{{len .HostConfig.Tmpfs}}": "1",
    }
    if mode == "unsafe":
        values["{{.HostConfig.ReadonlyRootfs}}"] = "false"
    print(values[args[args.index("--format") + 1]])
else:
    sys.exit(99)
"""


@pytest.mark.parametrize(
    ("mode", "hosted", "success", "cleanup"),
    [
        ("success", False, False, False),
        ("success", True, True, True),
        ("lookup_failed", True, False, False),
        ("collision", True, False, False),
        ("up_failed", True, False, True),
        ("unsafe", True, False, True),
        ("down_failed", True, False, True),
        ("leftover", True, False, True),
    ],
)
def test_smoke_control_flow(
    tmp_path: Path, mode: str, hosted: bool, success: bool, cleanup: bool
) -> None:
    # Keep the synthetic executable in the development checkout, not a
    # system temporary directory that may be mounted noexec.
    with tempfile.TemporaryDirectory(prefix=".compose-smoke-", dir=ROOT) as directory:
        run_mock(Path(directory), tmp_path, (mode, hosted, success, cleanup))


def run_mock(
    directory: Path, tmp_path: Path, case: tuple[str, bool, bool, bool]
) -> None:
    mode, hosted, success, cleanup = case
    # No fallback to a real Docker executable, even if the mock fails.
    for name in (
        "bash",
        "basename",
        "dirname",
        "mktemp",
        "rm",
        "rmdir",
        "timeout",
        "touch",
        "tr",
    ):
        source = shutil.which(name)
        assert source is not None
        (directory / name).symlink_to(source)
    fake = directory / "docker"
    fake.write_text(f"#!{sys.executable}\n" + MOCK)
    fake.chmod(0o700)
    env = {
        "PATH": str(directory),
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "GITHUB_ACTIONS": "true" if hosted else "false",
        "RUNNER_ENVIRONMENT": "github-hosted" if hosted else "self-hosted",
        "FIXTURE_ROOT": str(tmp_path),
        "FIXTURE_MODE": mode,
    }
    result = subprocess.run(
        ["bash", str(SCRIPT)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert (result.returncode == 0) is success, result.stdout + result.stderr
    if not hosted:
        assert not (tmp_path / "calls").exists()
        return
    calls = [json.loads(line) for line in (tmp_path / "calls").read_text().splitlines()]
    compose = [args for args in calls if args[0] == "compose"]
    commands = [args[args.index("-f") + 2] for args in compose]
    assert ("down" in commands) is cleanup
    if cleanup:
        assert commands[-1] == "down"
        assert len({args[args.index("-p") + 1] for args in compose}) == 1
    else:
        assert not compose
    assert not list(tmp_path.glob("tmp.*"))
