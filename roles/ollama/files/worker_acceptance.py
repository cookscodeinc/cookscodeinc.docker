# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Verify bounded local model responses without executing generated code."""

from __future__ import annotations

import argparse
import ast
import hashlib
import http.client
import json
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

HOST = "127.0.0.1"
PORT = 11434
MAX_RESPONSE = 16384
MAX_INVENTORY = 262144
MAX_TOKENS = 128
DOMAIN = range(-12, 13)
MODEL_PATTERN = re.compile(r"[A-Za-z0-9_.-]{1,100}:[A-Za-z0-9_.-]{1,50}\Z")
DIGEST_PATTERN = re.compile(r"[0-9a-f]{64}\Z")
CONTAINER_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
TASKS = {
    "absolute": "Return the absolute value of integer a.",
    "maximum": "Return the greater of integers a and b.",
}
ENVIRONMENT = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
INSPECT_FORMAT = (
    "{{.Id}}|{{.State.Running}}|"
    '{{range .Config.Env}}{{if eq (printf "%.16s" .) "OLLAMA_NO_CLOUD="}}'
    '{{if eq . "OLLAMA_NO_CLOUD=1"}}true{{else}}false{{end}}{{end}}{{end}}|'
    '{{json (index .NetworkSettings.Ports "11434/tcp")}}'
)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        require(key not in result, "Duplicate JSON key")
        result[key] = value
    return result


def decode(raw: bytes | str, limit: int = MAX_RESPONSE) -> dict[str, Any]:
    require(isinstance(raw, (bytes, str)) and len(raw) <= limit, "Invalid JSON size")
    obj = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(obj, dict):
        raise ValueError("Expected JSON object")
    return obj


def compare(op: ast.cmpop, left: int, right: int) -> bool:
    if isinstance(op, ast.GtE):
        return left >= right
    if isinstance(op, ast.Gt):
        return left > right
    if isinstance(op, ast.LtE):
        return left <= right
    if isinstance(op, ast.Lt):
        return left < right
    raise ValueError("Comparison outside restricted grammar")


def expression_value(node: ast.AST, a: int, b: int) -> int | bool:
    """Interpret only a small grammar; inspect even unreachable branches."""
    if isinstance(node, ast.Name) and node.id in ("a", "b"):
        return a if node.id == "a" else b
    if isinstance(node, ast.Constant) and type(node.value) is int:
        if -16 <= node.value <= 16:
            return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        value = expression_value(node.operand, a, b)
        require(type(value) is int, "Invalid unary operand")
        return -int(value)
    if isinstance(node, ast.Compare) and len(node.ops) == len(node.comparators) == 1:
        left = expression_value(node.left, a, b)
        right = expression_value(node.comparators[0], a, b)
        require(type(left) is int and type(right) is int, "Invalid comparison")
        return compare(node.ops[0], int(left), int(right))
    if isinstance(node, ast.IfExp):
        condition = expression_value(node.test, a, b)
        require(type(condition) is bool, "Invalid condition")
        yes = expression_value(node.body, a, b)
        no = expression_value(node.orelse, a, b)
        require(type(yes) is int and type(no) is int, "Invalid branch")
        return yes if condition else no
    raise ValueError("Expression outside restricted grammar")


def validate_solution(task: str, source: str) -> str:
    require(
        task in TASKS and isinstance(source, str) and len(source) <= 256,
        "Invalid solution",
    )
    node = ast.parse(source, mode="eval")
    require(sum(1 for _ in ast.walk(node)) <= 64, "Expression too complex")
    for a in DOMAIN:
        for b in DOMAIN:
            value = expression_value(node.body, a, b)
            expected = abs(a) if task == "absolute" else max(a, b)
            require(type(value) is int and value == expected, "Independent test failed")
    return hashlib.sha256(source.encode()).hexdigest()


def http_json(
    method: str, path: str, payload: dict[str, Any] | None = None
) -> dict[str, Any]:
    require(
        (method, path) in {("GET", "/api/tags"), ("POST", "/api/chat")},
        "Unexpected local operation",
    )
    conn = http.client.HTTPConnection(HOST, PORT, timeout=120)
    try:
        conn.request(
            method,
            path,
            None if payload is None else json.dumps(payload),
            {"Content-Type": "application/json", "Accept": "application/json"},
        )
        response = conn.getresponse()
        require(response.status == 200, "Local service returned an error")
        limit = MAX_INVENTORY if method == "GET" else MAX_RESPONSE
        return decode(response.read(limit + 1), limit)
    finally:
        conn.close()


def installed_models() -> dict[str, str]:
    rows = http_json("GET", "/api/tags").get("models")
    if not isinstance(rows, list) or len(rows) > 256:
        raise ValueError("Invalid installed models")
    models: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid model row")
        name, digest = row.get("name"), row.get("digest")
        if not isinstance(name, str) or not MODEL_PATTERN.fullmatch(name):
            continue
        if not isinstance(digest, str) or not DIGEST_PATTERN.fullmatch(digest):
            continue
        details = row.get("details")
        if "cloud" in name.lower() or row.get("remote_model") or row.get("remote_host"):
            continue
        if not isinstance(details, dict) or details.get("format") != "gguf":
            continue
        require(name not in models, "Duplicate installed model")
        models[name] = digest
    return models


def inspect_backend(container: str) -> str:
    """Trusted local preflight only; never return or read arbitrary environment values."""
    require(
        CONTAINER_PATTERN.fullmatch(container) is not None, "Invalid container name"
    )
    result = subprocess.run(
        [
            "/usr/bin/docker",
            "--host",
            "unix:///var/run/docker.sock",
            "inspect",
            "--type",
            "container",
            "--format",
            INSPECT_FORMAT,
            "--",
            container,
        ],
        env=ENVIRONMENT,
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    fields = result.stdout.strip().split("|")
    require(
        len(fields) == 4 and DIGEST_PATTERN.fullmatch(fields[0]) is not None,
        "Invalid container identity",
    )
    require(fields[1:3] == ["true", "true"], "Require running cloud-disabled backend")
    ports = json.loads(fields[3])
    require(
        isinstance(ports, list)
        and any(
            isinstance(p, dict)
            and p.get("HostIp") in {"127.0.0.1", "0.0.0.0"}
            and p.get("HostPort") == str(PORT)
            for p in ports
        ),
        "Backend is not published on the reviewed local endpoint",
    )
    return fields[0]


def run_task(model: str, digest: str, task: str) -> dict[str, Any]:
    require(
        MODEL_PATTERN.fullmatch(model) is not None
        and DIGEST_PATTERN.fullmatch(digest) is not None,
        "Explicit model and digest required",
    )
    require(task in TASKS, "Unapproved task")
    require(installed_models().get(model) == digest, "Reviewed local model unavailable")
    data = http_json(
        "POST",
        "/api/chat",
        {
            "model": model,
            "messages": [
                {
                    "role": "user",
                    "content": TASKS[task]
                    + " Return JSON with only expression, a Python conditional expression using a, b, integers and comparisons; no function calls.",
                }
            ],
            "stream": False,
            "format": "json",
            "options": {"num_predict": MAX_TOKENS, "num_ctx": 2048, "temperature": 0},
        },
    )
    require(
        data.get("model") == model
        and data.get("done") is True
        and data.get("done_reason") == "stop",
        "Incomplete or unexpected model response",
    )
    tokens = data.get("eval_count")
    require(
        type(tokens) is int and 0 < tokens <= MAX_TOKENS,
        "Unexpected output token count",
    )
    msg = data.get("message")
    if (
        not isinstance(msg, dict)
        or msg.get("role") != "assistant"
        or msg.get("tool_calls")
    ):
        raise ValueError("Unexpected assistant message")
    result = decode(msg.get("content", ""))
    require(set(result) == {"expression"}, "Unexpected solution fields")
    solution = validate_solution(task, result["expression"])
    require(
        installed_models().get(model) == digest, "Model digest changed during request"
    )
    return {
        "task": task,
        "model": model,
        "model_digest": digest,
        "status": "verified",
        "expression_sha256": solution,
        "test_cases": len(DOMAIN) ** 2,
        "output_tokens": tokens,
    }


def invoke_child(container: str, model: str, digest: str, task: str) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="ollama-acceptance-") as directory:
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                str(Path(__file__).resolve()),
                "--child",
                "--approve-local-inference",
                "--container",
                container,
                "--model",
                model,
                "--digest",
                digest,
                "--task",
                task,
            ],
            env={**ENVIRONMENT, "HOME": directory},
            cwd=directory,
            capture_output=True,
            timeout=150,
            check=True,
        )
    evidence = decode(result.stdout)
    require(
        set(evidence)
        == {
            "task",
            "model",
            "model_digest",
            "status",
            "expression_sha256",
            "test_cases",
            "output_tokens",
        }
        and evidence.get("task") == task
        and evidence.get("model") == model
        and evidence.get("model_digest") == digest
        and evidence.get("status") == "verified"
        and isinstance(evidence.get("expression_sha256"), str)
        and DIGEST_PATTERN.fullmatch(evidence["expression_sha256"]) is not None
        and evidence.get("test_cases") == len(DOMAIN) ** 2
        and type(evidence.get("output_tokens")) is int
        and 0 < evidence["output_tokens"] <= MAX_TOKENS,
        "Invalid child evidence",
    )
    return evidence


def acceptance(container: str, model: str, digest: str, count: int) -> dict[str, Any]:
    require(type(count) is int and count in (1, 2), "Require one or two tasks")
    require(
        MODEL_PATTERN.fullmatch(model) is not None
        and DIGEST_PATTERN.fullmatch(digest) is not None,
        "Explicit model and digest required",
    )
    backend = inspect_backend(container)
    require(installed_models().get(model) == digest, "Reviewed local model unavailable")
    tasks = list(TASKS)[:count]
    with ThreadPoolExecutor(max_workers=count) as pool:
        jobs = [
            pool.submit(invoke_child, container, model, digest, task) for task in tasks
        ]
        results = [job.result() for job in jobs]
    require(inspect_backend(container) == backend, "Backend changed during acceptance")
    return {
        "local_model_acceptance": True,
        "worker_authorized": False,
        "task_count": count,
        "results": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--container", default="ollama")
    parser.add_argument("--model", required=True)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--approve-local-inference", action="store_true")
    parser.add_argument("--child", action="store_true")
    parser.add_argument("--task", choices=list(TASKS), default="absolute")
    args = parser.parse_args()
    try:
        require(
            args.approve_local_inference, "Explicit local inference approval required"
        )
        if args.child:
            backend = inspect_backend(args.container)
            result = run_task(args.model, args.digest, args.task)
            require(
                inspect_backend(args.container) == backend,
                "Backend changed during acceptance",
            )
        else:
            result = acceptance(args.container, args.model, args.digest, args.count)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (
        ValueError,
        TypeError,
        SyntaxError,
        OSError,
        subprocess.SubprocessError,
        http.client.HTTPException,
    ):
        print(
            "Local model acceptance failed; no retry or fallback performed.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
