"""Regression checks for the isolated Desktop Commander development environment."""

# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from jinja2 import Environment, StrictUndefined

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DESKTOP_COMMANDER_ROLE = REPOSITORY_ROOT / "roles" / "desktop_commander"
FREELLMAPI_ROLE = REPOSITORY_ROOT / "roles" / "freellmapi"


def load_defaults(role: Path) -> dict[str, Any]:
    """Load the default configuration for a role."""
    defaults = yaml.safe_load(
        (role / "defaults" / "main.yml").read_text(encoding="utf-8")
    )

    assert isinstance(defaults, dict)
    return defaults


def render_template(
    role: Path,
    template_name: str,
    context: dict[str, Any],
) -> str:
    """Render a template using the required Ansible-compatible filters."""
    environment = Environment(
        undefined=StrictUndefined,
        autoescape=False,
        trim_blocks=True,
    )

    environment.filters["to_json"] = json.dumps
    environment.filters["bool"] = bool

    template = environment.from_string(
        (role / "templates" / template_name).read_text(encoding="utf-8")
    )

    return template.render(**context)


def render_compose(
    role: Path,
    context: dict[str, Any],
) -> dict[str, Any]:
    """Render and parse a Compose template."""
    rendered = yaml.safe_load(render_template(role, "compose.yml.j2", context))

    assert isinstance(rendered, dict)
    return rendered


def desktop_commander_context() -> dict[str, Any]:
    """Provide a representative dedicated-account configuration."""
    return {
        **load_defaults(DESKTOP_COMMANDER_ROLE),
        "inventory_hostname": "localhost",
        "getent_passwd": {
            "agent": [
                "x",
                "1004",
                "1005",
                "",
                "/home/agent",
                "/bin/bash",
            ],
        },
    }


def test_desktop_commander_process_limit_defaults() -> None:
    """Keep the default process limit finite and aligned with argument specs."""
    defaults = load_defaults(DESKTOP_COMMANDER_ROLE)
    specs = yaml.safe_load(
        (DESKTOP_COMMANDER_ROLE / "meta" / "argument_specs.yml").read_text(
            encoding="utf-8"
        )
    )
    option = specs["argument_specs"]["main"]["options"]["desktop_commander_pids_limit"]

    assert defaults["desktop_commander_pids_limit"] == 512
    assert option["default"] == 512
    assert option["type"] == "int"


@pytest.mark.parametrize("limit", [128, 512, 768])
def test_desktop_commander_renders_finite_process_limit(limit: int) -> None:
    """Honor explicit finite limits without changing the security settings."""
    context = desktop_commander_context()
    context["desktop_commander_pids_limit"] = limit
    service = render_compose(DESKTOP_COMMANDER_ROLE, context)["services"][
        "desktop_commander"
    ]

    assert service["pids_limit"] == limit
    assert service["cap_drop"] == ["ALL"]
    assert service["read_only"] is True
    assert service["security_opt"] == ["no-new-privileges:true"]


def test_development_image_is_opt_in() -> None:
    """Preserve the original minimal deployment by default."""
    defaults = load_defaults(DESKTOP_COMMANDER_ROLE)

    assert defaults["desktop_commander_build_development_image"] is False
    assert defaults["desktop_commander_shared_network"] == ""


def test_git_and_gh_management_are_opt_in() -> None:
    """Avoid configuring Git identity or credentials by default."""
    defaults = load_defaults(DESKTOP_COMMANDER_ROLE)

    assert defaults["desktop_commander_manage_git"] is False
    assert defaults["desktop_commander_git_user_name"] == ""
    assert defaults["desktop_commander_git_user_email"] == ""
    assert defaults["desktop_commander_git_default_branch"] == "main"
    assert defaults["desktop_commander_manage_gh"] is False
    assert defaults["desktop_commander_gh_username"] == ""
    assert defaults["desktop_commander_gh_token"] == ""


@pytest.mark.parametrize("development_enabled", [False, True])
def test_desktop_commander_preserves_containment(
    development_enabled: bool,
) -> None:
    """Keep development and minimal deployments equally restricted."""
    context = desktop_commander_context()
    context["desktop_commander_build_development_image"] = development_enabled

    compose = render_compose(DESKTOP_COMMANDER_ROLE, context)
    service = compose["services"]["desktop_commander"]

    assert service["user"] == "1004:1005"
    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert service["environment"]["HOME"] == "/home/agent"

    assert len(service["volumes"]) == 1

    mount = service["volumes"][0]

    assert mount["source"] == "/home/agent"
    assert mount["target"] == "/home/agent"
    assert mount["read_only"] is False
    assert mount["bind"]["create_host_path"] is False
    assert mount["bind"]["propagation"] == "rprivate"

    assert "noexec" in service["tmpfs"][0]
    assert not service.get("privileged", False)
    assert "ports" not in service
    assert "devices" not in service
    assert "group_add" not in service
    assert "network_mode" not in service


@pytest.mark.parametrize("development_enabled", [False, True])
def test_desktop_commander_image_selection(
    development_enabled: bool,
) -> None:
    """Select the appropriate runtime without pulling the local image."""
    context = desktop_commander_context()
    context["desktop_commander_build_development_image"] = development_enabled

    compose = render_compose(DESKTOP_COMMANDER_ROLE, context)
    service = compose["services"]["desktop_commander"]

    if development_enabled:
        assert service["image"] == context["desktop_commander_development_image"]
        assert service["pull_policy"] == "build"
        assert service["build"]["context"] == "./build"
        assert service["build"]["dockerfile"] == "Dockerfile"
        assert service["build"]["args"]["DEVELOPMENT_UID"] == "1004"
        assert service["build"]["args"]["DEVELOPMENT_GID"] == "1005"
        assert (
            service["build"]["args"]["BASE_IMAGE"] == context["desktop_commander_image"]
        )
    else:
        assert service["image"] == context["desktop_commander_image"]
        assert service["pull_policy"] == context["desktop_commander_pull_policy"]
        assert "build" not in service


def test_desktop_commander_package_version_is_pinned() -> None:
    """Prevent an unintended change to an unversioned agent installation."""
    context = desktop_commander_context()
    compose = render_compose(DESKTOP_COMMANDER_ROLE, context)
    command = compose["services"]["desktop_commander"]["command"]

    package_version = context["desktop_commander_package_version"]

    assert package_version
    assert package_version != "latest"
    assert f"@wonderwhy-er/desktop-commander@{package_version}" in command


def test_development_image_contains_required_tools() -> None:
    """Ensure the rendered development image includes the required toolchain."""
    dockerfile = render_template(
        DESKTOP_COMMANDER_ROLE,
        "Dockerfile.j2",
        desktop_commander_context(),
    )

    required_tools = {
        "bash",
        "bash-completion",
        "build-essential",
        "ca-certificates",
        "curl",
        "diffutils",
        "dnsutils",
        "file",
        "gh",
        "git",
        "gnupg",
        "google-cloud-cli",
        "iproute2",
        "iputils-ping",
        "jq",
        "less",
        "libffi-dev",
        "libsqlite3-dev",
        "libssl-dev",
        "libyaml-dev",
        "lsof",
        "nano",
        "netcat-openbsd",
        "openssh-client",
        "openssl",
        "patch",
        "pipx",
        "pkg-config",
        "procps",
        "python3",
        "python3-dev",
        "python3-pip",
        "python3-venv",
        "ripgrep",
        "rsync",
        "shellcheck",
        "sqlite3",
        "tesseract-ocr",
        "tesseract-ocr-eng",
        "tesseract-ocr-spa",
        "tree",
        "unzip",
        "vim-tiny",
        "wget",
        "xz-utils",
        "yamllint",
        "zip",
    }

    assert required_tools.issubset(set(dockerfile.split()))
    assert "USER agent" in dockerfile
    assert dockerfile.rstrip().endswith("USER agent")


def test_google_cloud_cli_uses_repository_scoped_package_trust() -> None:
    """Install the CLI during image build without granting cloud access."""
    dockerfile = render_template(
        DESKTOP_COMMANDER_ROLE,
        "Dockerfile.j2",
        desktop_commander_context(),
    )

    keyring = "/usr/share/keyrings/google-cloud-sdk.gpg"
    assert "https://packages.cloud.google.com/apt/doc/apt-key.gpg" in dockerfile
    assert f"--output {keyring}" in dockerfile
    assert f"signed-by={keyring}" in dockerfile
    assert "https://packages.cloud.google.com/apt cloud-sdk main" in dockerfile
    assert (
        "apt-get install --yes --no-install-recommends google-cloud-cli" in dockerfile
    )
    assert "apt-key add" not in dockerfile
    assert "apt-key --keyring" not in dockerfile
    assert "trusted=yes" not in dockerfile
    assert "CLOUDSDK_CORE_DISABLE_USAGE_REPORTING" in dockerfile
    assert "CLOUDSDK_COMPONENT_MANAGER_DISABLE_UPDATE_CHECK" in dockerfile
    assert "gcloud auth" not in dockerfile
    assert "GOOGLE_APPLICATION_CREDENTIALS" not in dockerfile


@pytest.mark.parametrize(
    "template_name",
    [
        "compose.yml.j2",
        "Dockerfile.j2",
    ],
)
def test_github_credentials_are_not_rendered(
    template_name: str,
) -> None:
    """Keep authentication credentials out of deployment templates."""
    context = desktop_commander_context()
    context.update(
        {
            "desktop_commander_build_development_image": True,
            "desktop_commander_manage_git": True,
            "desktop_commander_manage_gh": True,
            "desktop_commander_gh_username": "development-agent",
            "desktop_commander_gh_token": "test-credential-sentinel",
        }
    )

    rendered = render_template(
        DESKTOP_COMMANDER_ROLE,
        template_name,
        context,
    )

    assert context["desktop_commander_gh_token"] not in rendered


def test_github_token_argument_suppresses_logging() -> None:
    """Require the authentication token argument to suppress logging."""
    specifications = yaml.safe_load(
        (DESKTOP_COMMANDER_ROLE / "meta" / "argument_specs.yml").read_text(
            encoding="utf-8"
        )
    )

    options = specifications["argument_specs"]["main"]["options"]

    assert options["desktop_commander_gh_token"]["no_log"] is True


@pytest.mark.parametrize("shared_network", ["", "desktop_commander_ai"])
def test_desktop_commander_shared_network(
    shared_network: str,
) -> None:
    """Attach the optional network without removing normal connectivity."""
    context = desktop_commander_context()
    context["desktop_commander_shared_network"] = shared_network

    compose = render_compose(DESKTOP_COMMANDER_ROLE, context)
    service = compose["services"]["desktop_commander"]

    assert "desktop_commander" in service["networks"]

    if shared_network:
        assert "shared" in service["networks"]
        assert compose["networks"]["shared"]["name"] == shared_network
        assert compose["networks"]["shared"]["external"] is True
    else:
        assert "shared" not in service["networks"]
        assert "shared" not in compose["networks"]


@pytest.mark.parametrize(
    ("shared_network", "client_network", "expected_networks"),
    [
        ("", "", {"freellmapi"}),
        ("shared_proxy", "", {"freellmapi", "shared"}),
        ("", "desktop_commander_ai", {"freellmapi", "clients"}),
        (
            "shared_proxy",
            "desktop_commander_ai",
            {"freellmapi", "shared", "clients"},
        ),
        (
            "shared_proxy",
            "shared_proxy",
            {"freellmapi", "shared"},
        ),
    ],
)
def test_freellmapi_client_network_preserves_existing_configuration(
    shared_network: str,
    client_network: str,
    expected_networks: set[str],
) -> None:
    """Keep existing networking, storage, and host publication unchanged."""
    context = {
        **load_defaults(FREELLMAPI_ROLE),
        "inventory_hostname": "localhost",
        "freellmapi_shared_network": shared_network,
        "freellmapi_client_network": client_network,
        "freellmapi_external_port": 3002,
        "freellmapi_file": {
            "secrets": "/opt/freellmapi/.env",
        },
        "freellmapi_directory": {
            "data": "/opt/freellmapi/data",
        },
    }

    compose = render_compose(FREELLMAPI_ROLE, context)
    service = compose["services"]["freellmapi"]

    assert set(service["networks"]) == expected_networks
    assert service["ports"] == ["127.0.0.1:3002:3001"]
    assert service["environment"]["FREEAPI_DB_PATH"] == "/app/server/data/freeapi.db"
    assert service["environment"]["REQUEST_ANALYTICS_MAX_ROWS"] == "100000"
    assert service["env_file"] == ["/opt/freellmapi/.env"]
    assert service["volumes"][0]["source"] == "/opt/freellmapi/data"

    if "shared" in expected_networks:
        assert compose["networks"]["shared"]["name"] == shared_network
        assert compose["networks"]["shared"]["external"] is True

    if "clients" in expected_networks:
        assert compose["networks"]["clients"]["name"] == client_network
        assert compose["networks"]["clients"]["external"] is True


def test_github_authentication_does_not_log_credentials() -> None:
    """Keep the supplied authentication token out of task logs."""
    tasks = yaml.safe_load(
        (DESKTOP_COMMANDER_ROLE / "tasks/configure/03_gh.yml").read_text(
            encoding="utf-8"
        )
    )
    authentication = [
        task
        for task in tasks
        if "stdin" in task.get("community.docker.docker_container_exec", {})
    ]
    assert len(authentication) == 1
    assert authentication[0]["no_log"] is True


def test_local_integrations_are_opt_in_and_do_not_render_secrets() -> None:
    """Preserve minimal image and container boundary when integrations are enabled."""
    context = desktop_commander_context()
    assert context["desktop_commander_install_agent_tools"] is False
    assert context["desktop_commander_manage_cloudflare"] is False
    assert context["desktop_commander_manage_spaceship"] is False
    disabled = render_template(DESKTOP_COMMANDER_ROLE, "Dockerfile.j2", context)
    assert "COPY agent_tools/" not in disabled
    context.update(
        desktop_commander_build_development_image=True,
        desktop_commander_install_agent_tools=True,
        desktop_commander_cloudflare_api_token="synthetic-cloudflare-token",
        desktop_commander_spaceship_api_key="synthetic-registrar-key",
        desktop_commander_spaceship_api_secret="synthetic-registrar-secret",
    )
    enabled = render_template(DESKTOP_COMMANDER_ROLE, "Dockerfile.j2", context)
    assert "COPY agent_tools/" in enabled
    assert "RUN bash /opt/cookscodeinc/agent-tools/install.sh" in enabled
    compose = render_template(DESKTOP_COMMANDER_ROLE, "compose.yml.j2", context)
    for field in ("cloudflare_api_token", "spaceship_api_key", "spaceship_api_secret"):
        assert context["desktop_commander_" + field] not in enabled + compose
    service = yaml.safe_load(compose)["services"]["desktop_commander"]
    assert service["read_only"] is True
    assert len(service["volumes"]) == 1
    assert service["cap_drop"] == ["ALL"]


def test_local_integration_secret_tasks_are_redacted() -> None:
    """Credentials are passed to the dedicated user only via redacted stdin."""
    tasks = yaml.safe_load(
        (DESKTOP_COMMANDER_ROLE / "tasks/configure/04_agent_tools.yml").read_text()
    )
    assert len(tasks) == 2
    for task in tasks:
        assert task["no_log"] is True
        invocation = task["community.docker.docker_container_exec"]
        assert "stdin" in invocation
        assert invocation["argv"][-1] == "configure"
        assert "env" not in invocation


def test_codex_cli_is_opt_in_and_integrity_locked() -> None:
    context = desktop_commander_context()
    assert context["desktop_commander_install_codex"] is False
    disabled = render_template(DESKTOP_COMMANDER_ROLE, "Dockerfile.j2", context)
    assert "COPY codex_cli/" not in disabled
    context["desktop_commander_install_codex"] = True
    enabled = render_template(DESKTOP_COMMANDER_ROLE, "Dockerfile.j2", context)
    assert "COPY codex_cli/" in enabled
    assert "npm ci --ignore-scripts --omit=dev --no-audit --no-fund" in enabled
    assert "codex-cli 0.169.1" in enabled
    source = DESKTOP_COMMANDER_ROLE / "files/codex_cli"
    package = json.loads((source / "package.json").read_text())
    lock = json.loads((source / "package-lock.json").read_text())
    assert package["dependencies"] == {"@openai/codex": "0.169.1"}
    assert lock["packages"][""]["dependencies"] == package["dependencies"]
    for name, record in lock["packages"].items():
        if name:
            assert record["integrity"].startswith("sha512-")
            assert record["resolved"].startswith("https://registry.npmjs.org/")
    assert "OPENAI_API_KEY" not in enabled
    assert "codex login" not in enabled


def test_claude_code_is_opt_in_and_integrity_locked() -> None:
    context = desktop_commander_context()
    assert context["desktop_commander_install_claude_code"] is False
    disabled = render_template(DESKTOP_COMMANDER_ROLE, "Dockerfile.j2", context)
    assert "COPY claude_code/" not in disabled
    assert "DISABLE_UPDATES" not in disabled
    context["desktop_commander_install_claude_code"] = True
    enabled = render_template(DESKTOP_COMMANDER_ROLE, "Dockerfile.j2", context)
    assert "COPY claude_code/" in enabled
    assert "ENV DISABLE_UPDATES=1" in enabled
    assert "npm ci --ignore-scripts --omit=dev --no-audit --no-fund" in enabled
    assert '"2.1.337 (Claude Code)"' in enabled
    assert "claude-code-${platform}/claude" in enabled
    source = DESKTOP_COMMANDER_ROLE / "files/claude_code"
    package = json.loads((source / "package.json").read_text())
    lock = json.loads((source / "package-lock.json").read_text())
    assert package["dependencies"] == {"@anthropic-ai/claude-code": "2.1.337"}
    assert lock["packages"][""]["dependencies"] == package["dependencies"]
    for name, record in lock["packages"].items():
        if name:
            assert record["version"] == "2.1.337"
            assert record["integrity"].startswith("sha512-")
            assert record["resolved"].startswith("https://registry.npmjs.org/")
    assert "ANTHROPIC_API_KEY" not in enabled
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in enabled
    assert "auth login" not in enabled


BUILD_TOOL_FLAGS = {
    "desktop_commander_install_rust": [
        "rust-1.100.1-${target}.tar.xz",
        "cf0d1dc00dbccc0bc63ec0bdb3da8bafe3e969cb3fbfa36dc5e6205467a50fea",
        "480fe52727ce7372f0b2597c24e462bb3f25d1dc534a05c3e003cf7254e69153",
        "sha256sum --check",
        "--prefix=/opt/rust",
        '"rustc 1.100.1"',
    ],
    "desktop_commander_install_rsvg": ["librsvg2-bin", "rsvg-convert --version"],
    "desktop_commander_install_gtk_dev": [
        "libgtk-4-dev libadwaita-1-dev",
        "--atleast-version=4.8 gtk4",
        "--atleast-version=1.2 libadwaita-1",
    ],
    "desktop_commander_install_segno": ["python3-segno", "import segno"],
}


def test_build_tools_are_separate_opt_in_flags() -> None:
    defaults = yaml.safe_load((DESKTOP_COMMANDER_ROLE / "defaults/main.yml").read_text())
    specs = yaml.safe_load((DESKTOP_COMMANDER_ROLE / "meta/argument_specs.yml").read_text())
    for flag, markers in BUILD_TOOL_FLAGS.items():
        assert defaults[flag] is False
        assert specs["argument_specs"]["main"]["options"][flag]["default"] is False
        context = desktop_commander_context()
        disabled = render_template(DESKTOP_COMMANDER_ROLE, "Dockerfile.j2", context)
        for marker in markers:
            assert marker not in disabled, (flag, marker)
        context[flag] = True
        enabled = render_template(DESKTOP_COMMANDER_ROLE, "Dockerfile.j2", context)
        for marker in markers:
            assert marker in enabled, (flag, marker)
        for other in BUILD_TOOL_FLAGS.keys() - {flag}:
            assert BUILD_TOOL_FLAGS[other][0] not in enabled, (flag, other)


def test_rust_download_is_pinned_and_verified() -> None:
    context = desktop_commander_context()
    context["desktop_commander_install_rust"] = True
    enabled = render_template(DESKTOP_COMMANDER_ROLE, "Dockerfile.j2", context)
    assert "https://static.rust-lang.org/dist/2026-11-27/rust-1.100.1-" in enabled
    assert "--proto '=https'" in enabled
    # The checksum is checked before the tarball is unpacked or run.
    assert enabled.index("sha256sum --check") < enabled.index("tar -xJf")
    assert "rustup" not in enabled


HOME_ACL_CASES = [
    # (stat mode, getfacl lines, accepted)
    ("0700", None, True),
    # The owner's traverse-only inbox ACL (ansible-config infrastructure_observation.yml).
    (
        "0710",
        ["user::rwx", "user:owner:--x", "group::---", "mask::--x", "other::---"],
        True,
    ),
    ("0710", ["user::rwx", "group::--x", "other::---"], False),  # plain chmod 710
    (
        "0710",
        ["user::rwx", "user:owner:r-x", "group::---", "mask::--x", "other::---"],
        False,
    ),
    (
        "0710",
        ["user::rwx", "group::---", "group:docker:--x", "mask::--x", "other::---"],
        False,
    ),
    ("0710", ["user::rwx", "group::---", "mask::--x", "other::---"], False),
    ("0750", None, False),
    ("0755", None, False),
]


@pytest.mark.parametrize(("mode", "acl", "accepted"), HOME_ACL_CASES)
def test_home_mode_accepts_only_traverse_only_acl(
    tmp_path: Path, mode: str, acl: list[str] | None, accepted: bool
) -> None:
    playbook_bin = shutil.which("ansible-playbook")
    if playbook_bin is None:
        pytest.skip("ansible-playbook is not installed")
    tasks = yaml.safe_load(
        (DESKTOP_COMMANDER_ROLE / "tasks/preflight/02_inputs.yml").read_text()
    )
    check = next(
        t for t in tasks if t["name"] == "Verify dedicated account ownership, permissions, and path"
    )
    home = {"stat": {"mode": mode}}
    facts: dict[str, Any] = {"desktop_commander_home_status": home}
    if acl is not None:
        facts["desktop_commander_home_acl"] = {"stdout_lines": acl}
    play = [
        {
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "vars": {**facts, **check["vars"]},
            "tasks": [
                {
                    "name": "mode rule",
                    "ansible.builtin.assert": {"that": [check["ansible.builtin.assert"]["that"][-1]]},
                }
            ],
        }
    ]
    path = tmp_path / "play.yml"
    path.write_text(yaml.safe_dump(play))
    result = subprocess.run(
        [playbook_bin, "-i", "localhost,", str(path)],
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "ANSIBLE_NOCOWS": "1", "ANSIBLE_LOCALHOST_WARNING": "0"},
    )
    assert (result.returncode == 0) is accepted, result.stdout[-2000:]


def test_ansible_toolchain_is_opt_in_and_hash_locked() -> None:
    context = desktop_commander_context()
    assert context["desktop_commander_install_ansible"] is False
    disabled = render_template(DESKTOP_COMMANDER_ROLE, "Dockerfile.j2", context)
    assert "ansible_toolchain" not in disabled
    context["desktop_commander_install_ansible"] = True
    enabled = render_template(DESKTOP_COMMANDER_ROLE, "Dockerfile.j2", context)
    assert "COPY ansible_toolchain/ /opt/cookscodeinc/ansible-toolchain/" in enabled
    assert "--require-hashes -r /opt/cookscodeinc/ansible-toolchain/" in enabled
    assert '= "2.19.15"' in enabled
    for secret in (
        "ansible_vault_password",
        "vault_password_file",
        "--vault-",
        "id_rsa",
        "id_ed25519",
        "--inventory",
    ):
        assert secret not in enabled.lower()
    lock = DESKTOP_COMMANDER_ROLE / "files/ansible_toolchain/requirements.lock"
    lines = [line for line in lock.read_text().splitlines() if line.strip()]
    assert lines
    for line in lines:
        name, _, rest = line.partition("==")
        assert name and "--hash=sha256:" in rest, line
    pins = {
        line.split("==")[0].lower(): line.split("==")[1].split()[0] for line in lines
    }
    assert pins["ansible-core"] == "2.19.15"
    assert pins["ansible-lint"] == "26.11.1"


def test_website_verification_toolchain_is_opt_in() -> None:
    """Keep web testing optional and preserve the sandbox."""
    context = desktop_commander_context()
    option = "desktop_commander_install_web_test_tools"
    assert context[option] is False
    specs = yaml.safe_load(
        (DESKTOP_COMMANDER_ROLE / "meta/argument_specs.yml").read_text()
    )
    assert specs["argument_specs"]["main"]["options"][option]["default"] is False
    disabled = render_template(DESKTOP_COMMANDER_ROLE, "Dockerfile.j2", context)
    assert "AS web_test_ruby" not in disabled
    assert "gem install bundler --version 2.5.23" not in disabled
    context.update(
        desktop_commander_build_development_image=True,
        desktop_commander_install_web_test_tools=True,
    )
    enabled = render_template(DESKTOP_COMMANDER_ROLE, "Dockerfile.j2", context)
    assert "ruby:3.3.14-bookworm@sha256:" in enabled
    assert "gem install bundler --version 2.5.23" in enabled
    assert "chromium --version" in enabled
    assert "USER agent" in enabled
    service = render_compose(DESKTOP_COMMANDER_ROLE, context)["services"][
        "desktop_commander"
    ]
    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert len(service["volumes"]) == 1
    assert "noexec" in service["tmpfs"][0]


def test_deepseek_harness_is_opt_in_and_integrity_locked() -> None:
    context = desktop_commander_context()
    assert context["desktop_commander_install_deepseek"] is False
    assert context["desktop_commander_deepseek_provider"] == "api"
    disabled = render_template(DESKTOP_COMMANDER_ROLE, "Dockerfile.j2", context)
    assert "COPY deepseek_cli/" not in disabled
    assert "NARB_DISABLE_NATIVE_CACHE" not in disabled
    context.update(
        desktop_commander_install_deepseek=True,
        desktop_commander_deepseek_api_key="sk-synthetic-deepseek-key",
    )
    enabled = render_template(DESKTOP_COMMANDER_ROLE, "Dockerfile.j2", context)
    assert "COPY deepseek_cli/" in enabled
    assert "npm ci --ignore-scripts --omit=dev --no-audit --no-fund" in enabled
    assert '= "0.2.2-rc.5"' in enabled
    assert 'ENV NARB_DISABLE_NATIVE_CACHE="1"' in enabled
    compose = render_template(DESKTOP_COMMANDER_ROLE, "compose.yml.j2", context)
    assert "sk-synthetic-deepseek-key" not in enabled + compose
    source = DESKTOP_COMMANDER_ROLE / "files/deepseek_cli"
    package = json.loads((source / "package.json").read_text())
    lock = json.loads((source / "package-lock.json").read_text())
    assert package["dependencies"] == {"@deepseek-ai/dsh": "0.2.2-rc.5"}
    assert lock["packages"][""]["dependencies"] == package["dependencies"]
    for name, record in lock["packages"].items():
        if name:
            assert record["integrity"].startswith("sha512-")
            assert record["resolved"].startswith("https://registry.npmjs.org/")


@pytest.mark.parametrize("provider", ["api", "ollama"])
def test_deepseek_patch_selects_the_model_route(provider: str) -> None:
    context = desktop_commander_context()
    context.update(
        desktop_commander_deepseek_provider=provider,
        desktop_commander_deepseek_ollama_url="http://ollama:11434/v1",
        desktop_commander_deepseek_ollama_model="deepseek-r1:14b",
    )
    patch = yaml.safe_load(render_template(DESKTOP_COMMANDER_ROLE, "deepseek.cordis.patch.yml.j2", context))
    assert isinstance(patch, list)
    if provider == "api":
        assert patch == []
        return
    entries = {entry["id"]: entry["config"] for entry in patch}
    route = entries["llm-pi-ai"]["providers"]["ollama"]
    assert route["baseURL"] == "http://ollama:11434/v1"
    assert route["api"] == "openai-completions"
    assert route["apiKeyEnv"] == "OLLAMA_API_KEY"
    assert route["models"] == [{"id": "deepseek-r1:14b"}]
    assert entries["agent-default-model"] == {"provider": "ollama", "model": "deepseek-r1:14b"}


def test_deepseek_credentials_task_is_redacted() -> None:
    tasks = yaml.safe_load((DESKTOP_COMMANDER_ROLE / "tasks/configure/06_deepseek.yml").read_text())
    invocation = tasks[0]["community.docker.docker_container_exec"]
    assert tasks[0]["no_log"] is True
    assert "stdin" in invocation
    assert "env" not in invocation
    assert invocation["argv"][-1] == "/opt/cookscodeinc/deepseek-cli/configure.py"
    specs = yaml.safe_load((DESKTOP_COMMANDER_ROLE / "meta/argument_specs.yml").read_text())
    options = specs["argument_specs"]["main"]["options"]
    assert options["desktop_commander_deepseek_api_key"]["no_log"] is True


def run_deepseek_configure(home: Path, request: dict[str, Any]) -> list[str]:
    result = subprocess.run(
        [sys.executable, "-I", str(DESKTOP_COMMANDER_ROLE / "files/deepseek_cli/configure.py")],
        input=json.dumps(request),
        capture_output=True,
        text=True,
        env={**os.environ, "HOME": str(home)},
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def test_deepseek_configure_updates_only_managed_values(tmp_path: Path) -> None:
    dsh = tmp_path / ".dsh"
    dsh.mkdir(mode=0o700)
    (dsh / ".env").write_text("KEEP_ME=1\nexport DEEPSEEK_API_KEY=old\n")
    first = run_deepseek_configure(
        tmp_path, {"patch": "[]\n", "set": {"DEEPSEEK_API_KEY": "sk-new"}, "unset": ["OLLAMA_API_KEY"]}
    )
    assert first == ["changed", "api-key-configured=true"]
    assert (dsh / ".env").read_text() == "KEEP_ME=1\nDEEPSEEK_API_KEY=sk-new\n"
    assert (dsh / "cordis.patch.yml").read_text() == "[]\n"
    assert (dsh / ".env").stat().st_mode & 0o777 == 0o600
    again = run_deepseek_configure(tmp_path, {"patch": "[]\n", "set": {}, "unset": ["OLLAMA_API_KEY"]})
    assert again == ["ok", "api-key-configured=true"]
    assert "sk-new" not in "".join(first + again)


def test_deepseek_configure_refuses_symlinked_files(tmp_path: Path) -> None:
    dsh = tmp_path / ".dsh"
    dsh.mkdir(mode=0o700)
    target = tmp_path / "elsewhere"
    target.write_text("untouched\n")
    (dsh / "cordis.patch.yml").symlink_to(target)
    result = subprocess.run(
        [sys.executable, "-I", str(DESKTOP_COMMANDER_ROLE / "files/deepseek_cli/configure.py")],
        input=json.dumps({"patch": "[]\n"}),
        capture_output=True,
        text=True,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        check=False,
    )
    assert result.returncode != 0
    assert "cannot be opened safely" in result.stderr
    assert target.read_text() == "untouched\n"
