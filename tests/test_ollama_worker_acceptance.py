# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Check the bounded synthetic local model acceptance without live inference."""

import json
import subprocess
import sys
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from pathlib import Path
from threading import Barrier, Lock, Thread
from typing import Any
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "roles/ollama/files"))
try:
    worker = import_module("worker_acceptance")
finally:
    sys.path.pop(0)

MODEL = "qwen2.5-coder:7b"
DIGEST = "a" * 64
IDENTITY = "b" * 64
TAGS = {"models": [{"name": MODEL, "digest": DIGEST, "details": {"format": "gguf"}}]}
RESPONSE = {
    "model": MODEL,
    "done": True,
    "done_reason": "stop",
    "eval_count": 18,
    "message": {"role": "assistant", "content": '{"expression":"-a if a < 0 else a"}'},
}


def test_explicit_approval_is_required() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            str(ROOT / "roles/ollama/files/worker_acceptance.py"),
            "--model",
            MODEL,
            "--digest",
            DIGEST,
        ],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 1
    assert "no retry or fallback" in result.stderr


@pytest.mark.parametrize(
    "output",
    [
        "a",
        "a.__class__",
        "__import__('os').system('id')",
        "a if a >= b else open('secret')",
        "9 ** 999999",
        "True",
        "(lambda: 1)()",
    ],
)
def test_generated_code_is_not_executed(output: str) -> None:
    with pytest.raises(ValueError):
        worker.validate_solution("maximum", output)


def test_duplicate_json_keys_are_denied() -> None:
    with pytest.raises(ValueError):
        worker.decode('{"expression":"a","expression":"b"}')


def test_installed_model_filter() -> None:
    rows = [
        *TAGS["models"],
        {"name": "remote:cloud", "digest": DIGEST, "details": {"format": "gguf"}},
        {
            "name": "remote:latest",
            "digest": DIGEST,
            "remote_host": "test",
            "details": {"format": "gguf"},
        },
        {"name": "invalid:latest", "digest": DIGEST, "details": {}},
    ]
    with patch.object(worker, "http_json", return_value={"models": rows}):
        assert worker.installed_models() == {MODEL: DIGEST}


@pytest.mark.parametrize(
    "fields",
    [
        "false|true",
        "true|false",
        "true|",
        "true|truetrue",
        "true|truefalse",
        "true|falsetrue",
    ],
)
def test_backend_cloud_guard(fields: str) -> None:
    output = f'{IDENTITY}|{fields}|[{{"HostIp":"127.0.0.1","HostPort":"11434"}}]'
    with patch.object(
        worker.subprocess,
        "run",
        return_value=subprocess.CompletedProcess([], 0, output, ""),
    ):
        with pytest.raises(ValueError):
            worker.inspect_backend("ollama")


def test_backend_guard_uses_local_docker_and_no_inherited_credentials() -> None:
    output = f'{IDENTITY}|true|true|[{{"HostIp":"127.0.0.1","HostPort":"11434"}}]'
    with patch.object(
        worker.subprocess,
        "run",
        return_value=subprocess.CompletedProcess([], 0, output, ""),
    ) as command:
        assert worker.inspect_backend("ollama") == IDENTITY
        assert command.call_args.args[0][:3] == [
            "/usr/bin/docker",
            "--host",
            "unix:///var/run/docker.sock",
        ]
        assert set(command.call_args.kwargs["env"]) == {"PATH", "LANG"}
        assert command.call_args.kwargs["timeout"] == 10


def test_guard_refuses_other_port() -> None:
    output = f'{IDENTITY}|true|true|[{{"HostIp":"127.0.0.1","HostPort":"11435"}}]'
    with patch.object(
        worker.subprocess,
        "run",
        return_value=subprocess.CompletedProcess([], 0, output, ""),
    ):
        with pytest.raises(ValueError):
            worker.inspect_backend("ollama")


@pytest.mark.parametrize(
    "change",
    [
        {"model": "other:latest"},
        {"eval_count": 129},
        {"done": False},
        {"done_reason": "length"},
        {"message": {"role": "assistant", "tool_calls": [{}]}},
    ],
)
def test_model_response_guards(change: dict[str, Any]) -> None:
    with (
        patch.object(worker, "installed_models", return_value={MODEL: DIGEST}),
        patch.object(
            worker, "http_json", return_value={**RESPONSE, **change}
        ) as request,
    ):
        with pytest.raises(ValueError):
            worker.run_task(MODEL, DIGEST, "absolute")
        assert request.call_count == 1


def test_digest_mismatch_prevents_request() -> None:
    with (
        patch.object(worker, "installed_models", return_value={MODEL: "c" * 64}),
        patch.object(worker, "http_json") as request,
    ):
        with pytest.raises(ValueError):
            worker.run_task(MODEL, DIGEST, "absolute")
        request.assert_not_called()


def test_model_digest_rechecked() -> None:
    with (
        patch.object(
            worker, "installed_models", side_effect=[{MODEL: DIGEST}, {MODEL: "c" * 64}]
        ),
        patch.object(worker, "http_json", return_value=RESPONSE),
    ):
        with pytest.raises(ValueError):
            worker.run_task(MODEL, DIGEST, "absolute")


def test_preflight_failure_stops_before_any_child() -> None:
    with (
        patch.object(worker, "inspect_backend", side_effect=ValueError("cloud guard")),
        patch.object(worker, "invoke_child") as child,
    ):
        with pytest.raises(ValueError):
            worker.acceptance("ollama", MODEL, DIGEST, 2)
        child.assert_not_called()


@pytest.fixture
def endpoint() -> Iterator[tuple[int, list[dict[str, Any]]]]:
    """Use actual loopback HTTP, and require overlap for both task requests."""
    barrier = Barrier(2, timeout=5)
    lock = Lock()
    requests: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            pass

        def reply(self, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            assert self.path == "/api/tags"
            self.reply(TAGS)

        def do_POST(self) -> None:
            assert self.path == "/api/chat"
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            with lock:
                requests.append(body)
            barrier.wait()
            task = (
                "absolute"
                if "absolute" in body["messages"][0]["content"]
                else "maximum"
            )
            expression = (
                "-a if a < 0 else a" if task == "absolute" else "a if a >= b else b"
            )
            self.reply(
                {
                    **RESPONSE,
                    "message": {
                        "role": "assistant",
                        "content": json.dumps({"expression": expression}),
                    },
                }
            )

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port, requests
        finally:
            server.shutdown()
            thread.join(timeout=5)
            assert not thread.is_alive()


def test_two_requests_overlap_with_independent_verification(
    endpoint: tuple[int, list[dict[str, Any]]],
) -> None:
    port, requests = endpoint

    # Use actual child processes; only the test substitutes the ephemeral mock port.
    def child(container: str, model: str, digest: str, task: str) -> dict[str, Any]:
        command = [
            sys.executable,
            "-I",
            "-c",
            "import importlib.util,json,sys; "
            "s=importlib.util.spec_from_file_location('worker',sys.argv[1]); "
            "m=importlib.util.module_from_spec(s);s.loader.exec_module(m);"
            "m.PORT=int(sys.argv[2]);print(json.dumps(m.run_task(*sys.argv[3:])))",
            str(ROOT / "roles/ollama/files/worker_acceptance.py"),
            str(port),
            model,
            digest,
            task,
        ]
        result = subprocess.run(
            command, env=worker.ENVIRONMENT, capture_output=True, timeout=10, check=True
        )
        return dict(worker.decode(result.stdout))

    with (
        patch.object(worker, "PORT", port),
        patch.object(worker, "inspect_backend", return_value=IDENTITY),
        patch.object(worker, "invoke_child", side_effect=child),
    ):
        evidence = worker.acceptance("ollama", MODEL, DIGEST, 2)
    assert evidence["worker_authorized"] is False
    assert evidence["task_count"] == len(requests) == 2
    assert sum(r["test_cases"] for r in evidence["results"]) == 1250
    for request in requests:
        assert request["model"] == MODEL
        assert request["options"]["num_predict"] == 128
        assert request["stream"] is False
        assert "tools" not in request


def test_child_deadline_and_minimal_environment() -> None:
    with patch.object(
        worker.subprocess, "run", side_effect=subprocess.TimeoutExpired("test", 150)
    ) as command:
        with pytest.raises(subprocess.TimeoutExpired):
            worker.invoke_child("ollama", MODEL, DIGEST, "absolute")
        assert command.call_args.kwargs["timeout"] == 150
        assert set(command.call_args.kwargs["env"]) == {"PATH", "LANG", "HOME"}
        assert (
            command.call_args.kwargs["cwd"] == command.call_args.kwargs["env"]["HOME"]
        )


def test_role_option_is_opt_in() -> None:
    defaults = (ROOT / "roles/ollama/defaults/main.yml").read_text()
    template = (ROOT / "roles/ollama/templates/compose.yml.j2").read_text()
    spec = (ROOT / "roles/ollama/meta/argument_specs.yml").read_text()
    assert "ollama_backend_disable_cloud: false" in defaults
    assert (
        '{% if ollama_backend_disable_cloud | bool %}\n      OLLAMA_NO_CLOUD: "1"\n{% endif %}'
        in template
    )
    assert (
        'ollama_backend_disable_cloud:\n        type: "bool"\n        default: false'
        in spec
    )
