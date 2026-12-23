# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bounded synthetic gateway acceptance on a trusted controller only.

The operator must independently review provider-side free-tier policy and the
current gateway configuration. No arbitrary prompt, tools, model output
execution, worker authorization or automatic retry is supported.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import pwd
import re
import signal
import sqlite3
import stat
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

ID = re.compile(r"[A-Za-z0-9_-]+:[A-Za-z0-9_.:/@+-]{1,200}\Z")
ROUTE = re.compile(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.:/@+-]{1,200}\Z")
MAX_BYTES = 16384
MAX_TOKENS = 128
TASK = "Return only a JSON object with integer field answer equal to 37 * 19 + 11."
EXPECTED = 714


@dataclass(frozen=True)
class Review:
    model: str
    route: str
    # These are operator-reviewed prerequisites, not conclusions from gateway headers.
    all_reachable_routes_free_only: bool
    provider_data_use_approved: bool
    synthetic_request_approved: bool


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


class ResponseRejectedError(ValueError):
    """Fixed, non-sensitive failure category for a rejected gateway response."""

    def __init__(self, category: str) -> None:
        if category not in {
            "rate_limit",
            "authentication",
            "upstream_unavailable",
            "http_rejected",
            "response_size",
            "header_duplicate",
            "route_mismatch",
            "fallback",
            "cache",
            "media_type",
            "encoding",
            "malformed_response",
            "incomplete_completion",
            "unexpected_tools",
            "invalid_evidence",
            "usage",
        }:
            raise ValueError("Unknown response category")
        self.category = category
        super().__init__(category)


def response_require(condition: bool, category: str) -> None:
    if not condition:
        raise ResponseRejectedError(category)


def require_http_success(status: int) -> None:
    if status == 200:
        return
    if status == 429:
        category = "rate_limit"
    elif status in {401, 403}:
        category = "authentication"
    elif 500 <= status <= 599:
        category = "upstream_unavailable"
    else:
        category = "http_rejected"
    raise ResponseRejectedError(category)


def decode_response(raw: bytes | str, category: str) -> Any:
    try:
        return json.loads(raw, object_pairs_hook=unique_object)
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise ResponseRejectedError(category) from None


def request_body(review: Review) -> dict[str, Any]:
    require(review.all_reachable_routes_free_only is True, "Route review required")
    require(review.provider_data_use_approved is True, "Provider approval required")
    require(review.synthetic_request_approved is True, "Inference approval required")
    require(ID.fullmatch(review.model) is not None, "Explicit model required")
    require(
        review.model.lower().split(":", 1)[0] not in {"auto", "fusion"},
        "No router alias",
    )
    require(
        ROUTE.fullmatch(review.route) is not None, "Exact provider/model route required"
    )
    provider, model = review.model.split(":", 1)
    require(
        provider.lower() not in {"custom", "ollama"}, "Unreviewed relay or local route"
    )
    require(
        review.route == provider + "/" + model, "Requested and expected route differ"
    )
    return {
        "model": review.model,
        "messages": [{"role": "user", "content": TASK}],
        "max_tokens": MAX_TOKENS,
        "stream": False,
    }


def unique_object(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for k, v in items:
        require(k not in result, "Duplicate JSON field")
        result[k] = v
    return result


def verify(
    review: Review, status: int, headers: Mapping[str, str], raw: bytes
) -> dict[str, Any]:
    require_http_success(status)
    response_require(0 < len(raw) <= MAX_BYTES, "response_size")
    h = {k.lower(): v for k, v in headers.items()}
    response_require(len(h) == len(headers), "header_duplicate")
    response_require(h.get("x-routed-via") == review.route, "route_mismatch")
    response_require(
        h.get("x-fallback-attempts", "0") == "0"
        and not h.get("x-fallback-trail")
        and not h.get("x-fallback-detail"),
        "fallback",
    )
    response_require(h.get("x-freellm-cache") == "OFF", "cache")
    data = decode_response(raw, "malformed_response")
    if not isinstance(data, dict):
        raise ResponseRejectedError("malformed_response")
    if "usage" in data:
        usage = data["usage"]
        if not isinstance(usage, dict):
            raise ResponseRejectedError("usage")
        tokens = usage.get("completion_tokens")
        response_require(type(tokens) is int and 0 <= tokens <= MAX_TOKENS, "usage")
    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:
        raise ResponseRejectedError("malformed_response")
    row = choices[0]
    if not isinstance(row, dict):
        raise ResponseRejectedError("malformed_response")
    response_require(row.get("finish_reason") == "stop", "incomplete_completion")
    message = row.get("message")
    if not isinstance(message, dict):
        raise ResponseRejectedError("malformed_response")
    response_require(message.get("role") == "assistant", "incomplete_completion")
    response_require(
        not message.get("tool_calls") and not message.get("function_call"),
        "unexpected_tools",
    )
    content = message.get("content")
    if not isinstance(content, str) or not 0 < len(content) <= 256:
        raise ResponseRejectedError("invalid_evidence")
    answer = decode_response(content, "invalid_evidence")
    if not isinstance(answer, dict) or set(answer) != {"answer"}:
        raise ResponseRejectedError("invalid_evidence")
    response_require(
        type(answer["answer"]) is int and answer["answer"] == EXPECTED,
        "invalid_evidence",
    )
    return {
        "verified": True,
        "requested_model": review.model,
        "observed_route": review.route,
        "worker_authorized": False,
        "billing_guarantee": False,
        "client_retries": 0,
    }


Transport = Callable[
    [dict[str, Any], dict[str, str]], tuple[int, Mapping[str, str], bytes]
]


def acceptance(review: Review, transport: Transport) -> dict[str, Any]:
    body = request_body(review)
    status, headers, raw = transport(
        body, {"X-FreeLLM-Cache": "off", "X-FreeLLM-Compress": "off"}
    )
    return verify(review, status, headers, raw)


MAX_REVIEW_BYTES = 4096
MAX_AGE = 3600
DIGEST = re.compile(r"[a-f0-9]{64}\Z")
FIELDS = {
    "schema",
    "model",
    "route",
    "reviewed_at",
    "expires_at",
    "provider_policy_sha256",
    "gateway_configuration_sha256",
    "all_reachable_routes_free_only",
    "provider_data_use_approved",
    "synthetic_request_approved",
}


@dataclass(frozen=True)
class Manifest:
    review: Review
    digest: str
    expires_at: int
    policy_digest: str
    configuration_digest: str


def read_private(path: Path) -> bytes:
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError("Require canonical private manifest path")
    private_directory(path.parent)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
        ):
            raise ValueError("Require private regular manifest")
        raw = stream.read(MAX_REVIEW_BYTES + 1)
    if len(raw) > MAX_REVIEW_BYTES:
        raise ValueError("Manifest too large")
    return raw


def parse_manifest(raw: bytes, now: int, configuration_digest: str) -> Manifest:
    if len(raw) > MAX_REVIEW_BYTES or type(now) is not int:
        raise ValueError("Invalid manifest input")
    data = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(data, dict) or set(data) != FIELDS:
        raise ValueError("Unexpected manifest fields")
    if type(data["schema"]) is not int or data["schema"] != 1:
        raise ValueError("Unsupported manifest schema")
    reviewed, expires = data["reviewed_at"], data["expires_at"]
    if not (
        type(reviewed) is int
        and type(expires) is int
        and 0 <= reviewed <= now < expires <= reviewed + MAX_AGE
    ):
        raise ValueError("Missing or expired review")
    for key in ("provider_policy_sha256", "gateway_configuration_sha256"):
        if not isinstance(data[key], str) or not DIGEST.fullmatch(data[key]):
            raise ValueError("Missing reviewed evidence identity")
    if data["gateway_configuration_sha256"] != configuration_digest:
        raise ValueError("Gateway configuration changed; require new review")
    if not isinstance(data["model"], str) or not isinstance(data["route"], str):
        raise ValueError("Invalid model identity")
    review = Review(
        data["model"],
        data["route"],
        data["all_reachable_routes_free_only"],
        data["provider_data_use_approved"],
        data["synthetic_request_approved"],
    )
    request_body(review)
    return Manifest(
        review,
        hashlib.sha256(raw).hexdigest(),
        expires,
        data["provider_policy_sha256"],
        configuration_digest,
    )


RUN_ID = re.compile(r"[a-zA-Z0-9_-]{1,64}\Z")
MAX_REQUESTS = 2


class PilotLedger:
    def __init__(self, path: Path) -> None:
        self.path = path
        private_directory(path.parent)
        fd = os.open(
            path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600
        )
        try:
            info = os.fstat(fd)
            require(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o600
                and info.st_nlink == 1,
                "Require private regular budget ledger",
            )
        finally:
            os.close(fd)
        with sqlite3.connect(path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS runs ("
                "run_id TEXT PRIMARY KEY, state TEXT NOT NULL "
                "CHECK(state IN ('reserved','verified','failed')))"
            )

    def reserve(self, run_id: str) -> None:
        if not RUN_ID.fullmatch(run_id):
            raise ValueError("Invalid run identity")
        with sqlite3.connect(self.path, timeout=5) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM runs WHERE run_id=?", (run_id,)).fetchone():
                raise ValueError("Run already reserved; no retry")
            if db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] >= MAX_REQUESTS:
                raise ValueError("Pilot request budget exhausted")
            db.execute("INSERT INTO runs VALUES (?, 'reserved')", (run_id,))

    def finish(self, run_id: str, state: str) -> None:
        if state not in {"verified", "failed"}:
            raise ValueError("Invalid terminal state")
        with sqlite3.connect(self.path) as db:
            changed = db.execute(
                "UPDATE runs SET state=? WHERE run_id=? AND state='reserved'",
                (state, run_id),
            ).rowcount
            if changed != 1:
                raise ValueError("Invalid transition")


def dispatch(
    ledger: PilotLedger, run_id: str, review: Review, transport: Transport
) -> dict[str, Any]:
    request_body(review)
    ledger.reserve(run_id)
    try:
        result = acceptance(review, transport)
    except Exception:
        ledger.finish(run_id, "failed")
        raise
    ledger.finish(run_id, "verified")
    return {"run_id": run_id, **result}


HOST = "freellmapi"
PORT = 3001
PATH = "/v1/chat/completions"
TIMEOUT = 20
KEY = re.compile(r"sk-cp-[A-Za-z0-9_-]{16,256}\Z")
REQUEST_HEADERS = {"X-FreeLLM-Cache": "off", "X-FreeLLM-Compress": "off"}


class Response(Protocol):
    status: int

    def getheaders(self) -> list[tuple[str, str]]: ...
    def read(self, amount: int) -> bytes: ...


class Connection(Protocol):
    def request(
        self, method: str, url: str, body: bytes, headers: dict[str, str]
    ) -> None: ...
    def getresponse(self) -> Response: ...
    def close(self) -> None: ...


Factory = Callable[[str, int, int], Connection]


def build_transport(review: Review, token: str, connect: Factory) -> Transport:
    """Return a one-shot transport for exactly one independently approved fixture."""
    expected = request_body(review)
    require(KEY.fullmatch(token) is not None, "Dedicated client key required")
    used = False
    lock = threading.Lock()

    def send(
        body: dict[str, Any], headers: dict[str, str]
    ) -> tuple[int, dict[str, str], bytes]:
        nonlocal used
        with lock:
            require(not used, "One-shot transport exhausted")
            require(
                body == expected and headers == REQUEST_HEADERS, "Unexpected request"
            )
            used = True
        conn = connect(HOST, PORT, TIMEOUT)
        try:
            conn.request(
                "POST",
                PATH,
                json.dumps(expected, separators=(",", ":")).encode(),
                {
                    "Authorization": "Bearer " + token,
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "Accept-Encoding": "identity",
                    **REQUEST_HEADERS,
                },
            )
            response = conn.getresponse()
            require_http_success(response.status)
            observed: dict[str, str] = {}
            for header, value in response.getheaders():
                name = header.lower()
                if name in {
                    "x-routed-via",
                    "x-fallback-attempts",
                    "x-fallback-trail",
                    "x-fallback-detail",
                    "x-freellm-cache",
                    "content-type",
                    "content-encoding",
                    "content-length",
                }:
                    response_require(name not in observed, "header_duplicate")
                    observed[name] = value
            response_require(
                observed.get("content-type", "").split(";", 1)[0].strip().lower()
                == "application/json",
                "media_type",
            )
            response_require(
                observed.get("content-encoding", "identity").lower() == "identity",
                "encoding",
            )
            if "content-length" in observed:
                length = observed["content-length"]
                response_require(
                    length.isascii()
                    and length.isdecimal()
                    and len(length) <= 8
                    and int(length) <= MAX_BYTES,
                    "response_size",
                )
            raw = response.read(MAX_BYTES + 1)
            response_require(0 < len(raw) <= MAX_BYTES, "response_size")
            if "content-length" in observed:
                response_require(
                    int(observed["content-length"]) == len(raw), "response_size"
                )
            return response.status, observed, raw
        finally:
            conn.close()

    return send


def read_token(path: Path) -> str:
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError("Noncanonical client key path")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
        ):
            raise ValueError("Require owner-only regular client key")
        raw = stream.read(513)
    if len(raw) > 512:
        raise ValueError("Client key too large")
    token = raw.decode("ascii").removesuffix("\n")
    if not KEY.fullmatch(token):
        raise ValueError("Dedicated client-profile key required")
    return token


def private_directory(path: Path) -> None:
    require(
        path.is_absolute() and path.resolve() == path,
        "Require canonical state directory",
    )
    info = path.stat()
    require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.getuid()
        and stat.S_IMODE(info.st_mode) == 0o700,
        "Require private controller state directory",
    )


def controller_directory(controller_account: str) -> Path:
    require(
        os.getuid() != 0 and os.getuid() == os.geteuid(),
        "Require unprivileged controller",
    )
    account = pwd.getpwuid(os.getuid())
    require(
        account.pw_name == controller_account, "Require reviewed controller account"
    )
    directory = Path(account.pw_dir) / ".config/cookscodeinc/agent-worker"
    private_directory(directory)
    return directory


def install_review(
    directory: Path, raw: bytes, now: int, fingerprint: str
) -> dict[str, Any]:
    """Install only a valid reviewed attestation; leave credentials and ledger untouched."""
    private_directory(directory)
    manifest = parse_manifest(raw, now, fingerprint)
    destination = directory / "freellmapi-pilot-review.json"
    try:
        old = read_private(destination)
    except FileNotFoundError:
        old = None
    if old == raw:
        return {
            "changed": False,
            "review_sha256": manifest.digest,
            "inference_performed": False,
        }
    fd, name = tempfile.mkstemp(prefix=".review-", dir=directory)
    pending = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(pending, destination)
    finally:
        pending.unlink(missing_ok=True)
    return {
        "changed": True,
        "review_sha256": manifest.digest,
        "inference_performed": False,
    }


def deadline_expired(signum: int, frame: Any) -> None:
    raise TimeoutError("Synthetic pilot deadline expired")


def live_connection(host: str, port: int, timeout: int) -> Connection:
    return http.client.HTTPConnection(host, port, timeout=timeout)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Explicitly approved synthetic gateway acceptance"
    )
    parser.add_argument("--run-id")
    parser.add_argument("--configuration-sha256", required=True)
    parser.add_argument(
        "--controller-account",
        required=True,
        help="the reviewed account this must run as (freellmapi_controller_account)",
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--approve-synthetic-inference", action="store_true")
    action.add_argument("--install-reviewed-manifest", action="store_true")
    args = parser.parse_args()
    if not args.approve_synthetic_inference and not args.install_reviewed_manifest:
        print("Explicit approval required.", file=sys.stderr)
        return 1
    try:
        directory = controller_directory(args.controller_account)
        require(
            DIGEST.fullmatch(args.configuration_sha256) is not None,
            "Require reviewed configuration fingerprint",
        )
        if args.install_reviewed_manifest:
            require(args.run_id is None, "Review installation is not a run")
            result = install_review(
                directory,
                sys.stdin.buffer.read(MAX_REVIEW_BYTES + 1),
                int(time.time()),
                args.configuration_sha256,
            )
            print(json.dumps(result, sort_keys=True))
            return 0
        require(
            isinstance(args.run_id, str) and RUN_ID.fullmatch(args.run_id) is not None,
            "Require a valid run identity",
        )
        manifest = parse_manifest(
            read_private(directory / "freellmapi-pilot-review.json"),
            int(time.time()),
            args.configuration_sha256,
        )
        token = read_token(directory / "freellmapi.key")
        ledger = PilotLedger(directory / "freellmapi-pilot.sqlite3")
        transport = build_transport(manifest.review, token, live_connection)
        # Process-wide timer bounds the trusted controller's single request.
        # A killed or timed-out request keeps its durable reservation.
        previous_handler = signal.signal(signal.SIGALRM, deadline_expired)
        signal.setitimer(signal.ITIMER_REAL, 30)
        try:
            require(int(time.time()) < manifest.expires_at, "Review expired")
            result = dispatch(ledger, args.run_id, manifest.review, transport)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous_handler)
        result["review_sha256"] = manifest.digest
        print(json.dumps(result, sort_keys=True))
        return 0
    except ResponseRejectedError as exc:
        print(
            f"Gateway pilot rejected: {exc.category}; do not retry automatically.",
            file=sys.stderr,
        )
        return 1
    except TimeoutError:
        print("Gateway pilot timed out; do not retry automatically.", file=sys.stderr)
        return 1
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        sqlite3.Error,
        http.client.HTTPException,
    ):
        # Do not expose credentials, provider error payloads or generated text.
        print(
            "Gateway pilot operation failed; do not retry automatically.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
