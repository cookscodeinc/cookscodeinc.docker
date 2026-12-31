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

## Deploy through Ansible

Use Docker Engine 28 or newer, Compose v2, and reviewed compatible
collection artifacts. The role does not install Docker. Its minimum engine
version is required because of the older localhost publication issue
described in the [Docker networking documentation](https://docs.docker.com/engine/network/port-publishing/).

Create an inventory group named `paperclip_hosts` containing the intended
management host. Save this playbook as `paperclip.yml`:

```yaml
---
- name: Deploy private Paperclip management
  hosts: "paperclip_hosts"
  become: true
  roles:
    - role: "cookscodeinc.docker.paperclip"
      vars:
        paperclip_state: "present"
        paperclip_bind_ip: "127.0.0.1"
        paperclip_external_port: 3100
        paperclip_public_url: "http://localhost:3100"
        paperclip_shared_network: ""
```

Run `ansible-playbook -i inventory.yml paperclip.yml -K`. Review the
inventory and confirm the collection actually contains the reviewed role;
an older published archive with the same version may not contain it.

See the [role README]({{ site.repo_blob }}/roles/paperclip/README.md) for
all variables, requirements and lifecycle options.

## Claim the administrator account

1. Open `http://localhost:3100` on the management host.
2. Sign in or create your account.
3. Select **Claim this instance**.
4. Verify that the administrator can access protected information and a
   signed-out browser cannot.

Keep the instance private until this is complete. The pinned upstream
[Docker guide](https://github.com/paperclipai/paperclip/blob/v2026.1117.0/doc/DOCKER.md#authenticated-compose-single-public-url)
also documents a command-line invitation flow. It does not eliminate
the need for an authorized identity to accept the invitation. No automatic
account creation, invitation redemption or application API reconciliation
is implemented by this collection role. Never put credentials into the
inventory in plaintext, logs, or published guides.

Infrastructure deployment can be completed before the account is claimed.
Keep agent execution and external connections disabled in the meantime.

## Check and troubleshoot the deployment

From the management host, inspect the dedicated project without dumping
its environment or authentication secrets:

```shell
sudo docker compose -f /opt/paperclip/compose.yml ps
curl --noproxy '*' --fail --silent --show-error \
  --max-time 5 -o /dev/null http://localhost:3100/api/health
```

A healthy application container does not by itself prove that the ingress
port works or that protected endpoints enforce authentication. Check the
ingress service and expected loopback mapping separately. Inspect logs
locally and redact credentials and invitation URLs before sharing them.
Do not attach the application to an unrestricted network to repair an
internal network publication failure.

## Update, stop and recover

Normal removal and teardown retain data and authentication secrets. The
legacy data removal flag is rejected before any lifecycle action. Use a
separately reviewed retirement procedure with a tested backup.
Recover failed startup from logs and the matching backup, not by regenerating
authentication keys or deleting state.

The default ingress has passed live startup and state-preserving migration
tests on a supported Docker host. Verify your own deployment, including
protected access, restart, backup restoration and optional proxy access.
This management interface is not a worker security boundary. Do not configure
local execution or import agent definitions until the external controller
and worker isolation are accepted. Virtual offices and agent
registration are separate integrations.
