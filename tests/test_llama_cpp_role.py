# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Verify isolated inference service and benchmark contracts."""

import argparse
import json
import runpy
from pathlib import Path
from types import FunctionType
from typing import Any, cast
from unittest.mock import Mock

import pytest
import yaml
from jinja2 import Environment, StrictUndefined

ROLE = Path(__file__).resolve().parents[1] / "roles" / "llama_cpp"


def render(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Render Compose with fixture-only paths and variables."""
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
    defaults.update(overrides or {})
    defaults["llama_cpp_model_filename"] = "fixture.gguf"
    defaults["llama_cpp_directory"] = {"models": "/opt/llama_cpp/models"}
    defaults["llama_cpp_effective_image"] = (
        "local/llama-cpp:fixture"
        if defaults["llama_cpp_build_from_source"]
        else defaults["llama_cpp_image"]
    )
    env = Environment(undefined=StrictUndefined, trim_blocks=True)
    env.filters["to_json"] = json.dumps
    env.filters["bool"] = bool
    template = env.from_string((ROLE / "templates/compose.yml.j2").read_text())
    return cast(
        dict[str, Any],
        yaml.safe_load(template.render(defaults))["services"]["llama_cpp"],
    )


def test_gpu_server_is_isolated() -> None:
    """Require loopback binding, a read-only mount and explicit GPU selection."""
    service = render()
    assert service["ports"] == ["127.0.0.1:8082:8080"]
    assert service["volumes"] == ["/opt/llama_cpp/models:/models:ro"]
    assert service["cap_drop"] == ["ALL"]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert "privileged" not in service
    assert service["deploy"]["resources"]["reservations"]["devices"] == [
        {"driver": "nvidia", "device_ids": ["0"], "capabilities": ["gpu"]}
    ]
    assert service["pull_policy"] == "missing"
    assert service["command"][-2:] == ["--n-gpu-layers", "99"]


def test_custom_image_is_never_pulled_and_cpu_mode_omits_gpu() -> None:
    """Do not pull a locally built tag or expose GPUs to CPU-only instances."""
    service = render({"llama_cpp_build_from_source": True, "llama_cpp_gpu_layers": 0})
    assert service["image"] == "local/llama-cpp:fixture"
    assert service["pull_policy"] == "never"
    assert "deploy" not in service
    assert "environment" not in service
    assert service["command"][-2:] == ["--n-gpu-layers", "0"]


def test_source_build_and_lifecycle_contract() -> None:
    """Use the immutable revision and preserve model files at retirement."""
    tasks = yaml.safe_load((ROLE / "tasks/configure/01_seed.yml").read_text())
    source = next(t["ansible.builtin.git"] for t in tasks if "ansible.builtin.git" in t)
    build = next(
        t["community.docker.docker_image_build"]
        for t in tasks
        if "community.docker.docker_image_build" in t
    )
    assert source["version"] == "{{ llama_cpp_source_revision }}"
    assert source["force"] is False
    assert build["args"]["CUDA_DOCKER_ARCH"] == "{{ llama_cpp_cuda_architecture }}"
    assert build["dockerfile"] == ".devops/cuda.Dockerfile"
    assert build["target"] == "server"
    assert build["rebuild"] == "never"
    teardown = yaml.safe_load((ROLE / "tasks/state/teardown.yml").read_text())
    assert [
        t["ansible.builtin.file"]["path"]
        for t in teardown
        if "ansible.builtin.file" in t
    ] == ["{{ llama_cpp_file.compose }}"]


@pytest.fixture
def benchmark() -> FunctionType:
    """Load the script without contacting a real inference server."""
    return cast(
        FunctionType, runpy.run_path(str(ROLE / "files/benchmark.py"))["benchmark"]
    )


def arguments(engine: str) -> argparse.Namespace:
    return argparse.Namespace(
        engine=engine,
        model="fixture:7b" if engine == "ollama" else "",
        port=11434 if engine == "ollama" else 8082,
        context=8192,
        tokens=32,
        repeats=1,
        timeout=10,
        weights_sha256="a" * 64,
        prompt_file=None,
    )


def test_ollama_measurement_uses_local_weights_and_nanosecond_timings(
    benchmark: FunctionType,
) -> None:
    fake = Mock(
        side_effect=[
            {"models": [{"name": "fixture:7b", "size": 10, "digest": "fixture"}]},
            {
                "done": True,
                "prompt_eval_count": 100,
                "prompt_eval_duration": 2_000_000_000,
                "eval_count": 30,
                "eval_duration": 3_000_000_000,
            },
            {
                "models": [
                    {
                        "name": "fixture:7b",
                        "size": 100,
                        "size_vram": 90,
                        "context_length": 8192,
                    }
                ]
            },
        ]
    )
    benchmark.__globals__["request"] = fake
    benchmark.__globals__["gpu_snapshot"] = lambda: []
    report = benchmark(arguments("ollama"))
    assert report["median_prompt_tokens_per_second"] == 50
    assert report["median_generation_tokens_per_second"] == 10
    assert report["trials"][0]["allocation"]["vram_bytes"] == 90
    assert fake.call_args_list[1].args[2]["raw"] is True
    assert fake.call_args_list[1].args[2]["options"]["num_ctx"] == 8192


def test_llama_measurement_uses_millisecond_timings(benchmark: FunctionType) -> None:
    fake = Mock(
        side_effect=[
            {
                "default_generation_settings": {"n_ctx": 8192},
                "total_slots": 1,
                "model_path": "/models/fixture.gguf",
            },
            {
                "truncated": False,
                "timings": {
                    "prompt_n": 100,
                    "prompt_ms": 2000,
                    "predicted_n": 30,
                    "predicted_ms": 3000,
                },
            },
        ]
    )
    benchmark.__globals__["request"] = fake
    benchmark.__globals__["gpu_snapshot"] = lambda: []
    report = benchmark(arguments("llama_cpp"))
    assert report["median_prompt_tokens_per_second"] == 50
    assert report["median_generation_tokens_per_second"] == 10
    assert fake.call_args_list[1].args[2]["cache_prompt"] is False


@pytest.mark.parametrize("remote", [None, "https://example.invalid"])
def test_rejects_missing_or_remote_ollama_model(
    benchmark: FunctionType, remote: str | None
) -> None:
    models = (
        []
        if remote is None
        else [{"name": "fixture:7b", "size": 100, "remote_host": remote}]
    )
    fake = Mock(return_value={"models": models})
    benchmark.__globals__["request"] = fake
    with pytest.raises(ValueError, match="installed local Ollama model"):
        benchmark(arguments("ollama"))
    assert fake.call_count == 1


def test_rejects_wrong_llama_context_before_generation(benchmark: FunctionType) -> None:
    fake = Mock(return_value={"default_generation_settings": {"n_ctx": 4096}})
    benchmark.__globals__["request"] = fake
    with pytest.raises(ValueError, match="requested context"):
        benchmark(arguments("llama_cpp"))
    assert fake.call_count == 1


def test_model_checksum_required_before_build() -> None:
    """Reject an unknown or changed weights file before building an image."""
    main = (ROLE / "tasks/main.yml").read_text()
    assert 'llama_cpp_model_sha256 is match("^[0-9a-f]{64}$")' in main
    tasks = yaml.safe_load((ROLE / "tasks/configure/01_seed.yml").read_text())
    index = next(
        i
        for i, task in enumerate(tasks)
        if task["name"] == "Require the expected model checksum"
    )
    build_index = next(
        i
        for i, task in enumerate(tasks)
        if "community.docker.docker_image_build" in task
    )
    assert index < build_index
    assert tasks[index - 1]["ansible.builtin.stat"]["checksum_algorithm"] == "sha256"
    assert tasks[index - 1]["ansible.builtin.stat"]["follow"] is False
    assert (
        'llama_cpp_model_checksum.stat.checksum | default("") == llama_cpp_model_sha256'
        in tasks[index]["ansible.builtin.assert"]["that"]
    )
