#!/usr/bin/env bash
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
# Run in disposable CI only. No live container or account configuration.
set -euo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
context=$(mktemp -d)
tag="cookscodeinc-agent-smoke:$(basename "$context" | tr '[:upper:]' '[:lower:]')"
cleanup() {
    rm -rf -- "$context"
    docker image rm "$tag" >/dev/null 2>&1 || true
}
if docker image inspect "$tag" >/dev/null 2>&1; then
    echo "Unexpected existing test image" >&2
    exit 1
fi
trap cleanup EXIT
git archive HEAD roles/desktop_commander/files/agent_tools roles/desktop_commander/files/codex_cli | tar -x --strip-components=3 -C "$context"
.venv/bin/python - "$context" <<'PY'
import sys
from pathlib import Path
from jinja2 import Environment, StrictUndefined
template = Path("roles/desktop_commander/templates/Dockerfile.j2")
env = Environment(undefined=StrictUndefined, trim_blocks=True)
env.filters["bool"] = bool
result = env.from_string(template.read_text()).render(
    desktop_commander_install_agent_tools=True,
    desktop_commander_install_codex=True,
    desktop_commander_install_web_test_tools=True,
)
(Path(sys.argv[1]) / "Dockerfile").write_text(result)
PY
# Match the actual Ansible staging modes rather than relying on Git modes.
find "$context/agent_tools" "$context/codex_cli" -type d -exec chmod 0750 {} +
find "$context/agent_tools" "$context/codex_cli" -type f -exec chmod 0640 {} +
docker build --build-arg DEVELOPMENT_UID=20001 --build-arg DEVELOPMENT_GID=20001 --tag "$tag" "$context"
test "$(docker image inspect --format '{{.Config.User}}' "$tag")" = chat-gpt
docker run --rm --interactive --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges --pids-limit 128 --memory 1g \
    --tmpfs /tmp:rw,noexec,nosuid,nodev,size=128m \
    --tmpfs /home/chat-gpt:rw,noexec,nosuid,nodev,uid=20001,gid=20001,mode=0700,size=128m \
    --entrypoint /bin/bash "$tag" -eu <<'CONTAINER'
test "$(id -u)" = 20001
test "$(id -g)" = 20001
test "$(stat -c %a "$HOME")" = 700
test ! -S /var/run/docker.sock
test ! -e "$HOME/.desktop-commander-device"
test ! -e "$HOME/.config/gwscli"
cf --version
wrangler --version
gwscli version
gh --version
test "$(codex --version)" = "codex-cli 0.169.1"
test "$(ruby -e 'print RUBY_VERSION')" = "3.3.14"
test "$(bundle _2.5.23_ --version)" = "Bundler version 2.5.23"
ruby -e 'require "openssl"; require "psych"; require "zlib"; require "fiddle"'
chromium --version
printf '%s\n' '{"platform":"facebook","text":"Synthetic offline smoke test"}' | agent-social draft | python3 -c 'import json,sys; r=json.load(sys.stdin); assert r["publication"]=="operator_review_required"'
if agent-connect cloudflare verify; then
    echo "Unexpected authorization" >&2
    exit 1
fi
python3 /opt/cookscodeinc/agent-tools/google_workspace_broker.py --help >/dev/null
cd /opt/cookscodeinc/agent-tools
node --input-type=module <<'JS'
import assert from "node:assert/strict";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
const client = new Client({ name: "offline-smoke", version: "1.0.0" });
const transport = new StdioClientTransport({
  command: "/usr/local/bin/google-workspace-mcp",
  env: { HOME: "/home/chat-gpt", PATH: "/usr/local/bin:/usr/bin:/bin" },
});
try {
  await client.connect(transport);
  const { tools } = await client.listTools();
  assert.equal(tools.length, 13);
  assert.ok(tools.every(t => t.annotations.readOnlyHint));
  const denied = await client.callTool({ name: "calendar_list", arguments: {} });
  assert.equal(denied.isError, true);
} finally {
  await client.close();
}
JS
echo "PASS: isolated non-root image, offline MCP and no credentials"
CONTAINER
