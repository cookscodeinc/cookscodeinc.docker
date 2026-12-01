---
layout: "default"
title: "Private SolidInvoice acceptance"
description: "Prepare and verify an offline self-hosted invoice deployment."
author: "Jared W. Cook"
parent: "Tutorials"
nav_order: 4
---

# Private SolidInvoice acceptance

The role provides an opt-in candidate for a private invoice application.
It does not activate Stripe, create customer records, send email or
authorize a live payment deployment.

Use Docker Engine 28 or newer and compatible verified Docker and Utils
collections. Review the
[role README]({{ site.repo_blob }}/roles/solidinvoice/README.md)
for exact defaults, the selected upstream digest and acceptance limits.

Use a dedicated disposable test host. The role's approval flag is false
by default; check mode performs read-only path validation. After review
and explicit approval, the fixture uses loopback port 8765 and an
internal application network. Verify the actual running user, isolated
network, persisted SQLite location, authentication and backup
restoration before considering any real business data.

The existing health check does not prove invoice or database readiness.
Do not enable payments, background email, external tools or public
access until separate test-mode integration and policy gates pass.
