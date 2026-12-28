# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The live_site role: neutral defaults, never the Cloudflare API, secrets only from the owner's files."""

from pathlib import Path

import jinja2
import yaml

ROLE = Path(__file__).resolve().parents[1] / "roles" / "live_site"


def load(relative: str) -> object:
    return yaml.safe_load((ROLE / relative).read_text(encoding="utf-8"))


def task_text() -> str:
    return "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted((ROLE / "tasks").rglob("*.yml"))
    )


def test_defaults_name_no_site() -> None:
    """Reusable by anyone: nothing about one host, domain, account or repository."""
    defaults = load("defaults/main.yml")
    assert isinstance(defaults, dict)
    for name in (
        "live_site_name",
        "live_site_host",
        "live_site_forgejo_api",
        "live_site_forgejo_user",
    ):
        assert defaults[name] == "", name
    assert defaults["live_site_port"] == 0
    assert defaults["live_site_tunnel_state"] == "unchanged"
    assert defaults["live_site_branch"] == "main"


def test_every_default_has_a_spec() -> None:
    defaults = load("defaults/main.yml")
    spec = load("meta/argument_specs.yml")["argument_specs"]["main"]["options"]
    assert isinstance(defaults, dict)
    assert sorted(defaults) == sorted(spec)


def test_never_the_cloudflare_api_and_no_token_in_the_role() -> None:
    text = task_text()
    assert "api.cloudflare.com" not in text
    assert "cloudflared tunnel create" not in text
    assert "TUNNEL_TOKEN=" not in (ROLE / "templates" / "tunnel.service.j2").read_text(
        encoding="utf-8"
    )
    assert "EnvironmentFile={{ live_site_tunnel_env }}" in (
        ROLE / "templates" / "tunnel.service.j2"
    ).read_text(encoding="utf-8")


def test_forgejo_secret_never_logged() -> None:
    for relative in ("tasks/configure/03_release.yml",):
        tasks = load(relative)
        assert isinstance(tasks, list)
        for task in tasks:
            body = yaml.safe_dump(task)
            if (
                "_live_site_forgejo_secret" in body
                and "slurp" not in body
                and "block" not in task
            ):
                assert task.get("no_log") is True, task["name"]


def test_data_files_never_replace_and_tunnel_waits_for_the_site() -> None:
    data = load("tasks/configure/04_data.yml")
    assert isinstance(data, list)
    assert data[0]["ansible.builtin.copy"]["force"] is False
    configure = load("tasks/configure/main.yml")
    assert isinstance(configure, list)
    start = next(
        task
        for task in configure
        if task["ansible.builtin.include_tasks"] == "05_start.yml"
    )
    assert start["when"] == "_live_site_owner_files_ready | bool"
    assert "_live_site_owner_files_ready | bool" in (
        ROLE / "tasks/configure/06_tunnel.yml"
    ).read_text(encoding="utf-8")


def test_site_listens_only_where_probed() -> None:
    start = (ROLE / "tasks/configure/05_start.yml").read_text(encoding="utf-8")
    assert (
        'url: "http://127.0.0.1:{{ live_site_port }}{{ live_site_probe_path }}"'
        in start
    )


# live_site_extra_artifacts: built sites of other repositories put into the release.
import errno  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import runpy  # noqa: E402
import shutil  # noqa: E402
import socket  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import zipfile  # noqa: E402
from collections.abc import Iterator  # noqa: E402
from typing import Any  # noqa: E402

import pytest  # noqa: E402

from runs_helper import FAKE  # noqa: E402

RELEASE = "tasks/configure/03_release.yml"


def extra_tasks() -> dict[str, dict[str, Any]]:
    """The role's tasks that put the extra artifacts into the release, by name."""
    tasks = load(RELEASE)
    assert isinstance(tasks, list)
    (block,) = [
        task
        for task in tasks
        if task["name"] == "Put the extra artifacts into the release"
    ]
    return {task["name"]: task for task in [block, *block["block"], *block["always"]]}


@pytest.fixture(scope="module")
def extra(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """The program, loaded from a folder that holds only the files the role copies there."""
    folder = tmp_path_factory.mktemp("program")
    for item in extra_tasks()["Copy the program and the search it loads"]["loop"]:
        source = item.replace("{{ role_path }}", str(ROLE))
        shutil.copy(source if source != item else ROLE / "files" / item, folder)
    return runpy.run_path(str(folder / "extra_artifact.py"), run_name="extra_artifact")


def zipped(
    files: dict[str, bytes],
    outer_name: str = "site.zip",
    modes: dict[str, int] | None = None,
) -> bytes:
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as archive:
        for name, data in files.items():
            info = zipfile.ZipInfo(name)
            if modes and name in modes:
                info.external_attr = modes[name] << 16
            archive.writestr(info, data)
    outer = io.BytesIO()
    with zipfile.ZipFile(outer, "w") as archive:
        archive.writestr(outer_name, inner.getvalue())
    return outer.getvalue()


SITE = zipped(
    {
        "index.html": b"<h1>Client</h1>",
        "about/index.html": b"a",
        ".well-known/security.txt": b"s",
    }
)


def test_extra_artifacts_default_to_none_and_are_specified() -> None:
    defaults = load("defaults/main.yml")
    assert isinstance(defaults, dict) and defaults["live_site_extra_artifacts"] == []
    spec = load("meta/argument_specs.yml")["argument_specs"]["main"]["options"][
        "live_site_extra_artifacts"
    ]
    assert sorted(spec["options"]) == ["artifact", "branch", "path", "repository"]
    assert all(option["required"] for option in spec["options"].values())


def test_extra_artifacts_go_in_before_the_build_and_never_carry_the_password() -> None:
    task = extra_tasks()["Put each extra artifact into the release"]
    command = task["ansible.builtin.command"]["argv"]
    assert command[2] == "{{ _live_site_program.path }}/extra_artifact.py"
    assert "--password-file={{ live_site_forgejo_password_file }}" in command
    assert "_live_site_forgejo_secret" not in str(command)
    assert task["loop"] == "{{ live_site_extra_artifacts }}"


def test_extract_site_unpacks_owner_only(extra: dict[str, Any], tmp_path: Path) -> None:
    extra["extract_site"](SITE, tmp_path / "site")
    assert (tmp_path / "site/about/index.html").read_bytes() == b"a"
    assert (tmp_path / "site/.well-known/security.txt").is_file()
    assert (tmp_path / "site/index.html").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    "data",
    [
        zipped({"../escape.html": b"x", "index.html": b"x"}),
        zipped({"/abs.html": b"x", "index.html": b"x"}),
        zipped({"assets/.hidden": b"x", "index.html": b"x"}),
        zipped({"index.html": b"x", "link": b"/etc/passwd"}, modes={"link": 0o120777}),
        zipped({"about.html": b"no index"}),
        zipped({"index.html": b"x"}, outer_name="other.zip"),
    ],
)
def test_extract_site_refuses_unsafe_artifacts(
    extra: dict[str, Any], tmp_path: Path, data: bytes
) -> None:
    with pytest.raises(ValueError):
        extra["extract_site"](data, tmp_path / "site")


def test_a_newer_run_replaces_the_site_and_the_same_run_is_not_fetched_again(
    extra: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runs = {"id": 41}
    fetched: list[str] = []
    artifacts = {41: SITE, 42: zipped({"index.html": b"newer"})}

    class Forgejo:
        def __init__(
            self, base: str, username: str, password: str, repository: str
        ) -> None:
            assert password == "synthetic-password"

        def newest_pages_run(self, branch: str) -> int:
            assert branch == "develop"
            return runs["id"]

        def sign_in(self) -> None:
            pass

        def web(self, path: str) -> bytes:
            fetched.append(path)
            return artifacts[int(path.split("/")[-3])]

    monkeypatch.setitem(extra["main"].__globals__, "Forgejo", Forgejo)
    secret = tmp_path / "password"
    secret.write_text("synthetic-password\n")
    dest = tmp_path / "release" / "_clients" / "example-site"
    argv = [
        "--forgejo",
        "http://forgejo.example.test",
        "--user",
        "reader",
        "--password-file",
        str(secret),
        "--repository",
        "example-org/example-site",
        "--branch",
        "develop",
        "--artifact",
        "client-preview",
        "--dest",
        str(dest),
        "--owner",
        f"{os.getuid()}:{os.getgid()}",
    ]
    assert extra["main"](argv) == {"changed": True, "run": 41, "reason": "unpacked"}
    assert fetched == [
        "/example-org/example-site/actions/runs/41/artifacts/client-preview"
    ]
    assert (dest / "about/index.html").is_file()
    assert extra["main"](argv)["changed"] is False and len(fetched) == 1
    runs["id"] = 42
    assert extra["main"](argv)["changed"] is True
    assert (dest / "index.html").read_bytes() == b"newer" and not (
        dest / "about"
    ).exists()
    assert (
        not dest.with_name("example-site.new").exists()
        and not dest.with_name("example-site.old").exists()
    )
    assert "synthetic-password" not in json.dumps(extra["main"](argv))


# The role's own tasks, run by Ansible against a fake Forgejo whose repositories have many check runs.
@pytest.fixture
def forgejo(tmp_path: Path) -> Iterator[Any]:
    state = FAKE["new_state"](
        ["example-org/example-portal", "example-org/example-site"],
        admin="reader",
        password="synthetic-password",
    )
    # 80 runs with an event of 128 KiB: the whole list is over 10 MiB, and the program read 8 of it.
    state["repos"]["example-org/example-site"]["checks"] = 80
    path = tmp_path / "forgejo.json"
    FAKE["save"](path, state)
    (tmp_path / "password").write_text("synthetic-password\n")
    with FAKE["FakeForgejo"](path) as server:
        server.state = state
        yield server


def release(
    tmp_path: Path, forgejo: Any, extras: list[str]
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run tasks/configure/03_release.yml of the real role; the release of the revision is unpacked already."""
    portal = forgejo.state["repos"]["example-org/example-portal"]
    head = FAKE["head_of"]("example-org/example-portal", portal)
    folder = tmp_path / "state" / f"release-{head}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "compose.live.yml").touch()
    (tmp_path / "tmp").mkdir(exist_ok=True)
    play = {
        "hosts": "localhost",
        "gather_facts": False,
        "tasks": [
            {
                "ansible.builtin.include_role": {
                    "name": "live_site",
                    "tasks_from": "configure/03_release.yml",
                }
            }
        ],
        "vars": {
            "live_site_name": "example",
            "live_site_state_dir": str(tmp_path / "state"),
            "live_site_forgejo_api": f"http://127.0.0.1:{forgejo.port}/api/v1/repos/example-org/example-portal",
            "live_site_forgejo_user": "reader",
            "live_site_forgejo_password_file": str(tmp_path / "password"),
            "live_site_branch": "develop",
            "live_site_extra_artifacts": [
                {
                    "repository": repository,
                    "branch": "develop",
                    "artifact": "pages",
                    "path": f"_clients/{repository.split('/')[1]}",
                }
                for repository in extras
            ],
            "_live_site_account": {"uid": os.getuid(), "group": os.getgid()},
        },
    }
    (tmp_path / "play.yml").write_text(yaml.safe_dump([play]), encoding="utf-8")
    path = os.pathsep.join([str(Path(sys.executable).parent), os.environ["PATH"]])
    playbook = shutil.which("ansible-playbook", path=path)
    assert playbook, "ansible-playbook is not on PATH; this test never skips"
    result = subprocess.run(
        [
            playbook,
            "--connection=local",
            "--inventory=localhost,",
            f"--extra-vars=ansible_python_interpreter={sys.executable}",
            str(tmp_path / "play.yml"),
        ],
        cwd=tmp_path,
        env=dict(
            os.environ,
            PATH=path,
            TMPDIR=str(tmp_path / "tmp"),
            ANSIBLE_NOCOLOR="1",
            ANSIBLE_ROLES_PATH=str(ROLE.parent),
            ANSIBLE_LOCAL_TEMP=str(tmp_path / "local"),
            ANSIBLE_REMOTE_TEMP=str(tmp_path / "remote"),
        ),
        capture_output=True,
        text=True,
        check=False,
    )
    # Nothing of the program stays behind, whatever happened.
    assert list((tmp_path / "tmp").glob("*-live-site")) == []
    return result, folder


@pytest.mark.parametrize("secure", [False, True])
def test_the_sign_in_holds_when_forgejo_marks_its_cookies_secure(
    extra: dict[str, Any], tmp_path: Path, forgejo: Any, secure: bool
) -> None:
    FAKE["save"](tmp_path / "forgejo.json", forgejo.state | {"secure_cookies": secure})
    result = extra["main"](
        [
            f"--forgejo=http://127.0.0.1:{forgejo.port}",
            "--user=reader",
            f"--password-file={tmp_path / 'password'}",
            "--repository=example-org/example-site",
            "--branch=develop",
            "--artifact=pages",
            f"--dest={tmp_path / 'site'}",
            f"--owner={os.getuid()}:{os.getgid()}",
        ]
    )
    assert result == {"changed": True, "run": 1001, "reason": "unpacked"}


def test_an_answer_that_breaks_off_is_one_plain_line(
    extra: dict[str, Any], tmp_path: Path, forgejo: Any
) -> None:
    forgejo.state["repos"]["example-org/example-site"]["breaks_off"] = True
    FAKE["save"](tmp_path / "forgejo.json", forgejo.state)
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            extra["__file__"],
            f"--forgejo=http://127.0.0.1:{forgejo.port}",
            "--user=reader",
            f"--password-file={tmp_path / 'password'}",
            "--repository=example-org/example-site",
            "--branch=develop",
            "--artifact=pages",
            f"--dest={tmp_path / 'site'}",
            f"--owner={os.getuid()}:{os.getgid()}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1 and result.stdout == ""
    assert result.stderr.startswith("extra artifact: IncompleteRead(")
    assert not (tmp_path / "site").exists()


def test_the_role_puts_the_site_of_a_busy_repository_into_the_release(
    tmp_path: Path, forgejo: Any
) -> None:
    result, folder = release(tmp_path, forgejo, ["example-org/example-site"])
    assert result.returncode == 0, result.stdout + result.stderr
    page = folder / "_clients/example-site/index.html"
    assert page.read_text() == "<html>example-org/example-site revision 1</html>"
    assert page.stat().st_mode & 0o777 == 0o600
    assert "changed=1 " in result.stdout
    result, _ = release(tmp_path, forgejo, ["example-org/example-site"])
    assert result.returncode == 0 and "changed=0 " in result.stdout, result.stdout
    assert "synthetic-password" not in result.stdout + result.stderr


def test_the_role_says_why_an_extra_artifact_failed(
    tmp_path: Path, forgejo: Any
) -> None:
    result, folder = release(tmp_path, forgejo, ["example-org/not-there"])
    assert result.returncode != 0
    assert "extra artifact: HTTP Error 404: Not Found" in result.stdout + result.stderr
    assert not (folder / "_clients").exists()


def test_a_site_without_extra_artifacts_copies_no_program(
    tmp_path: Path, forgejo: Any
) -> None:
    result, folder = release(tmp_path, forgejo, [])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "changed=0 " in result.stdout
    assert [entry.name for entry in folder.iterdir()] == ["compose.live.yml"]


# A site whose public name is known only in the dashboard, with a password file outside the data directory.
def test_tunnel_entry_point_publishes_without_fetching_or_building() -> None:
    steps = load("tasks/tunnel.yml")
    assert isinstance(steps, list)
    assert [step.get("ansible.builtin.include_tasks") for step in steps[:2]] == [
        "preflight/main.yml",
        "configure/06_token.yml",
    ]
    order = [
        key for step in steps[2:] for key in step if key.startswith("ansible.builtin.")
    ]
    assert order == [
        "ansible.builtin.uri",
        "ansible.builtin.include_tasks",
        "ansible.builtin.include_tasks",
        "ansible.builtin.systemd_service",
        "ansible.builtin.debug",
    ]


def test_status_entry_point_only_reads() -> None:
    steps = load("tasks/status.yml")
    assert isinstance(steps, list)
    for step in steps:
        assert (
            "ansible.builtin.debug" in step
            or "ansible.builtin.uri" in step
            or step["changed_when"] is False
        )


def test_required_files_may_be_absolute_and_old_releases_may_be_kept() -> None:
    defaults = load("defaults/main.yml")
    assert isinstance(defaults, dict)
    assert (
        defaults["live_site_required_files_min_size"] == 0
        and defaults["live_site_remove_old_releases"] is True
    )
    data = (ROLE / "tasks/configure/04_data.yml").read_text(encoding="utf-8")
    assert "item if item is match('^/') else live_site_data_dir" in data
    assert "item.stat.size >= live_site_required_files_min_size" in data
    start = load("tasks/configure/05_start.yml")
    assert isinstance(start, list)
    old = [task for task in start if "older releases" in task["name"]]
    assert len(old) == 2 and all(
        task["when"] == "live_site_remove_old_releases | bool" for task in old
    )


# What a play that did these steps itself wrote and ran, with the names of a made-up site.
def test_the_unit_and_the_order_of_steps_are_those_of_a_play_that_did_it_itself() -> (
    None
):
    template = (ROLE / "templates/tunnel.service.j2").read_text(encoding="utf-8")
    # trim_blocks as Ansible's template module sets it.
    unit = jinja2.Environment(trim_blocks=True, keep_trailing_newline=True).from_string(
        template
    )
    text = unit.render(
        ansible_managed="Ansible managed",
        live_site_tunnel_ip_deny=[],
        live_site_name="example-comedy",
        live_site_tunnel_env="/etc/example-live/tunnel.env",
    )
    assert text.split("\n", 1)[1] == (
        "[Unit]\n"
        "Description=Cloudflare Tunnel for the example-comedy live site\n"
        "After=network-online.target docker.service\n"
        "Wants=network-online.target\n\n"
        "[Service]\n"
        "EnvironmentFile=/etc/example-live/tunnel.env\n"
        "ExecStart=/usr/bin/cloudflared --no-autoupdate tunnel run\n"
        "DynamicUser=yes\nNoNewPrivileges=yes\nProtectSystem=strict\n"
        "ProtectHome=yes\nPrivateTmp=yes\nRestart=on-failure\nRestartSec=5\n\n"
        "[Install]\nWantedBy=multi-user.target\n"
    )
    steps = load("tasks/configure/main.yml")
    assert isinstance(steps, list)
    assert [step["ansible.builtin.include_tasks"] for step in steps][:5] == [
        "01_cloudflared.yml",
        "02_account.yml",
        "03_release.yml",
        "04_data.yml",
        "05_start.yml",
    ]
    start = (ROLE / "tasks/configure/05_start.yml").read_text(encoding="utf-8")
    assert "['docker', 'compose', '--project-name', live_site_compose_project," in start
    assert "['up', '--detach', '--build', '--remove-orphans']" in start


# Isolation: the probe from inside the site, and the fence of the tunnel connector.
PROBE = runpy.run_path(str(ROLE / "files" / "isolation_probe.py"))


def test_isolation_and_tunnel_limits_are_off_by_default() -> None:
    defaults = load("defaults/main.yml")
    assert isinstance(defaults, dict)
    assert defaults["live_site_isolation_service"] == ""
    assert defaults["live_site_tunnel_ip_deny"] == []
    assert defaults["live_site_tunnel_ip_allow"] == ["localhost"]


def unit(deny: list[str]) -> str:
    text = (ROLE / "templates" / "tunnel.service.j2").read_text(encoding="utf-8")
    return (
        jinja2.Environment(trim_blocks=True, keep_trailing_newline=True)
        .from_string(text)
        .render(
            live_site_name="example",
            live_site_tunnel_env="/etc/example-live/tunnel.env",
            live_site_tunnel_ip_deny=deny,
            live_site_tunnel_ip_allow=["localhost"],
        )
    )


def test_tunnel_unit_has_no_limit_unless_asked() -> None:
    assert "IPAddress" not in unit([])
    assert "DynamicUser=yes\nNoNewPrivileges=yes\n" in unit([])
    fenced = unit(["10.0.0.0/8", "169.254.0.0/16"])
    assert (
        "IPAddressDeny=10.0.0.0/8 169.254.0.0/16\nIPAddressAllow=localhost\n" in fenced
    )


def test_probe_runs_after_the_start_and_before_the_tunnel_and_stops_both_on_failure() -> (
    None
):
    names = [
        task.get("ansible.builtin.include_tasks")
        for task in load("tasks/configure/main.yml")
    ]
    assert (
        names.index("05_start.yml")
        < names.index("07_isolation.yml")
        < names.index("06_tunnel.yml")
    )
    entry = (ROLE / "tasks/tunnel.yml").read_text(encoding="utf-8")
    assert entry.index("configure/07_isolation.yml") < entry.index('state: "started"')
    (guard,) = load("tasks/configure/07_isolation.yml")
    rescue = yaml.safe_dump(guard["rescue"])
    assert (
        "state: stopped" in rescue
        and "down" in rescue
        and "ansible.builtin.fail" in rescue
    )


class _Connection:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def __enter__(self) -> "_Connection":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def settimeout(self, seconds: float) -> None:
        return None

    def recv(self, size: int) -> bytes:
        part, self.data = self.data[:size], self.data[size:]
        return part


@pytest.mark.parametrize(
    ("outcome", "passes"),
    [
        (OSError(errno.ENETUNREACH, "no route"), True),
        (OSError(errno.EHOSTUNREACH, "no host"), True),
        (socket.timeout("timed out"), True),
        (ConnectionRefusedError(errno.ECONNREFUSED, "refused"), False),
        (socket.gaierror(socket.EAI_NONAME, "unknown name"), False),
        (_Connection(b""), False),
    ],
)
def test_a_blocked_address_passes_only_when_it_cannot_be_reached(
    monkeypatch: pytest.MonkeyPatch, outcome: object, passes: bool
) -> None:
    def connect(*args: object, **kwargs: object) -> object:
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(socket, "create_connection", connect)
    assert PROBE["main"](["--blocked", "192.0.2.10", "22"]) == (0 if passes else 1)


def test_an_open_address_must_answer_as_expected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        socket, "create_connection", lambda *a, **k: _Connection(b"220 ready")
    )
    assert PROBE["main"](["--open", "mail.example.com", "587", "220"]) == 0
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: _Connection(b""))
    assert PROBE["main"](["--open", "mail.example.com", "587", "220"]) == 1


def test_the_fenced_connector_may_reach_the_published_network_and_only_that() -> None:
    """Userland proxy off: the call to 127.0.0.1:PORT arrives at the filter with the container's address."""
    text = (ROLE / "templates" / "tunnel.service.j2").read_text(encoding="utf-8")
    rendered = (
        jinja2.Environment(trim_blocks=True)
        .from_string(text)
        .render(
            live_site_tunnel_ip_deny=["172.16.0.0/12"],
            live_site_tunnel_ip_allow=["localhost"],
            _live_site_tunnel_subnets=["172.19.0.0/16"],
        )
    )
    assert "IPAddressAllow=localhost 172.19.0.0/16\n" in rendered
    look = (ROLE / "tasks/configure/08_unit.yml").read_text(encoding="utf-8")
    assert (
        "{{ live_site_compose_project }}_{{ live_site_isolation_outside_network }}"
        in look
    )
    assert '"Restart a running tunnel connector"' in look


def test_the_unit_is_written_after_the_start_and_before_the_tunnel() -> None:
    names = [
        task.get("ansible.builtin.include_tasks")
        for task in load("tasks/configure/main.yml")
    ]
    assert (
        names.index("05_start.yml")
        < names.index("08_unit.yml")
        < names.index("06_tunnel.yml")
    )
    assert "tunnel.service.j2" not in (
        ROLE / "tasks/configure/02_account.yml"
    ).read_text(encoding="utf-8")
    entry = (ROLE / "tasks/tunnel.yml").read_text(encoding="utf-8")
    assert entry.index("configure/08_unit.yml") < entry.index('state: "started"')


def test_a_running_connector_is_off_while_a_release_is_proven() -> None:
    start = [task["name"] for task in load("tasks/configure/05_start.yml")]
    stop = next(
        i
        for i, name in enumerate(start)
        if name.startswith("Stop the running connector")
    )
    up = next(
        i for i, name in enumerate(start) if name.startswith("Build and start the site")
    )
    assert stop < up
    again = [
        task
        for task in load("tasks/configure/06_tunnel.yml")
        if task["name"].startswith("Start again")
    ]
    assert (
        again and "_live_site_tunnel_was_running | default(false)" in again[0]["when"]
    )


def test_docker_older_than_28_stops_in_the_preflight() -> None:
    included = load("tasks/preflight/main.yml")[-1]
    assert included["ansible.builtin.include_tasks"] == "03_docker.yml"
    assert "live_site_isolation_service | length > 0" in included["when"]
    version = load("tasks/preflight/03_docker.yml")[-1]["ansible.builtin.assert"]
    assert version["that"] == ["_live_site_docker.stdout | trim is version('28', '>=')"]
