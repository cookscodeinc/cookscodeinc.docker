# Desktop Commander Docker role

`cookscodeinc.docker.desktop_commander` deploys the Desktop Commander remote
device agent in a restricted Docker container using the collection's shared
`cookscodeinc.utils.container_engine` lifecycle role.

The role optionally builds a dedicated development image containing Git,
GitHub CLI, Google Cloud CLI, Python, and other development utilities.
Git identity and GitHub CLI authentication can also be managed through Ansible.

This is a host filesystem isolation deployment, not a general-purpose
administrative access agent. The only host bind mount is `/home/chat-gpt`;
the container also has its own private `/tmp`.

## Critical safety requirements

- Run on a host with a dedicated `chat-gpt` account whose home directory is
  owned by that account and has mode `0700`.
- Stop and disable all previous unsandboxed Remote Desktop Commander agents
  before deployment.
- Do not bind-mount `/var/run/docker.sock`, `/`, personal home directories,
  backup directories, storage directories, or privileged host devices.
- No nested mounts are allowed beneath `/home/chat-gpt`.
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
- A dedicated `chat-gpt` account with `/home/chat-gpt` owned by that account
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

The image creates a non-root `chat-gpt` account matching the host account's
UID and GID. Conflicting account identifiers cause the build to fail.

The Desktop Commander package version remains explicitly configured through
`desktop_commander_package_version`.

The base image and Debian packages are not pinned to immutable digests or
individual package versions. Rebuilds remain operator-controlled.

Python applications, Ansible, and project-specific development dependencies
should be installed into virtual environments under `/home/chat-gpt`.

The container's root filesystem remains read-only.

The private `/tmp` mount remains non-executable. If a trusted development
operation requires executable temporary files, use a private temporary
directory beneath `/home/chat-gpt` for that operation.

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
directory defaults to `/home/chat-gpt/.config/gcloud` and persists through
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

Git configuration persists beneath `/home/chat-gpt`.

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
| `desktop_commander_manage_git` | bool | Manage persistent Git configuration. | `false` |
| `desktop_commander_git_user_name` | str | Git commit author name. | `""` |
| `desktop_commander_git_user_email` | str | Git commit author email. | `""` |
| `desktop_commander_git_default_branch` | str | Initial branch for new Git repositories. | `main` |
| `desktop_commander_manage_gh` | bool | Manage GitHub CLI authentication. | `false` |
| `desktop_commander_gh_username` | str | Expected authenticated GitHub username. | `""` |
| `desktop_commander_gh_token` | str | Optional Vault-managed GitHub authentication token. | `""` |
| `desktop_commander_base_dir` | path | Root-owned deployment directory; never mounted. | `/opt/desktop_commander` |
| `desktop_commander_system_user` | str | Required dedicated Linux account. | `chat-gpt` |
| `desktop_commander_host_home` | path | The only permitted host bind mount. | `/home/chat-gpt` |
| `desktop_commander_shared_network` | str | Optional internal Docker network. | `""` |
| `desktop_commander_tmpfs_size` | str | Private `/tmp` size. | `256m` |
| `desktop_commander_memory_limit` | str | Container memory limit. | `1g` |
| `desktop_commander_pids_limit` | int | Container process limit. | `512` |

The account, home path, Docker engine, and base directory are intentionally
checked against fixed safe values.

Git and GitHub CLI management require the optional development image.

## Lifecycle

- `present`: validate the account and filesystem boundary, optionally
  build the development image, configure networking, deploy, and manage
  optional Git and GitHub CLI configuration.
- `absent`: stop and remove the Compose stack while preserving deployment
  files, account data, and images.
- `teardown`: remove the stack and its root-owned deployment directory.

Neither uninstall nor teardown deletes `/home/chat-gpt`, saved device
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
/home/chat-gpt/.desktop-commander-device/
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

GitHub configuration and Git settings persist beneath `/home/chat-gpt`.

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
    sh -c 'test -w /home/chat-gpt && test -w /tmp'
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
        ssh_deny_users: ["chat-gpt"]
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
