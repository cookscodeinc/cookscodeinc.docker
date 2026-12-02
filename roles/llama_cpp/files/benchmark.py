#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Measure local inference without altering models or server configuration."""

import argparse
import hashlib
import json
import math
import re
import statistics
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keep all requests on the selected local endpoint."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def request(
    port: int, path: str, payload: dict[str, Any] | None, timeout: int
) -> dict[str, Any]:
    """Read a JSON response from loopback without using an HTTP proxy."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        headers={"Content-Type": "application/json"},
    )
    with opener.open(req, timeout=timeout) as response:
        result = json.load(response)
    if not isinstance(result, dict) or "error" in result:
        raise ValueError("Server returned an error or invalid response")
    return result


def gpu_snapshot() -> list[str]:
    """Return optional device memory snapshots, not a peak measurement."""
    try:
        result = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=index,name,memory.used,memory.total,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        return result.stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return []


def rate(count: int, duration: float, units_per_second: int) -> float:
    """Convert the server's duration units into tokens per second."""
    if (
        not isinstance(count, int)
        or count <= 0
        or not math.isfinite(duration)
        or duration <= 0
    ):
        raise ValueError("Missing or invalid timing measurements")
    return count * units_per_second / duration


def measure(args: argparse.Namespace, prompt: str) -> dict[str, Any]:
    """Run one benchmark against a previously provisioned local model."""
    if args.engine == "ollama":
        response = request(
            args.port,
            "/api/generate",
            {
                "model": args.model,
                "prompt": prompt,
                "raw": True,
                "stream": False,
                "options": {
                    "num_ctx": args.context,
                    "num_predict": args.tokens,
                    "temperature": 0,
                    "seed": 42,
                },
            },
            args.timeout,
        )
        if response.get("done") is not True:
            raise ValueError("Ollama did not finish generation")
        prompt_tokens = response["prompt_eval_count"]
        output_tokens = response["eval_count"]
        prompt_rate = rate(prompt_tokens, response["prompt_eval_duration"], 10**9)
        output_rate = rate(output_tokens, response["eval_duration"], 10**9)
        details = request(args.port, "/api/ps", None, args.timeout)
        model: dict[str, Any] = next(
            (m for m in details.get("models", []) if m.get("name") == args.model),
            {},
        )
        allocation = {
            "size_bytes": model.get("size"),
            "vram_bytes": model.get("size_vram"),
            "reported_context": model.get("context_length"),
        }
        if allocation["reported_context"] not in (None, args.context):
            raise ValueError("Ollama reported a different context allocation")
    else:
        response = request(
            args.port,
            "/completion",
            {
                "prompt": prompt,
                "n_predict": args.tokens,
                "temperature": 0,
                "seed": 42,
                "cache_prompt": False,
                "stream": False,
            },
            args.timeout,
        )
        if response.get("truncated"):
            raise ValueError("llama.cpp reported truncated context")
        timings = response["timings"]
        prompt_tokens = timings["prompt_n"]
        output_tokens = timings["predicted_n"]
        prompt_rate = rate(prompt_tokens, timings["prompt_ms"], 1000)
        output_rate = rate(output_tokens, timings["predicted_ms"], 1000)
        allocation = {}
    return {
        "prompt_tokens_processed": prompt_tokens,
        "output_tokens_generated": output_tokens,
        "prompt_tokens_per_second": prompt_rate,
        "generation_tokens_per_second": output_rate,
        "allocation": allocation,
        "gpu_after": gpu_snapshot(),
    }


def benchmark(args: argparse.Namespace) -> dict[str, Any]:
    """Check prerequisites and return a report without retaining prompt text."""
    if args.engine == "ollama":
        models = request(args.port, "/api/tags", None, args.timeout).get("models", [])
        selected = next((m for m in models if m.get("name") == args.model), None)
        if (
            not selected
            or not selected.get("size", 0)
            or selected.get("remote_host")
            or selected.get("remote_model")
            or args.model.endswith(("-cloud", ":cloud"))
        ):
            raise ValueError(
                "Select an installed local Ollama model; no pull is performed"
            )
        identity = selected.get("digest")
    else:
        props = request(args.port, "/props", None, args.timeout)
        if props.get("default_generation_settings", {}).get("n_ctx") != args.context:
            raise ValueError(
                "Configure the llama.cpp server with the requested context"
            )
        if props.get("total_slots") != 1:
            raise ValueError("Use one llama.cpp slot for this sequential benchmark")
        identity = props.get("model_path")
    source = (
        args.prompt_file.read_text(encoding="utf-8")
        if args.prompt_file
        else "Write a Python function that parses a CSV file, handles invalid rows, and includes tests."
    )
    if not source.strip():
        raise ValueError("The prompt must not be empty")
    before = gpu_snapshot()
    trials = [
        measure(args, f"Trial {index + 1:04d}\n{source}")
        for index in range(args.repeats)
    ]
    return {
        "engine": args.engine,
        "model": args.model or identity,
        "reported_model_identity": identity,
        "operator_supplied_weights_sha256": args.weights_sha256,
        "context": args.context,
        "output_limit": args.tokens,
        "prompt_sha256": hashlib.sha256(source.encode()).hexdigest(),
        "gpu_snapshot_columns": [
            "index",
            "name",
            "used_mib",
            "total_mib",
            "utilization_percent",
        ],
        "gpu_before": before,
        "trials": trials,
        "median_prompt_tokens_per_second": statistics.median(
            trial["prompt_tokens_per_second"] for trial in trials
        ),
        "median_generation_tokens_per_second": statistics.median(
            trial["generation_tokens_per_second"] for trial in trials
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=("ollama", "llama_cpp"), required=True)
    parser.add_argument("--port", type=int)
    parser.add_argument("--model", default="", help="Exact installed Ollama model tag")
    parser.add_argument(
        "--weights-sha256", required=True, help="Operator-verified GGUF checksum"
    )
    parser.add_argument("--context", type=int, default=8192)
    parser.add_argument("--tokens", type=int, default=128)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--prompt-file", type=Path)
    args = parser.parse_args()
    if args.port is None:
        args.port = 11434 if args.engine == "ollama" else 8082
    if (
        not 1 <= args.port <= 65535
        or not 512 <= args.context
        or not 1 <= args.tokens < args.context
        or not 1 <= args.repeats <= 20
        or args.timeout <= 0
        or not re.fullmatch(r"[0-9a-f]{64}", args.weights_sha256)
        or (args.engine == "ollama" and not args.model)
    ):
        parser.error("Invalid port, model, context, checksum, repeat count, or timeout")
    try:
        print(json.dumps(benchmark(args), indent=2, allow_nan=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Benchmark failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
