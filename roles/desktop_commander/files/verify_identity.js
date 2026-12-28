// SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Runs inside the container, as its account: node -e PROGRAM UID:GID. What the kernel says of this process and of the
// container's first one has to be the dedicated account, without capabilities and with seccomp.
const fs = require("node:fs");
const expected = process.argv[1].split(":").map(Number);
function verify(path) {
  const status = fs.readFileSync(path, "utf8");
  const fields = Object.fromEntries(status.split("\n")
    .filter(line => line.includes(":"))
    .map(line => {
      const i = line.indexOf(":");
      return [line.slice(0, i), line.slice(i + 1).trim()];
    }));
  const ids = key => fields[key].split(/\s+/).filter(Boolean).map(Number);
  if (ids("Uid").length !== 4 || !ids("Uid").every(id => id === expected[0]) ||
      ids("Gid").length !== 4 || !ids("Gid").every(id => id === expected[1]) ||
      !ids("Groups").every(id => id === expected[1]) ||
      fields.NoNewPrivs !== "1" || fields.Seccomp !== "2" ||
      !["CapEff", "CapPrm", "CapBnd", "CapAmb"].every(
        key => /^0+$/.test(fields[key] || "")
      )) {
    throw new Error("Runtime identity or kernel restriction mismatch");
  }
}
verify("/proc/self/status");
verify("/proc/1/status");
if (fs.existsSync("/var/run/docker.sock") || fs.existsSync("/run/docker.sock") ||
    fs.existsSync("/dev/kvm")) {
  throw new Error("Unexpected privileged device or socket");
}
console.log("Verified non-root identity and kernel restrictions.");
