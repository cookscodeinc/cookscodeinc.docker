// SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
// SPDX-License-Identifier: AGPL-3.0-or-later
import assert from "node:assert/strict";
import net from "node:net";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";

test("Workspace MCP exposes read-only tools and fails closed without broker approval", async () => {
  const dir = await mkdtemp(join(tmpdir(), "google-mcp-test-"));
  const path = join(dir, "review.sock");
  const requests = [];
  const broker = net.createServer(socket => {
    let input = "";
    socket.on("data", chunk => {
      input += chunk;
      if (!input.endsWith("\n")) return;
      const request = JSON.parse(input);
      requests.push(request);
      socket.end(JSON.stringify(request.operation === "gmail_search"
        ? { result: { synthetic: true }, trust: "untrusted_google_content_reviewed_by_operator" }
        : { error: "Denied" }) + "\n");
    });
  });
  await new Promise(resolve => broker.listen(path, resolve));
  const client = new Client({ name: "synthetic", version: "1.0.0" });
  const transport = new StdioClientTransport({
    command: process.execPath,
    args: [fileURLToPath(new URL("./google_workspace_mcp.mjs", import.meta.url))],
    env: { COOKSCODEINC_GOOGLE_SOCKET: path },
  });
  try {
    await client.connect(transport);
    const { tools } = await client.listTools();
    assert.equal(tools.length, 13);
    assert.ok(tools.every(t => t.annotations.readOnlyHint));
    const good = await client.callTool({ name: "gmail_search", arguments: { query: "subject:synthetic" } });
    assert.equal(good.isError, undefined);
    assert.equal(JSON.parse(good.content[0].text).result.synthetic, true);
    const bad = await client.callTool({ name: "gmail_read", arguments: { messageId: "synthetic" } });
    assert.equal(bad.isError, true);
    assert.deepEqual(requests[0], { operation: "gmail_search", arguments: { query: "subject:synthetic" } });
    await new Promise(resolve => broker.close(resolve));
    const missing = await client.callTool({ name: "calendar_list", arguments: {} });
    assert.equal(missing.isError, true);
  } finally {
    await client.close();
    if (broker.listening) await new Promise(resolve => broker.close(resolve));
    await rm(dir, { recursive: true, force: true });
  }
});
