"""Regression checks for Docker collection role structure and configuration."""

from pathlib import Path
from typing import Any

import pytest
import yaml
from jinja2 import Environment, StrictUndefined, meta

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
ROLES_DIRECTORY = REPOSITORY_ROOT / "roles"

ROLES = sorted(path for path in ROLES_DIRECTORY.iterdir() if path.is_dir())

COMPOSE_ROLES = [
    role
    for role in ROLES
    if (role / "templates" / "compose.yml.j2").is_file()
    or (role / "templates" / "docker-compose.yml.j2").is_file()
]

SPECIFIED_ROLES = [
    role for role in ROLES if (role / "meta" / "argument_specs.yml").is_file()
]


def load_yaml(path: Path) -> Any:
    """Load a YAML configuration file."""
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("role", ROLES, ids=lambda role: role.name)
def test_role_defaults_exist(role: Path) -> None:
    """Require every role to define its default configuration."""
    assert (role / "defaults" / "main.yml").is_file()


@pytest.mark.parametrize("role", ROLES, ids=lambda role: role.name)
def test_role_tasks_exist(role: Path) -> None:
    """Require every role to provide a task entry point."""
    assert (role / "tasks" / "main.yml").is_file()


@pytest.mark.parametrize("role", ROLES, ids=lambda role: role.name)
def test_role_defaults_are_valid(role: Path) -> None:
    """Require defaults to contain a valid YAML mapping."""
    defaults = load_yaml(role / "defaults" / "main.yml")

    assert isinstance(defaults, dict)


@pytest.mark.parametrize("role", ROLES, ids=lambda role: role.name)
def test_role_tasks_are_valid(role: Path) -> None:
    """Require the task entry point to contain valid YAML."""
    tasks = load_yaml(role / "tasks" / "main.yml")

    assert isinstance(tasks, list)
    assert tasks


@pytest.mark.parametrize("role", ROLES, ids=lambda role: role.name)
def test_role_variable_namespace(role: Path) -> None:
    """Keep public role defaults within their respective namespaces."""
    defaults = load_yaml(role / "defaults" / "main.yml")
    prefix = f"{role.name}_"

    invalid_variables = [
        variable for variable in defaults if not variable.startswith(prefix)
    ]

    assert not invalid_variables, (
        f"{role.name} contains incorrectly namespaced variables: "
        f"{invalid_variables}"
    )


@pytest.mark.parametrize("role", SPECIFIED_ROLES, ids=lambda role: role.name)
def test_role_argument_specs_are_valid(role: Path) -> None:
    """Require a valid main argument specification."""
    specifications = load_yaml(role / "meta" / "argument_specs.yml")

    assert isinstance(specifications, dict)
    assert "argument_specs" in specifications
    assert "main" in specifications["argument_specs"]
    assert "options" in specifications["argument_specs"]["main"]


def resolve_default(
    variable: str, defaults: dict[str, Any], visited: frozenset[str] = frozenset()
) -> Any:
    """Resolve derived string defaults using only the role's default values."""
    assert variable not in visited, f"Circular default reference: {variable}"
    value = defaults[variable]
    if not isinstance(value, str) or "{{" not in value:
        return value
    env = Environment(undefined=StrictUndefined, autoescape=False)
    references = meta.find_undeclared_variables(env.parse(value))
    context = {
        ref: resolve_default(ref, defaults, visited | {variable}) for ref in references
    }
    return env.from_string(value).render(context)


def test_resolve_derived_path_defaults() -> None:
    """Resolve nested default paths without silently accepting mismatches."""
    defaults = {
        "base": "/opt/example",
        "workspace": "{{ base }}/workspace",
        "reports": "{{ workspace }}/reports",
    }
    assert resolve_default("reports", defaults) == "/opt/example/workspace/reports"
    assert resolve_default("reports", defaults) != "/opt/wrong/reports"


@pytest.mark.parametrize("role", SPECIFIED_ROLES, ids=lambda role: role.name)
def test_role_argument_defaults_are_consistent(role: Path) -> None:
    """Keep documented argument defaults synchronized with role defaults."""
    defaults = load_yaml(role / "defaults" / "main.yml")
    specifications = load_yaml(role / "meta" / "argument_specs.yml")
    options = specifications["argument_specs"]["main"]["options"]

    for variable, specification in options.items():
        if variable not in defaults or "default" not in specification:
            continue

        expected = specification["default"]
        actual = defaults[variable]
        if isinstance(expected, str) and "{{" not in expected:
            actual = resolve_default(variable, defaults)
        assert actual == expected, f"{role.name}: inconsistent default for {variable}"


@pytest.mark.parametrize("role", SPECIFIED_ROLES, ids=lambda role: role.name)
def test_role_default_choices_are_valid(role: Path) -> None:
    """Require default values to satisfy declared argument choices."""
    defaults = load_yaml(role / "defaults" / "main.yml")
    specifications = load_yaml(role / "meta" / "argument_specs.yml")
    options = specifications["argument_specs"]["main"]["options"]

    for variable, specification in options.items():
        if variable not in defaults or "choices" not in specification:
            continue

        value = defaults[variable]
        choices = specification["choices"]

        if isinstance(value, str) and "{{" in value:
            continue

        if isinstance(value, list):
            assert all(item in choices for item in value), variable
        else:
            assert value in choices, variable


@pytest.mark.parametrize("role", COMPOSE_ROLES, ids=lambda role: role.name)
def test_role_compose_template_defines_services(role: Path) -> None:
    """Require container templates to define Compose services."""
    template = role / "templates" / "compose.yml.j2"

    if not template.is_file():
        template = role / "templates" / "docker-compose.yml.j2"

    content = template.read_text(encoding="utf-8")

    assert "services:" in content


@pytest.mark.parametrize("role", ROLES, ids=lambda role: role.name)
def test_role_yaml_files_are_valid(role: Path) -> None:
    """Validate YAML syntax throughout each role."""
    yaml_files = sorted(
        [
            *role.rglob("*.yml"),
            *role.rglob("*.yaml"),
        ]
    )

    for path in yaml_files:
        load_yaml(path)


@pytest.mark.parametrize(
    "role",
    [
        "frigate_nvr",
        "headscale",
        "hello_world",
        "nvidia",
        "ollama",
        "px4",
        "ros2",
        "unifi_os_server",
    ],
)
def test_roles_without_direct_podman_modules_need_no_collection(role: str) -> None:
    """Keep delegated Compose lifecycle independent of optional Podman modules."""
    directory = ROLES_DIRECTORY / role
    metadata = load_yaml(directory / "meta/main.yml")
    assert "containers.podman" not in metadata["collections"]
    assert "community.docker" in metadata["collections"]
    for task_file in (directory / "tasks").rglob("*.yml"):
        assert "containers.podman." not in task_file.read_text(encoding="utf-8")


def test_timesketch_preserves_direct_podman_dependency() -> None:
    """Do not remove metadata for the role that uses the actual Podman module."""
    directory = ROLES_DIRECTORY / "timesketch"
    metadata = load_yaml(directory / "meta/main.yml")
    assert "containers.podman" in metadata["collections"]
    assert "containers.podman.podman_container:" in (
        directory / "tasks/configure/02_database.yml"
    ).read_text(encoding="utf-8")
