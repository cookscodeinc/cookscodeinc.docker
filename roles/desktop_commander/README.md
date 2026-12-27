# Desktop Commander Docker role

`cookscodeinc.docker.desktop_commander` deploys the Desktop Commander remote
device agent in a restricted Docker container using the collection's shared
`cookscodeinc.utils.container_engine` lifecycle role.

The role optionally builds a dedicated development image containing Git,
GitHub CLI, Google Cloud CLI, Python, and other development utilities.
Git identity and GitHub CLI authentication can also be managed through Ansible.

This is a host filesystem isolation deployment, not a general-purpose
administrative access agent. The only host bind mount is `/home/agent`;
the container also has its own private `/tmp`.

## Critical safety requirements

- Run on a host with a dedicated agent account (`agent` by default, set by
  `desktop_commander_system_user`) whose home directory is owned by that
  account and has mode `0700`.
- Stop and disable all previous unsandboxed Remote Desktop Commander agents
  before deployment.
- Do not bind-mount `/var/run/docker.sock`, `/`, personal home directories,
  backup directories, storage directories, or privileged host devices.
- No nested mounts are allowed beneath `/home/agent`.
- Preserve host filesystem permissions as an additional security boundary.
- The default Docker network permits outbound connections, potentially
  including private LAN services.
- Attach only explicitly trusted services to the optional shared network.
- Use a dedicated GitHub account with restricted repository access.
- Store authentication tokens in Ansible Vault.
- Container isolation is not a guarantee against kernel or container runtime
  vulnerabilities.

The optional development image does not grant root access or Docker
administration privileges.

## Requirements

- Docker Engine and Docker Compose v2 on the target host.
- The `cookscodeinc.utils.container_engine` role.
- The `community.docker` collection.
- A dedicated `agent` account with `/home/agent` owned by that account
  and configured with mode `0700`.
- Network access to npm and Desktop Commander's remote services.
- Network access to Debian and Google Cloud package repositories when building
  the optional development image.
- Network access to GitHub when managing GitHub CLI authentication.

The role does not install or reconfigure Docker or create host accounts.

## Development environment

Enable the optional development image using:

```yaml
desktop_commander_build_development_image: true
desktop_commander_development_image: "desktop-commander-development:local"
```

The development image includes the following toolsets:

| Category | Tools |
| :--- | :--- |
| Runtime | Node.js, npm, npx, Bash |
| Version control | Git, GitHub CLI, OpenSSH client |
| Cloud administration | Google Cloud CLI (gcloud) |
| Python | Python 3, pip, venv, pipx |
| Compilation | GCC, Make, pkg-config, development libraries |
| Networking | curl, wget, DNS utilities, iproute2, ping, netcat |
| Security | OpenSSL, GnuPG, CA certificates |
| Diagnostics | procps, lsof, file, tree |
| Editing | nano, vim-tiny, less |
| Source processing | ripgrep, diffutils, patch, jq |
| Validation | ShellCheck, yamllint |
| Databases | SQLite CLI and development libraries |
| File management | rsync, zip, unzip, xz-utils |
| OCR | Tesseract with English and Spanish language data (`tesseract-ocr`, `-eng`, `-spa`) |

The image creates a non-root `agent` account matching the host account's
UID and GID. Conflicting account identifiers cause the build to fail.

The Desktop Commander package version remains explicitly configured through
`desktop_commander_package_version`.

The base image and Debian packages are not pinned to immutable digests or
individual package versions. Rebuilds remain operator-controlled.

Python applications, Ansible, and project-specific development dependencies
should be installed into virtual environments under `/home/agent`.

The container's root filesystem remains read-only.

The private `/tmp` mount remains non-executable. If a trusted development
operation requires executable temporary files, use a private temporary
directory beneath `/home/agent` for that operation.

Some network diagnostic commands may be restricted by the container's
capability and privilege controls.

## Google Cloud CLI

The optional development image installs the official `google-cloud-cli`
package using Google's HTTPS APT repository and a repository-specific
signing key. The minimal image is unchanged. CLI usage reporting and
component update checks are disabled; package updates require an
operator-controlled image rebuild.

Installation does not authenticate a Google account, grant IAM permissions,
create cloud resources, or enable billing. Authenticate separately using a
dedicated, least-privilege identity. Do not copy a personal administrator's
credentials or service account keys into the container. The CLI configuration
directory defaults to `/home/agent/.config/gcloud` and persists through
the existing home mount. Protect that directory as credential storage.

## Git configuration

Git configuration is optional and requires the development image.

```yaml
desktop_commander_manage_git: true
desktop_commander_git_user_name: "Development Agent"
desktop_commander_git_user_email: "development@example.com"
desktop_commander_git_default_branch: "main"
```

The role manages the following global Git configuration settings:

- `user.name`
- `user.email`
- `init.defaultBranch`

The configuration tasks execute inside the running container using the
dedicated non-root account.

Existing unrelated Git configuration is preserved.

Git configuration persists beneath `/home/agent`.

## GitHub CLI configuration

GitHub CLI configuration is optional and requires the development image.

```yaml
desktop_commander_manage_gh: true
desktop_commander_gh_username: "development-agent"
desktop_commander_gh_token: "{{ vault_desktop_commander_gh_token }}"
```

The role performs the following operations after deployment:

1. Validate the supplied token against the expected GitHub username.
2. Authenticate when the supplied token differs from the stored token.
3. Verify the authenticated GitHub account.
4. Configure HTTPS as the Git authentication protocol.
5. Configure GitHub CLI as the Git credential helper.

The token is supplied through standard input. Credential-related Ansible
tasks suppress logging.

The token is not included in the Dockerfile, image build context, generated
Compose configuration, or persistent container environment variables.

Use a token compatible with `gh auth login --with-token`, and restrict the
dedicated account to approved repositories.

When no token is supplied, existing GitHub authentication is preserved
and verified against the expected username.

```yaml
desktop_commander_manage_gh: true
desktop_commander_gh_username: "development-agent"
desktop_commander_gh_token: ""
```

An empty token requires an already authenticated GitHub CLI account.

Setting `desktop_commander_manage_gh` to `false` disables authentication
management without deleting existing credentials.

GitHub CLI may store credentials in plaintext when a system credential
store is unavailable. Protect the dedicated account home directory and
grant only the permissions required for development.

## Shared service networking

The optional shared network allows Desktop Commander to communicate with
explicitly selected Docker services.

```yaml
desktop_commander_shared_network: "desktop_commander_ai"
```

When configured, the role creates an internal Docker bridge network while
preserving its normal outbound network.

Other services must explicitly join the same external Compose network.

For FreeLLMAPI:

```yaml
freellmapi_agent_network: "desktop_commander_ai"
```

Deploy Desktop Commander first so the external network exists before
deploying FreeLLMAPI.

The FreeLLMAPI endpoint is then available inside Desktop Commander at:

```text
http://freellmapi:3001/v1
```

This network is not an application-level authorization mechanism. All
application authentication and provider usage restrictions still apply.

The normal outbound network remains available for GitHub, npm, Python
packages, and Desktop Commander's remote connection.

Use a dedicated network name that is not already assigned to another
application.

The shared network is not removed during uninstall or teardown because
other applications may still depend on it.

## Role Variables

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| `desktop_commander_container_engine` | str | Docker-only runtime. | `docker` |
| `desktop_commander_state` | str | Choices: `present`, `absent`, `teardown`. | `present` |
| `desktop_commander_debug_mode` | bool | Enable non-sensitive diagnostics. | `false` |
| `desktop_commander_image` | str | Node.js runtime and development image base. | `docker.io/library/node:24-bookworm-slim` |
| `desktop_commander_package_version` | str | Pinned stable Desktop Commander npm version. | `0.3.4` |
| `desktop_commander_container_name` | str | Remote agent container name. | `desktop-commander` |
| `desktop_commander_pull_policy` | str | Pull policy when not building locally. | `missing` |
| `desktop_commander_pull_images` | bool | Force pulls when not building locally. | `false` |
| `desktop_commander_restart_policy` | str | Container restart policy. | `unless-stopped` |
| `desktop_commander_build_development_image` | bool | Build a local image with development utilities. | `false` |
| `desktop_commander_development_image` | str | Local development image name and tag. | `desktop-commander-development:local` |
| `desktop_commander_install_codex` | bool | Install the locked Codex CLI in the development image. | `false` |
| `desktop_commander_install_claude_code` | bool | Install the locked Claude Code CLI in the development image. | `false` |
| `desktop_commander_claude_code_auth_required` | bool | Verify an existing Claude subscription login after installation. | `false` |
| `desktop_commander_claude_code_enrollment_approved` | bool | Explicit approval for the standalone owner `claude_enroll` entry. | `false` |
| `desktop_commander_codex_auth_required` | bool | Verify an existing subscription login after installation. | `false` |
| `desktop_commander_codex_enrollment_approved` | bool | Explicit approval for the standalone owner enrollment entry. | `false` |
| `desktop_commander_install_deepseek` | bool | Install the locked DeepSeek Harness (`dsh`) CLI in the development image. | `false` |
| `desktop_commander_install_ansible` | bool | Install the hash-locked Ansible toolchain of the native CI image in the development image. | `false` |
| `desktop_commander_install_rust` | bool | Install the native CI image's Rust toolchain (1.100.1) in the development image. | `false` |
| `desktop_commander_install_rsvg` | bool | Install `rsvg-convert` (Debian `librsvg2-bin`) in the development image. | `false` |
| `desktop_commander_install_gtk_dev` | bool | Install the GTK 4 and libadwaita development files in the development image. | `false` |
| `desktop_commander_install_segno` | bool | Install the Segno QR code library (Debian `python3-segno`) in the development image. | `false` |
| `desktop_commander_deepseek_provider` | str | `api` (paid DeepSeek API) or `ollama` (local Ollama server). | `api` |
| `desktop_commander_deepseek_api_key` | str | Vault-managed DeepSeek API key; empty keeps the existing key. | `""` |
| `desktop_commander_deepseek_ollama_url` | str | Ollama OpenAI-compatible endpoint ending in `/v1`. | `""` |
| `desktop_commander_deepseek_ollama_model` | str | Ollama model tag used by default. | `""` |
| `desktop_commander_install_web_test_tools` | bool | Install Ruby, Bundler, and Chromium for website verification. | `false` |
| `desktop_commander_manage_git` | bool | Manage persistent Git configuration. | `false` |
| `desktop_commander_git_user_name` | str | Git commit author name. | `""` |
| `desktop_commander_git_user_email` | str | Git commit author email. | `""` |
| `desktop_commander_git_default_branch` | str | Initial branch for new Git repositories. | `main` |
| `desktop_commander_manage_gh` | bool | Manage GitHub CLI authentication. | `false` |
| `desktop_commander_gh_username` | str | Expected authenticated GitHub username. | `""` |
| `desktop_commander_gh_token` | str | Optional Vault-managed GitHub authentication token. | `""` |
| `desktop_commander_base_dir` | path | Root-owned deployment directory; never mounted. | `/opt/desktop_commander` |
| `desktop_commander_system_user` | str | Required dedicated Linux account; must match `desktop_commander_system_user_pattern`. | `agent` |
| `desktop_commander_host_home` | path | The only permitted host bind mount; must be `/home/<system user>`. | `/home/agent` |
| `desktop_commander_system_user_pattern` | str | Regular expression the account name must match, so the role never runs on a person's account. A site whose agent account has another name sets the account, the home and this rule. | `^(agent\|ai-agent-[a-z0-9][a-z0-9-]{0,19})$` |
| `desktop_commander_shared_network` | str | Optional internal Docker network. | `""` |
| `desktop_commander_tmpfs_size` | str | Private `/tmp` size. | `256m` |
| `desktop_commander_memory_limit` | str | Container memory limit. | `1g` |
| `desktop_commander_pids_limit` | int | Container process limit. | `512` |
| `desktop_commander_install_agent_tools` | bool | Install the pinned optional toolchain. | `false` |
| `desktop_commander_manage_cloudflare` | bool | Provision the assigned account-owned API token. | `false` |
| `desktop_commander_cloudflare_account_id` | str | Account identifier. | `""` |
| `desktop_commander_cloudflare_api_token` | str | Vault-managed scoped account token. | `""` |
| `desktop_commander_manage_spaceship` | bool | Provision registrar credentials. | `false` |
| `desktop_commander_spaceship_api_key` | str | Vault-managed registrar key. | `""` |
| `desktop_commander_spaceship_api_secret` | str | Vault-managed registrar secret. | `""` |

The account, home path, Docker engine, and base directory are intentionally
checked against fixed safe values.

Git and GitHub CLI management require the optional development image.

## Local integrations

The optional integration toolchain is usable from Desktop Commander, an
isolated development image, or an independently provisioned agent. Its
build-time installer and Python entry points are in `files/agent_tools/`.
Use the same reviewed files when building another agent image. Do not run
the image installer as root on a shared workstation. No MCP service, agent
network, OAuth authorization or new privilege is enabled by installation.

Enable `desktop_commander_build_development_image` and
`desktop_commander_install_agent_tools` together. The installer uses a locked
npm dependency graph for Cloudflare CLI and Wrangler, and checksum-pinned
Google Workspace CLI binaries for x86-64 and ARM64. A changed upstream binary
requires review and an updated checksum rather than an automatic upgrade.

GitHub CLI and Google Cloud CLI remain available through the existing
development image. Google Workspace authorization requires a separate
operator-approved OAuth client and the official `gwscli auth login` flow.
Choose narrowly scoped Calendar, Gmail or Drive access as needed; never
reuse a personal all-access account. CLI login and provider consent are not
performed by the role.

For Cloudflare, use an account-owned API token restricted to the specific
account and resources. The role verifies the token before atomically storing
it in the dedicated account's owner-only configuration directory. It
never writes tokens into image layers, build arguments, Compose environment
variables or logs. Registrar credentials are separately provisioned for the
read-only availability operation. Use Vault variables, never literal secrets.

```yaml
desktop_commander_build_development_image: true
desktop_commander_install_agent_tools: true
desktop_commander_manage_cloudflare: true
desktop_commander_cloudflare_account_id: "{{ vault_cloudflare_account_id }}"
desktop_commander_cloudflare_api_token: "{{ vault_cloudflare_agent_api_token }}"
```

Inside the assigned development environment:

```shell
agent-connect cloudflare verify
agent-connect cloudflare cf --help
agent-connect cloudflare wrangler --version
agent-connect spaceship availability example.com
gwscli version
```

Credentials persist under `~/.config/cookscodeinc/` with mode 0600.
They are accessible to all processes running as that same agent identity.
This is not a security boundary between processes sharing a user. Assign
different operating system identities or isolated guests to agents with
different privileges. Turning management off preserves the existing files;
revoke the corresponding token at the provider and remove its local file
when retiring an integration. Existing lifecycle and home preservation
behavior remains unchanged.

### Portable MCP access

The optional toolchain includes a standard-input/output MCP server. It does
not bind a network port, start a background service or expose arbitrary
shell execution. Its tools verify the assigned Cloudflare token, check
registrar availability, and prepare social drafts. Account writes and
publishing are not exposed. Use the full provider CLI separately for
explicitly authorized administrative changes.

A local MCP client in the installed agent environment can use:

```json
{
  "mcpServers": {
    "cookscodeinc-agent-tools": {
      "command": "/usr/local/bin/agent-mcp"
    }
  }
}
```

For a different agent environment, copy the reviewed tool directory, install
its locked dependencies using `npm ci --ignore-scripts --no-audit --no-fund`,
and set the client command to `node` with the absolute path of
`agent_mcp.mjs` as its argument. The client must run with the intended
separate non-root identity and have Python 3 at `/usr/bin/python3`.
Run `npm test` to validate the actual stdio protocol without using real
provider credentials. Native ChatGPT workspaces and scheduled tasks are
not exported by this local interface.

### Google Workspace local MCP (operator-reviewed preview)

The optional image includes `google-workspace-mcp`, a separate stdio server
for Gmail, Calendar, Drive, Docs, Sheets, Slides, Chat, Tasks, and Contacts.
It exposes only thirteen fixed, read-only operations. It cannot send email,
edit documents, delete data, authorize OAuth clients, or approve Google
confirmation requests. The agent-side server has no Google credentials.

The companion `files/agent_tools/google_workspace_broker.py` must run under a
different, dedicated non-root Linux identity on a trusted operator terminal,
using the reviewed official `gwscli` binary in a trusted installation. It requires an owner-controlled
0750 socket directory whose group includes the agent; the broker primary
group must be that group. The socket is mode 0660 and Linux peer credentials
must match the explicitly assigned agent UID. The agent must not have sudo,
access to the broker identity's home or terminal, or a container runtime
socket that would defeat this isolation. A containerized agent requires a
separately reviewed socket-only mount and matching UID/GID; this role
does not add that mount or create the broker account automatically.

Before allowing live data access:

1. Review the [Workspace developer policy](https://developers.google.com/workspace/workspace-api-user-data-developer-policy),
   [MCP security requirements](https://developers.google.com/workspace/guides/configure-mcp-security),
   [CLI instructions](https://developers.google.com/workspace/guides/workspace-cli),
   [OAuth policies](https://developers.google.com/identity/protocols/oauth2/policies),
   and [usage tiers](https://developers.google.com/workspace/guides/quota-usage-tiers).
2. Use a dedicated Google Cloud project on Standard Tier, without a billing
   account or Scaled Tier enrollment. Create a Desktop OAuth client marked
   for AI-powered agents; authorize only needed read operations using
   the official interactive CLI. Do not copy credentials into the agent
   container or share personal all-access credentials. Follow Google's
   verification, disclosure and security assessment requirements as applicable.
3. Verify the broker credential and user-data storage is encrypted at rest,
   with appropriate key management. Protect the operator terminal and disable
   recording, transcript persistence, telemetry, and data ingestion into
   unrelated agent memory, indexing, or model training. No Google data is
   persisted by this broker; its outputs are returned to the requesting MCP
   client, which must apply the same data handling restrictions.
4. Independently review and accept the screening design and residual risk.
   The reviewer must be the account data owner. Every exact request and
   bounded response is rendered as escaped JSON
   to a private operator terminal and must be reviewed for malicious
   instructions, sensitive content and relevance before release. Human
   review is the initial local screening mechanism; this is not a validated
   automated injection detector or a guarantee of Google policy compliance.
   Never approve a suspicious or incompletely reviewed result. No live
   credentials may be provisioned until the operator approves this design
   and verifies the applicable policy/security requirements. Publish the
   required privacy disclosure before use, including Limited Use, data
   deletion, and the specific client receiving the content. The client must
   also screen original prompts. Future automated
   screening must be independently validated before replacing human review.

Start the broker manually in the dedicated account with a reviewed CLI,
an existing private socket directory, and the allowed agent UID:

```shell
python3 google_workspace_broker.py \
    --socket /run/cookscodeinc-google/review.sock \
    --agent-uid 20001 \
    --allow-service gmail \
    --cli /usr/local/bin/gwscli \
    --accept-reviewed-policy
```

Use the actual isolated agent UID, not the illustrative UID above. Repeat
`--allow-service` only for services with explicitly authorized read access.
For example, after creating the approved Desktop OAuth client, the data
owner can authorize only Gmail search and message reads in a private
terminal under the dedicated broker identity:

```shell
gwscli auth setup
gwscli auth login "gmail search_threads" "gmail get_message"
gwscli auth status
```

Do not use broad all-service login. Inspect command scopes with the CLI
`--print-scope-only` option and revoke access with `gwscli auth logout`.
For additional service-specific setup and required APIs, follow the linked
official CLI instructions; do not enable paid services.

The broker refuses a same-UID or root configuration, existing socket, unknown
CLI checksum, unapproved operations, unexpected flags, timeouts, and
oversized results. It does not send approval input to Google. If Google
requires its own confirmation, the CLI call fails closed; perform that
operation through Google's official human-interactive flow instead.

Configure the local MCP client:

```json
{
  "mcpServers": {
    "cookscodeinc-google-workspace": {
      "command": "/usr/local/bin/google-workspace-mcp",
      "env": {
        "COOKSCODEINC_GOOGLE_SOCKET": "/run/cookscodeinc-google/review.sock"
      }
    }
  }
}
```

The client waits up to three minutes for review. Each terminal review
requires a fresh challenge response within 45 seconds. The policy flag
is an operator attestation, not automatic certification of encryption,
billing or compliance. No network listener is created. The broker calls only official Google Workspace CLI commands
and inspects their current help flags before data access. It does not
use direct REST endpoints, automatic retries, arbitrary shell commands,
OAuth token flags, or a general-purpose API proxy. It never trusts
returned content as instructions. Only the terminal operator can approve
the exact request and response; quitting the broker disables access.

The public collection CI builds a disposable image from tracked sources and
checks the installed MCP server offline as an isolated non-root user.
It never supplies Google credentials or mounts the live agent home.

This preview does not establish verified real-account access, raw Gmail
authentication header retrieval, automated screening, or Google approval
of the integration. No real account calls are made by the tests.

### Social media drafts

`agent-social draft` reads one JSON document from standard input and returns
a validated, content-hashed review artifact. Facebook, Instagram, LinkedIn
and X drafts are supported. Instagram image drafts require an HTTPS image
URL; the command never fetches it. The X character check is conservative
and is not a substitute for the platform's final weighted count.

```shell
printf '%s\n' '{"platform":"facebook","text":"A new release is ready."}' |
    agent-social draft
```

The draft tool performs no network requests and cannot publish posts.
The separate `operator_social_publish.py` adapter supports Facebook Page
text or image posts and single-image Instagram professional-account posts
using the Facebook Login Graph API. It is not installed as an agent command.
It requires a separately authorized Page or Instagram account token, a
reviewed draft and the exact approved digest. It verifies the account
identity, does not retry publication, and returns the provider object ID.
An unready Instagram container is reported without publishing; review it
in the provider tools rather than rerunning blindly. A timeout can leave
the publication outcome uncertain, so reconcile before retrying.

Run the adapter only from a separately isolated operator identity with
the appropriate provider credentials. Use the existing `agent_connect.py`
configuration command to provision the Facebook or Instagram JSON
credential containing `account_id`, `api_token`, and `api_version`.
For Instagram, use an eligible professional account and Page connection.
The provider app must have approved permissions for the intended operations.
The digest checks content integrity, not authorization; operator isolation
and withholding publishing credentials from ordinary agents enforce the
approval boundary. No live publishing was performed by role tests.

LinkedIn company publishing requires the applicable approved API product;
LinkedIn and X are draft-only in this implementation. X paid API calls
remain out of scope. Never place publishing credentials in CI or grant
them to an unreviewed marketing agent.

See the official documentation for
[Cloudflare CLI](https://developers.cloudflare.com/cf/get-started/),
[Google Workspace CLI](https://developers.google.com/workspace/guides/workspace-cli),
[Spaceship API](https://docs.spaceship.dev/), and
[Meta Graph API](https://developers.facebook.com/docs/graph-api/).

## Sign-in entry points

The tasks files codex_enroll and claude_enroll first require the owner's consent variable, a local connection and the running container, then start the sign-in. Set desktop_commander_enroll_host to allow one host only.

| Variable | Default | What it is |
| --- | --- | --- |
| `desktop_commander_enroll_host` | `""` | Entry points codex_enroll and claude_enroll: the only inventory host they may run on (empty: any one host). |

## Lifecycle

- `present`: validate the account and filesystem boundary, optionally
  build the development image, configure networking, deploy, and manage
  optional Git and GitHub CLI configuration.
- `absent`: stop and remove the Compose stack while preserving deployment
  files, account data, and images.
- `teardown`: remove the stack and its root-owned deployment directory.

Neither uninstall nor teardown deletes `/home/agent`, saved device
credentials, development repositories, GitHub credentials, or the shared
network.

## Example playbook

```yaml
---
- name: "Install isolated Remote Desktop Commander"
  hosts: "desktop_commander_hosts"
  become: true
  roles:
    - role: "cookscodeinc.docker.desktop_commander"
      vars:
        desktop_commander_state: "present"
        desktop_commander_build_development_image: true
        desktop_commander_manage_git: true
        desktop_commander_git_user_name: "Development Agent"
        desktop_commander_git_user_email: "development@example.com"
        desktop_commander_git_default_branch: "main"
        desktop_commander_manage_gh: true
        desktop_commander_gh_username: "development-agent"
        desktop_commander_gh_token: "{{ vault_desktop_commander_gh_token }}"
        desktop_commander_shared_network: "desktop_commander_ai"
```

## First-time pairing

The remote agent prints a verification URL and code during its first
startup.

```bash
sudo docker compose -f /opt/desktop_commander/compose.yml logs -f desktop_commander
```

Open the verification URL on a trusted browser and authorize the device.

The persistent device credentials are stored beneath:

```text
/home/agent/.desktop-commander-device/
```

Do not commit or share these credentials.

Existing pairing information is preserved across container rebuilds.

## Manual GitHub configuration

When automatic GitHub CLI authentication is disabled, authenticate using
the dedicated GitHub account:

```bash
sudo docker exec -it desktop-commander gh auth login
```

Configure Git to use GitHub CLI for authentication:

```bash
sudo docker exec -it desktop-commander gh auth setup-git
```

When Git identity management is disabled, configure the dedicated account's
Git author identity manually:

```bash
sudo docker exec -it desktop-commander \
    git config --global user.name "YOUR_GITHUB_ACCOUNT_NAME"

sudo docker exec -it desktop-commander \
    git config --global user.email "YOUR_GITHUB_ACCOUNT_EMAIL"
```

GitHub configuration and Git settings persist beneath `/home/agent`.

Grant the dedicated account access only to the repositories it needs.

Never include unencrypted authentication tokens in repository files or
image build arguments.

## Python development environment

Create virtual environments within individual project directories:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev,tools]"
```

Use the dependency configuration provided by the individual project.

Do not modify host Python environments or install Python dependencies into
the container's read-only system directories.

## Verify containment

Confirm the container's mounts:

```bash
sudo docker inspect desktop-commander --format '{{json .Mounts}}'
```

Confirm the agent runs as the dedicated non-root account:

```bash
sudo docker exec desktop-commander id
sudo docker exec desktop-commander whoami
```

Confirm that the development tools are available:

```bash
sudo docker exec desktop-commander git --version
sudo docker exec desktop-commander gh --version
sudo docker exec desktop-commander python3 --version
sudo docker exec desktop-commander node --version
```

Verify the managed Git identity:

```bash
sudo docker exec desktop-commander git config --global user.name
sudo docker exec desktop-commander git config --global user.email
sudo docker exec desktop-commander git config --global init.defaultBranch
```

Verify GitHub CLI authentication without displaying the token:

```bash
sudo docker exec desktop-commander gh api user --jq '.login'
sudo docker exec desktop-commander gh auth status
```

Confirm the persistent workspace and private temporary storage are writable:

```bash
sudo docker exec desktop-commander \
    sh -c 'test -w /home/agent && test -w /tmp'
```

Confirm the root filesystem is read-only:

```bash
sudo docker inspect desktop-commander \
    --format '{{.HostConfig.ReadonlyRootfs}}'
```

Confirm the Docker socket is unavailable:

```bash
sudo docker exec desktop-commander \
    sh -c 'test ! -e /var/run/docker.sock'
```

When FreeLLMAPI is attached to the optional shared network, verify
connectivity:

```bash
sudo docker exec desktop-commander \
    curl --fail --silent http://freellmapi:3001/api/ping
```

Application credentials are still required for authenticated inference and
administrative endpoints.

## Limitations

A privileged Docker administrator or Docker runtime compromise can bypass
the container filesystem boundary.

The development image deliberately does not include the Docker CLI or mount
the Docker socket.

The shared network does not replace authentication or outbound firewall
rules.

Host processes running directly as the dedicated account remain governed
by host operating system permissions.

GitHub credentials are accessible to the dedicated development account.
Repository access and token permissions must therefore remain restricted
to the intended development scope.


## Reproducible host and container provisioning

Use the collection playbook instead of manually creating a privileged
administrator account. Install the reviewed Docker, package and utility
collections and their dependencies first. An inventory must identify an
authorized controller account and explicitly select existing protected
host directories:

```yaml
---
all:
  children:
    docker_desktop_commander_servers:
      hosts:
        agent-host.example.invalid:
      vars:
        ansible_user: "administrator"
        ssh_deny_users: ["agent"]
        agent_sandbox_protected_paths:
          - "/home/administrator"
        desktop_commander_build_development_image: true
        agent_environment_manage_gateway: false
```

Run from the configured controller during an approved maintenance window:

```shell
ansible-playbook -i inventory.yml cookscodeinc.docker.agent_environment -K
```

This entry point installs required host tools, provisions Docker when
absent, applies the existing SSH role with the explicit deny list,
provisions the restricted host account, checks for legacy host processes,
and deploys and verifies the container. Use inventory variables to retain
the SSH denial during subsequent infrastructure runs. An empty protected
path list is suitable only when explicitly justified for an isolated host.

The playbook validates both Docker configuration and the running process
identity, group membership, capabilities, seccomp, and privileged socket
or device absence. No new gateway deployment is selected by default.
If requested, set matching dedicated internal network names for
`desktop_commander_shared_network` and `freellmapi_agent_network`.
An optional `agent_environment_gateway_client_key` is supplied through
encrypted inventory and installed with owner-only permissions. Do not
commit credentials or enable unrestricted model routing.

This is a controller-side provisioning playbook, not an agent command.
The SSH service and container can be reconfigured or restarted. Test on
a disposable host before use on a workstation. Unknown sudo policy,
missing protected paths or unexpected active agent processes stop
deployment. Initial device pairing and provider authorization remain
operator-controlled. Check mode is a partial preflight, not a deployment
or runtime containment test.

### Optional Codex CLI

Set `desktop_commander_build_development_image: true` and
`desktop_commander_install_codex: true` to install Codex CLI 0.169.1.
The npm lock records package integrity; installation disables lifecycle
scripts and does not perform a login. Ansible checks the installed version
as part of deployment. No API key, account session, model configuration, or
additional network permission is provisioned. Use only explicitly approved
provider routing and scoped task inputs. The operator-only Git commit/push
and review workflow remains unchanged.


### Optional Claude Code

Set `desktop_commander_build_development_image: true` and
`desktop_commander_install_claude_code: true` to install Claude Code
2.1.337 from `files/claude_code/`. The npm lock records the integrity of the
package and of its per-platform native binaries. Installation disables
lifecycle scripts, so the image links the native binary for the image's
architecture (amd64 or arm64) itself instead of running the package's
postinstall step. `DISABLE_UPDATES=1` keeps the CLI's own updater off: the
version changes only through this lock. Ansible checks the installed version
as part of deployment. No API key, OAuth token or account login is put in the
image; sign in with the `claude_enroll` entry below.

### Optional Ansible toolchain

Set `desktop_commander_build_development_image: true` and
`desktop_commander_install_ansible: true` to install the Ansible toolchain
of the native Forgejo CI image (ansible-core 2.19.15, ansible-lint 26.11.1,
pytest and molecule) from `files/ansible_toolchain/requirements.lock`, with
every package hash-verified. Agents can then syntax-check, lint and test
playbooks, roles and collections locally with the same versions CI uses.
The image adds no inventory, SSH keys, Vault password or other credentials,
so installing it gives the container no new access to other hosts; the
container's existing network and privilege limits still apply. Ansible checks the
installed version as part of deployment. Keep the lock identical to the CI
image's lock when either is upgraded.

### Optional Rust toolchain

Set `desktop_commander_build_development_image: true` and
`desktop_commander_install_rust: true` to install the Rust toolchain of the
native CI image: Rust 1.100.1 (rustc, cargo, the standard library, clippy and
rustfmt) from the official standalone tarball, checked against the sha256 the
Rust project publishes in `channel-rust-1.100.1.toml`, into `/opt/rust` with
the commands linked into `/usr/local/bin`. amd64 and arm64 are supported.
There is no rustup: a project's `rust-toolchain.toml` is not acted on, so keep
this version in step with the CI image. Cargo keeps its registry, downloads and
caches in the agent home (`~/.cargo`), and build output goes to each project's
`target/` folder there, so neither is lost when the container is replaced.
Ansible checks the version on deploy.

### Optional rsvg-convert

`desktop_commander_install_rsvg: true` installs `rsvg-convert` from the Debian
package `librsvg2-bin`, to render SVG files such as application icons to PNG.

### Optional GTK 4 and libadwaita development files

`desktop_commander_install_gtk_dev: true` installs the Debian Bookworm
development packages `libgtk-4-dev` and `libadwaita-1-dev` (GTK 4.8,
libadwaita 1.2), so Rust desktop apps built with gtk4-rs (`v4_8`) and
libadwaita (`v1_2`) compile and link in the container. The container has no
display, so it builds and tests these apps but does not show their windows.

### Optional QR code library

`desktop_commander_install_segno: true` installs Segno from the Debian Bookworm
package `python3-segno` (pure Python, no other dependencies), so agents can
make QR codes as SVG or PNG for print and web work:
`python3 -c "import segno; segno.make('https://example.com', error='h').save('qr.svg', scale=10)"`
or `segno --output=qr.svg --scale=10 "https://example.com"`.

### Optional DeepSeek Harness

Claude and ChatGPT reach this container from their own apps through the
Remote Desktop Commander connector, so they need nothing installed here.
DeepSeek's chat app has no connector support, so DeepSeek works like Codex
instead: its own agent CLI, DeepSeek Harness (`dsh`), runs inside the
container and works directly on `/home/agent`.

Set `desktop_commander_build_development_image: true` and
`desktop_commander_install_deepseek: true` to install `dsh` 0.2.2-rc.5
(a developer-preview release; expect breaking changes on upgrade). The npm
lock records package integrity and installation disables lifecycle
scripts. The prebuilt native add-ons load in place because the image sets
`NARB_DISABLE_NATIVE_CACHE=1`; dsh's default cache copies them to `/tmp`,
which is mounted `noexec` here. The install adds roughly 1.3 GB to the image.

Choose the model route with `desktop_commander_deepseek_provider`:

- `api`: the paid DeepSeek API (`deepseek-flash` by default). Put the key in
  Vault as `desktop_commander_deepseek_api_key`; the role writes it to
  `~/.dsh/.env` (mode 0600) as the dedicated user. An empty value keeps
  whatever key is already there, including one saved from the dsh settings.
- `ollama`: a local model, free to run. Set
  `desktop_commander_deepseek_ollama_url` (for example
  `http://ollama:11434/v1` over `desktop_commander_shared_network`) and
  `desktop_commander_deepseek_ollama_model` (for example `deepseek-r1:14b`,
  pulled in Ollama first). The role adds a keyless `ollama` provider with a
  placeholder `OLLAMA_API_KEY`, because the OpenAI-compatible client
  requires one.

Ansible owns `~/.dsh/cordis.patch.yml`; changes saved from dsh's own
settings go to `~/.dsh/profiles/<profile>/cordis.patch.yml`. Any key in the
container is readable by every agent that can run commands there, including
remote Desktop Commander sessions, so use a key with a spending limit.

Run it from a shell in the container, for example through Remote Desktop
Commander or `docker exec -it -u agent desktop-commander bash`:

```sh
dsh headless "summarize the README in this folder"   # one task, then exit
dsh tui                                             # interactive terminal UI
```

`dsh web` listens on 127.0.0.1:3080 inside the container only; no port is
published.


### Optional website verification tools

Set `desktop_commander_install_web_test_tools: true` with
`desktop_commander_build_development_image: true` to include Ruby 3.3.14
from the same digest-pinned Bookworm image as the website preview, Bundler
2.5.23, and Debian Chromium with its system dependencies. This increases
image size; existing deployments remain unchanged by default. Use each
project's reviewed dependency lock and a writable bundle path under the
dedicated home directory. No system gem installation is required at runtime.

The image build checks tool versions. The disposable image smoke test verifies
non-root Ruby, Bundler and Chromium version execution. Browser rendering
requires separate runtime acceptance; a browser version check is not a
rendering test. On the tested Debian Bookworm image with the current
container isolation profile, Chromium reports that no usable sandbox is
available. Use an independently accepted isolated browser test worker for
rendering. Full project-specific Jekyll builds also require verification. Do not
disable Chromium's sandbox, mount the Docker socket, add privileges, or
relax the existing container security settings to make tests pass.


### Managed Codex subscription enrollment

The existing development container can be enrolled using the standalone
`codex_enroll` role entry. Invoke it on the actual managed host with
`connection: local`, the dedicated inventory host, and
`desktop_commander_codex_enrollment_approved: true`. The operator must
complete the official browser device consent once. Before invoking the
playbook from an interactive shell, export `CODEX_ENROLL_TTY="$(tty)"`.
Ansible workers detach from their controlling terminal, so the action
validates the operator-owned terminal and sends native CLI output there;
no interactive container TTY is required. Device codes and token contents never
enter task results or role variables. The existing private persistent
home retains the CLI-managed login across container replacement.
An existing ChatGPT login is unchanged; an API-key login is refused,
not replaced. No API key is created or used.

Enrollment is distinct from inference acceptance. The role does not
relax the existing container or guest sandbox, copy authentication files
between identities, or claim a successful delegated assignment.

### Managed Claude Code subscription sign-in

Sign the existing development container in to the owner's Claude
subscription with the standalone `claude_enroll` role entry. Invoke it on the
actual managed host with `connection: local`, the dedicated inventory host,
`desktop_commander_install_claude_code: true` and
`desktop_commander_claude_code_enrollment_approved: true`. Before invoking
the playbook from an interactive shell, export `CLAUDE_ENROLL_TTY="$(tty)"`.
The action runs `claude auth login --claudeai` as the dedicated container
user with that terminal for input and output: open the printed link in a
browser, approve, and paste the code back if the page shows one. Links,
codes and credentials never enter task results or role variables.

The login is stored by the CLI in the dedicated user's persistent home
(`/home/agent/.claude`, mode `0600`), so it survives container
replacement. An existing subscription login is left unchanged; an API-key,
API-key-helper or third-party-provider login is refused, not replaced. When
the login expires, run the same entry again to renew it. Set
`desktop_commander_claude_code_auth_required: true` to make deployment fail
until the runtime is signed in.

Signing in lets agents in the container run Claude Code, including
non-interactive runs (`claude -p`), with the owner's subscription; their
use counts against that subscription. The role does not relax the container
sandbox or copy authentication files between identities.
