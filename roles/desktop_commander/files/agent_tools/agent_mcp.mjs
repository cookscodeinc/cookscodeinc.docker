#!/usr/bin/env node
// SPDX-FileCopyrightText: Copyright (c) 2026, Jared W. Cook
// SPDX-License-Identifier: AGPL-3.0-or-later
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { z } from "zod";

const server = new McpServer({ name: "cookscodeinc-agent-tools", version: "1.0.0" });
const connect = fileURLToPath(new URL("./agent_connect.py", import.meta.url));
const social = fileURLToPath(new URL("./agent_social.py", import.meta.url));

// These are fixed entry points, not an arbitrary shell or provider API proxy.
function invoke(script, args, input = "") {
  const result = spawnSync("/usr/bin/python3", ["-I", script, ...args], {
    input,
    encoding: "utf8",
    timeout: 25000,
    maxBuffer: 65536,
    shell: false,
  });
  if (result.error || result.status !== 0) {
    // Do not return raw upstream errors, credentials or subprocess stderr.
    return {
      isError: true,
      content: [{ type: "text", text: "Integration unavailable or input rejected." }],
    };
  }
  return { content: [{ type: "text", text: result.stdout.trim() }] };
}

server.registerTool("cloudflare_verify", {
  description: "Check the assigned Cloudflare account token without displaying it.",
  inputSchema: {},
  annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: true },
}, () => invoke(connect, ["cloudflare", "verify"]));

server.registerTool("spaceship_availability", {
  description: "Check a domain's availability using the assigned registrar credentials. Never purchase.",
  inputSchema: { domain: z.string().min(1).max(253) },
  annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: true },
}, ({ domain }) => invoke(connect, ["spaceship", "availability", domain]));

server.registerTool("social_draft", {
  description: "Prepare a content-hashed social media draft for manual review. Never publish or fetch media.",
  inputSchema: {
    platform: z.enum(["facebook", "instagram", "linkedin", "x"]),
    text: z.string().min(1).max(5000),
    link: z.string().max(2048).optional(),
    image_url: z.string().max(2048).optional(),
  },
  annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
}, (draft) => invoke(social, ["draft"], JSON.stringify(draft)));

await server.connect(new StdioServerTransport());
