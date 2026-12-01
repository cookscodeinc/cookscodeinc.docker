#!/usr/bin/env bash
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
set -euo pipefail
# Run only during a reviewed image build, never as an unattended host installer.
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
umask 022
chmod 0755 .
chmod 0644 package.json package-lock.json agent_connect.py agent_social.py agent_mcp.mjs
npm ci --ignore-scripts --no-audit --no-fund
chmod -R a+rX node_modules
ln -sfn "$PWD/node_modules/.bin/cf" /usr/local/bin/cf
ln -sfn "$PWD/node_modules/.bin/wrangler" /usr/local/bin/wrangler
case "$(uname -m)" in
    x86_64)
        arch=linux
        digest=443a4905c521df18484805fe6e789c02abf79435b4ac8fea3219eb3a3115b1d5
        ;;
    aarch64)
        arch=linux_arm64
        digest=bcd704210130a2696549a66c8df8799b37ce2ea8b968d5d639ce81339c542985
        ;;
    *)
        echo "Unsupported Google Workspace CLI architecture" >&2
        exit 1
        ;;
esac
tmp="$(mktemp)"
trap 'rm -f -- "$tmp"' EXIT
curl --fail --silent --show-error --location --proto '=https' \
    --max-time 120 "https://dl.google.com/workspace-cli/$arch/gwscli" -o "$tmp"
printf '%s  %s\n' "$digest" "$tmp" | sha256sum --check --status
install -m 0755 "$tmp" /usr/local/bin/gwscli
install -m 0755 agent_connect.py /usr/local/bin/agent-connect
install -m 0755 agent_social.py /usr/local/bin/agent-social
chmod 0755 agent_mcp.mjs google_workspace_mcp.mjs
chmod 0644 google_workspace_broker.py
ln -sfn "$PWD/google_workspace_mcp.mjs" /usr/local/bin/google-workspace-mcp
ln -sfn "$PWD/agent_mcp.mjs" /usr/local/bin/agent-mcp
cf --version
wrangler --version
gwscli version
