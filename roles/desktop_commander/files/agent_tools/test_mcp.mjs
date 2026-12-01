// SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
// SPDX-License-Identifier: AGPL-3.0-or-later
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";

test("stdio integration exposes only read-only and draft operations", async () => {
  const home = await mkdtemp(join(tmpdir(), "agent-mcp-test-"));
  const transport = new StdioClientTransport({
    command: process.execPath,
    args: [fileURLToPath(new URL("./agent_mcp.mjs", import.meta.url))],
    env: { HOME: home, PATH: "/usr/bin:/bin" },
  });
  const client = new Client({ name: "synthetic-client", version: "1.0.0" });
  try {
    await client.connect(transport);
    const { tools } = await client.listTools();
    assert.deepEqual(tools.map((tool) => tool.name).sort(),
      ["cloudflare_verify", "social_draft", "spaceship_availability"]);
    assert.ok(tools.every((tool) => tool.annotations.readOnlyHint));
    const args = { platform: "facebook", text: "Synthetic release announcement" };
    const first = await client.callTool({ name: "social_draft", arguments: args });
    assert.equal(first.isError, undefined);
    const draft = JSON.parse(first.content[0].text);
    assert.equal(draft.status, "draft");
    assert.equal(draft.publication, "operator_review_required");
    const second = await client.callTool({ name: "social_draft", arguments: args });
    assert.equal(JSON.parse(second.content[0].text).sha256, draft.sha256);
    const missing = await client.callTool({ name: "cloudflare_verify", arguments: {} });
    assert.equal(missing.isError, true);
    assert.equal(missing.content[0].text, "Integration unavailable or input rejected.");
    const registrar = await client.callTool({
      name: "spaceship_availability", arguments: { domain: "example.com" },
    });
    assert.equal(registrar.isError, true);
  } finally {
    await client.close();
    await rm(home, { recursive: true, force: true });
  }
});
