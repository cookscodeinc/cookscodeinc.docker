---
layout: "default"
title: "Private Paperclip Management"
description: "Configure the private management interface for a separately validated agent controller."
author: "Jared W. Cook"
parent: "Tutorials"
---

# Private Paperclip management

![Private Paperclip architecture]({{ "/assets/images/paperclip-architecture.svg" | relative_url }})

Use the `cookscodeinc.docker.paperclip` role for the management interface.
By default it uses an immutable official image, authenticated private mode,
a non-root application UID, internal Docker network, resource limits and
persistent state with independent authentication secrets. A dedicated
non-root Nginx ingress publishes the loopback port using a separate bridge;
Paperclip itself has no published ports. The role checks the actual host
HTTP endpoint after deployment. Reapply to the same base path to migrate
existing deployments without replacing their data or secrets.

The optional existing reverse proxy network is a separate trust boundary.
Use HTTPS and an explicit browser origin for proxy access. Keep the initial
admin claim private. Back up matching application state and secrets together.

Normal removal retains data. Explicit data teardown is destructive.
Recover failed startup from logs and the matching backup, not by regenerating
authentication keys or deleting state.

This is a management deployment candidate, not a worker security boundary.
Do not configure local execution or import agent definitions until the
external controller is accepted. Container startup, authentication, restart,
proxy and recovery tests remain required. Virtual offices and agent
registration are separate integrations.
