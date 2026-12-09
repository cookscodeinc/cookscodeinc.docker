# Forgejo

Private, local-first Git collaboration using a rootless Docker Compose image and
SQLite. The initial deployment binds HTTP and SSH only to loopback, denies
anonymous viewing and registration, and forces private repositories. The
application owns generated settings and persistent keys in its data volume;
Ansible enforces the declared settings through the Compose environment.

## Role Variables

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| `forgejo_state` | str | Container lifecycle state: present, absent, teardown. | `"present"` |
| `forgejo_debug` | bool | Display non-sensitive configuration. | `false` |
| `forgejo_container_engine` | str | Supported Compose engine: docker. | `"docker"` |
| `forgejo_base_dir` | path | Absolute role-owned deployment directory. | `"/opt/forgejo"` |
| `forgejo_bind_ip` | str | Loopback binding; other interfaces are refused. | `"127.0.0.1"` |
| `forgejo_pull_images` | bool | Pull images before starting the stack. | `false` |
| `forgejo_restart_policy` | str | Restart policy: no, always, on-failure, unless-stopped. | `"unless-stopped"` |
| `forgejo_image` | str | Version-pinned rootless container image. | `"codeberg.org/forgejo/forgejo:15.0.12-rootless"` |
| `forgejo_hostname` | str | Local advertised hostname. | `"127.0.0.1"` |
| `forgejo_external_url` | str | Local base URL with trailing slash. | `"http://127.0.0.1:3300/"` |
| `forgejo_http_port` | int | Host HTTP port. | `3300` |
| `forgejo_ssh_port` | int | Host SSH port. | `2322` |
| `forgejo_actions_enabled` | bool | Native Forgejo Actions (CI); `false` disables CI. | `true` |
| `forgejo_teardown_confirm` | bool | Required for destructive teardown. | `false` |
| `forgejo_initialize` | bool | Explicit owner-authorized first administrator enrollment. | `false` |
| `forgejo_admin_reconcile_password` | bool | Explicitly reconcile the sole matching bootstrap administrator. | `false` |
| `forgejo_admin_username` | str | Expected administrator username. | `""` |
| `forgejo_admin_email` | str | Expected administrator email. | `""` |
| `forgejo_admin_password` | str | Caller-provided secret, never logged. | `""` |
| `forgejo_agent_access_approved` | bool | Explicit owner authorization for scoped repository access. | `false` |
| `forgejo_agent_username` | str | Separate non-administrator service account. | `""` |
| `forgejo_agent_repositories` | list | Explicit private repository namespace and name pairs. | `[]` |
| `forgejo_integration_approved` | bool | Explicitly approve local branch protection creation. | `false` |
| `forgejo_integration_repositories` | list | Private repository namespace, repository, signature writer and coordinator. | `[]` |
| `forgejo_integration_broker_approved` | bool | Explicit approval for the receipt-bound local coordinator. | `false` |
| `forgejo_integration_broker_client_user` | str | Existing controller account authorized to use the private socket. | `""` |
| `forgejo_integration_broker_policy` | dict | Distinct service identities plus exact per-PR receipts and/or once-approved repository policies. | `{}` |
| `forgejo_integration_broker_evidence_dir` | path | Private directory containing approved independent quality evidence. | `""` |
| `forgejo_identity_reconcile_approved` | bool | Explicit approval of automation email reconciliation. | `false` |
| `forgejo_identity_expected_user_id` | int | Exact existing local automation account ID. | `0` |
| `forgejo_identity_expected_email` | str | Existing verified address to preserve. | `""` |
| `forgejo_identity_canonical_email` | str | Independently reviewed canonical automation address. | `""` |

The standalone `initialize` entry creates the designated administrator on
an empty instance and sets the caller's password through the authenticated
loopback API. With explicit `forgejo_admin_reconcile_password: true`, it also
reconciles a rejected password for the sole matching active administrator.
A working login is unchanged; unrelated users are not modified. A random
temporary credential is passed to the native CLI and immediately replaced
through the local API. It may be briefly visible to privileged local process
inspection; the caller's Vault password is not passed in command arguments.
The collection never reads Ansible Vault directly. Forgejo enforces its own
password policy; input validation uses the documented default minimum of eight.

The `present` state starts the service and verifies HTTP health. Initial admin
provisioning and authenticated repository access must be accepted separately;
health alone does not establish a usable development forge. Actions remain
explicitly disabled until isolated runners are ready. No GitHub credentials,
automatic mirrors, host Docker socket, or existing repository data are mounted.

`absent` preserves the named volume. `teardown` explicitly destroys managed data;
back up and verify restoration before using it. No existing GitHub remote is
modified by this role. See https://forgejo.org/docs/v15.0/admin/installation/docker/.


The agent's own setup (its Forgejo account and token, the `git-remote-forgejo` and `forgejo-pr` tools and its
API socket) is in `cookscodeinc.ai.forgejo_agent_access`: a Forgejo set up with this role works without it.

Docker package management runs only in the normal installation state.
The standalone account enrollment entries use an existing deployment and
do not invoke package installation or require operating-system facts.

## Local pull request management

With the agent's tools installed (cookscodeinc.ai.forgejo_agent_access), use the tool directory on PATH to inspect a local
pull request without changing it:

```bash
forgejo-pr example-org/example-repo 1 inspect
```

The underlying merge helper supports numbered features into develop and
develop into main, but only for an explicitly authorized merge identity.
It verifies scoped private access, exact revisions, source identity,
mergeability, PR-only branch protection and trusted local checks. The server
performs the merge through its API, not a push to a protected ref.
The feature writer must not use the merge operation. Use the separate
coordinator workflow documented below after runtime acceptance.
No force merge, queued merge, automatic branch deletion, credential export
or GitHub publication is provided. Inspect uncertain results before retrying.

The separate owner-run `integration_policy` entry requires explicit approval
and a list of private repositories with preexisting non-administrator
`signature_writer` and `coordinator` identities, each distinct from the feature
writer and owner. It creates only
missing exact main, develop and cla-signatures rules, and refuses conflicting
existing or wildcard rules. Main/develop require local-quality and local-cla
checks, reject direct pushes and outdated PRs, apply rules to administrators, and
restrict merges to the designated coordinator. The client also requires each
status to come from the exact trusted verifier identity and bind the reviewed
base SHA, not just a matching status name.
The signature branch allows only the designated signing identity to push.
The separate authority design passed native pinned-version fixture testing.
This entry does not provision a signer or runner, or post status checks.

A separately scoped CI/CLA execution and status publishing design is required
before enabling integration on a production repository. Never manufacture
successful checks or substitute GitHub check results. Local checks must cover
the exact head and reviewed base. GitHub remains owner-published.

The standalone `integration_broker` entry provides a native-fixture-tested
local, receipt-bound coordinator and independent verifier. It requires an existing private controller
tool directory, a separate non-login coordinator account, and an independently
managed verifier identity. The controller submits only the exact approved
repository, PR number, source, target, head and base. The broker checks the
native PR policy, a bound owner-approved CLA receipt, required status
provenance and merge parents. The pilot
accepts only numbered features into develop. It does not run project CI,
publish statuses, reconcile CLA identity, or grant account privileges.
The disposable fixture and initial production pilot demonstrated independent
verification and a native protected merge. The disposable adversarial
security matrix passed. Every new receipt requires exact live evidence
binding and reviewed policy activation.

### Independent verification

The verifier library is deliberately separate from the merge process. It
accepts only an owner-pinned manifest and log from a separately trusted
quality execution boundary. The manifest binds repository, pull request,
source and target refs, head and base, source tree, quality workflow blob,
runner and profile, and the exact required step exit results. The verifier
rechecks the live PR and CLA evidence before publishing either required
status; the verifier must have neither direct push nor merge authority on
the target. Untrusted status creators, failed or duplicate required checks,
and stale branch revisions are rejected rather than overwritten.

The publisher service uses a separate root-managed verifier socket and
service identity, and reads only checksum-pinned root-owned evidence.
The independent project runner and native fixture execution have passed.
Each new receipt requires production evidence binding and owner-approved
activation. Do not use a feature writer's log or a synthetic test fixture
as production quality evidence.

### Repository policy mode (no per-PR owner step)

Exact receipts need an owner approval for every pull request. A repository
policy is approved once per repository instead. For each pull request into
`develop`, the verifier then proves live that the newest Forgejo Actions run
of the pinned native workflow on the exact head commit succeeded, that the
workflow is unchanged on head and base, and that every commit author and
committer maps to an approved identity covered by the CLA. It then publishes
`local-quality` and `local-cla`, and the coordinator merges through the same
protected gate. Branch protection and identity separation are unchanged.
See [Repository policy mode](docs/integration.md#repository-policy-mode)
for the fields, the one-time bootstrap of the workflow itself, and the
residual risks.

The `integration_identity` entry is an owner-run, native-fixture-tested
identity reconciliation operation. It
requires the exact account ID, original verified address, canonical reviewed
address, and existing repository scope. It uses only the native email field
of the existing account and verifies preservation of account properties,
verified addresses and declared repository permissions. It does not create
a user, reset credentials, modify access or publish CLA statuses. A failed
postcondition is an uncertain mutation, not authorization to retry. Pinned-version fixture acceptance demonstrated repeat convergence and
original token usability. Production reconciliation is a separate operation
and requires its own postconditions.

## Integration operations and acceptance

The detailed [integration guide](docs/integration.md) documents account
separation, approval inputs, exact receipt and evidence contracts, protected
branch rules, CLA verification, coordinator usage, and failure recovery.

The [validation record](docs/integration-validation.md) distinguishes native
fixture acceptance from source-only and development checks, and lists the
per-receipt production activation gates and initial production results.
The role does not yet provide a
complete autonomous CI or release pipeline.

Examples use fictional accounts and repositories. Deployment-specific
identity mappings, credentials, private evidence and approval records belong
in protected operator-managed configuration, not in role documentation.
## GitHub publish and contribution sync (optional)

Off by default. Set `forgejo_github_sync_enabled: true` to install a small
systemd timer service that keeps selected Forgejo repositories and their GitHub
copies in step without either side ever overwriting the other:

* approved branches (default `main`) are published to GitHub by fast-forward only;
* changes made on GitHub, and open outside pull requests, arrive on Forgejo as
  pull requests (`github-sync-<branch>`, `github-pr-<number>`) for normal review,
  CI and merge; GitHub marks the original pull request merged once published;
* GitHub-owned branches such as `cla-signatures` are copied into Forgejo by
  fast-forward only;
* feature branches, agents and the CI runner never contact GitHub; the service
  holds the only GitHub credentials (a read-only pull request token and one
  write deploy key per repository, all from Ansible Vault).

Setting the flag back to `false` removes the timer, program and credentials.
Design, safety rules, GitHub-side setup (deploy keys, ruleset bypass for
protected branches), operations and log reference:
[docs/github-sync.md](docs/github-sync.md).

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| `forgejo_github_sync_enabled` | bool | Install and run the GitHub sync; `false` removes it. | `false` |
| `forgejo_github_sync_host_user` | str | Dedicated non-login service account created for the sync. | `"forgejo-github-sync"` |
| `forgejo_github_sync_interval` | str | systemd interval between runs, such as `5min`. | `"5min"` |
| `forgejo_github_sync_forgejo_token` | str | Vault: Forgejo token with write access to the synchronized repositories. | `""` |
| `forgejo_github_sync_github_token` | str | Vault: GitHub token with read-only pull request and metadata access. | `""` |
| `forgejo_github_sync_github_known_hosts` | list | Pinned `github.com` host key lines; empty reads them from GitHub over HTTPS. | `[]` |
| `forgejo_github_sync_repositories` | list | Repository pairs with deploy keys and optional branch overrides; see docs. | `[]` |
| `forgejo_github_sync_default_publish` | list | Branches published to GitHub when a repository sets none. | `["main"]` |
| `forgejo_github_sync_default_copy_from_github` | list | GitHub-owned branches copied into Forgejo when a repository sets none. | `["cla-signatures"]` |
| `forgejo_github_sync_default_intake_bases` | list | GitHub pull request bases imported when a repository sets none. | `["develop"]` |
| `forgejo_github_sync_remove_cache` | bool | Also delete the local git cache when the sync is turned off. | `false` |

## CI package proxy (optional)

The native CI runner's job containers have no internet access. Turn on
`forgejo_ci_package_proxy_enabled` to install an HTTPS `CONNECT` proxy on the
host side of the isolated CI bridge. Through it, jobs can reach only exact,
allowlisted package registries: PyPI, npm and RubyGems by default. Jobs can
then install dependencies the way they do on GitHub Actions. The proxy
refuses every other host, port and plain HTTP. It also refuses any allowlisted
name that resolves to a non-public address, and any client other than the CI
guest. Its firewall guard adds only two tagged rules to the existing CI guard
table and checks the guest's libvirt UUID first.

| Variable | Type | Purpose | Default |
| --- | --- | --- | --- |
| `forgejo_ci_package_proxy_enabled` | bool | Install (true) or remove (false) the proxy. | `false` |
| `forgejo_ci_package_proxy_guest_uuid` | str | libvirt UUID of the dedicated CI guest. | `""` |
| `forgejo_ci_package_proxy_port` | int | Proxy port on the bridge host address. | `3128` |
| `forgejo_ci_package_proxy_allowed_hosts` | list | Exact registry host names. | PyPI, npm, RubyGems |
| `forgejo_ci_package_proxy_max_clients` | int | Concurrent tunnel limit. | `64` |
| `forgejo_ci_package_proxy_idle_timeout` | int | Idle tunnel timeout in seconds. | `300` |

See [docs/ci-package-proxy.md](docs/ci-package-proxy.md) for the design, workflow usage and residual risks.

## CI runner, CI images, guest key and CI read credentials

CI/CD is part of the Forgejo package. Each part is an entry point (`tasks_from`) with its own settings in
`meta/argument_specs.yml` and `state` of `present`, `absent` or `teardown`:

| Entry point | What it manages | Guide |
| --- | --- | --- |
| `ci_runner` | The CI runner guest VM (host part) and its registered runners (guest part) | [docs/ci_runner.md](docs/ci_runner.md) |
| `ci_image` | The offline CI images on the CI guest | [docs/ci_image.md](docs/ci_image.md) |
| `ci_guest_identity` | The CI guest's Ansible-managed administrator key (`ci_guest_identity/connect` connects with it) | [docs/ci_guest_identity.md](docs/ci_guest_identity.md) |
| `ci_read_credentials` | Read-only credentials that let CI clone the listed private repositories | [docs/ci_read_credentials.md](docs/ci_read_credentials.md) |
| `admin_session` | A Forgejo administrator login with a fresh password for one run | [docs/admin_session.md](docs/admin_session.md) |
| `transport` | Forgejo on a Unix socket (`forgejo_http_transport: unix`): the backend directory, proxy group and loopback front | [docs/transport.md](docs/transport.md) |

These came from the `cookscodeinc.ai` roles `forgejo_ci_runner`, `ci_image`, `ci_guest_identity`,
`forgejo_ci_read_credentials` and `forgejo_admin_session`. The `ci_image_*` and `ci_guest_identity_*` settings are
now `forgejo_ci_image_*` and `forgejo_ci_guest_identity_*`; the other settings keep their names. Nothing installed
names the collection, so switching an existing installation to these entry points changes nothing on the host.

## CI log relay

The read-only CI log relay moved to the `cookscodeinc.ai.forgejo_ci_logs` role. Remove an installation made by
this role's former `ci_log_relay` entry point with that role (`forgejo_ci_logs_state: absent`, using the same unit
name and directories), or take it over in place with it.

## Local static previews (optional)

The publisher reads the exact current release revision's successful
`pages.yml` push artifact from Forgejo, validates and extracts it, and
serves it at `http://<alias>.localhost:4000/`. It does not publish to
GitHub or expose an external interface. Only explicitly configured
repositories are served; confidential builds must not be included.

| Variable | Type | Description / Choices | Default |
| --- | --- | --- | --- |
| `forgejo_pages_enabled` | bool | Enable the local publisher. | `false` |
| `forgejo_pages_port` | int | Loopback preview port. | `4000` |
| `forgejo_pages_username` | str | Dedicated read-only Forgejo account. | `"forgejo-pages"` |
| `forgejo_pages_email` | str | Dedicated local preview identity email. | `"forgejo-pages@localhost.invalid"` |
| `forgejo_pages_sites` | list | Approved repository and alias pairs, optional protected branch (main, master or develop). | `[]` |
| `forgejo_pages_prune_stale` | bool | Remove the published state (symlink, version directories) of sites no longer listed, for example under an old alias after a repository rename. | `true` |
| `forgejo_pages_retired_aliases` | list | Host names `pages_accept` requires to be refused (old aliases). | `[]` |

The workflow uses `pages_upload.py` to upload the completed static site
as the artifact named `pages`. Disabling the publisher stops both
services and retains protected enrollment credentials and published data for reactivation.

Entry points (`tasks_from`): `pages` installs or updates the publisher (needs `forgejo_admin_username` and `forgejo_admin_password` of a Forgejo administrator, used only to enroll and verify the restricted account; the retained credential is reused, never rotated); `pages_accept` runs the publisher once and proves every configured site answers on its own host name and that unconfigured and retired host names get 404; `pages_remove` stops and removes the services. Renaming a listed repository: change `repository` (and the alias) in `forgejo_pages_sites`, run `pages` then `pages_accept`; the old alias is pruned and, when listed in `forgejo_pages_retired_aliases`, proved refused. Until the site list is updated after a rename, the publisher fails on that site on every run and stops refreshing the sites listed after it; already published content keeps being served. The account is restricted to read-only access to the configured repositories.

## Local Flatpak mirror (optional)

A Flatpak repository on this host for the apps built in Forgejo, so computers can add it once and get every new
release with `flatpak update`. A timer reads the newest release (not a draft or pre-release) of each listed
repository with a restricted read-only account, downloads each edition's bundle and its `.sha256` file, checks the
checksum, imports the bundle into that edition's repository (full versions and demo editions are kept apart because
they share an app ID) and signs it and the repository summary with a key made on this host. A read-only server
publishes the repositories with a `.flatpakrepo` file for each and a `.flatpakref` file for each app. Clients:

```bash
flatpak remote-add --user <name> <forgejo_flatpak_repo_url><name>.flatpakrepo
flatpak install --user <name> <app ID>
```

The apps' runtimes (for example GNOME) come from the runtime repository written into each `.flatpakref`
(Flathub by default), which clients normally have already.

| Variable | Type | Description | Default |
| --- | --- | --- | --- |
| `forgejo_flatpak_repo_enabled` | bool | Enable the mirror. | `false` |
| `forgejo_flatpak_repo_bind` | str | Listen address. | `"127.0.0.1"` |
| `forgejo_flatpak_repo_port` | int | Listen port. | `4300` |
| `forgejo_flatpak_repo_allowed_networks` | list | Networks besides localhost that may connect (systemd `IPAddressAllow`). | `[]` |
| `forgejo_flatpak_repo_url` | str | Address clients use, ending in `/`. | `"http://127.0.0.1:4300/"` |
| `forgejo_flatpak_repo_username` | str | Dedicated read-only Forgejo account. | `"forgejo-flatpak"` |
| `forgejo_flatpak_repo_email` | str | Its email. | `"forgejo-flatpak@localhost.invalid"` |
| `forgejo_flatpak_repo_name` | str | Full-version repository and suggested remote name. | `"local"` |
| `forgejo_flatpak_repo_demo_name` | str | Demo-edition repository and suggested remote name. | `"local-demo"` |
| `forgejo_flatpak_repo_title` | str | Title shown by clients. | `"Local Flatpak mirror"` |
| `forgejo_flatpak_repo_key_uid` | str | User ID of the signing key. | `"Local Flatpak mirror <flatpak@localhost.invalid>"` |
| `forgejo_flatpak_repo_runtime_repo` | str | Runtime repository for `.flatpakref` files. | Flathub |
| `forgejo_flatpak_repo_interval` | str | How often to look for new releases. | `"5min"` |
| `forgejo_flatpak_repo_apps` | list | `repository`, `app_id`, `title`, `bundle` and optional `demo_bundle` (release asset names). | `[]` |
| `forgejo_flatpak_repo_remove_data` | bool | With `flatpak_repo_remove`, also remove the repositories, key and password. | `false` |

Entry points (`tasks_from`): `flatpak_repo` installs or updates the mirror (needs `forgejo_admin_username` and
`forgejo_admin_password`, used only to enroll and verify the restricted account; the retained credential and the
signing key are reused); `flatpak_repo_accept` imports new releases once and proves that a throwaway Flatpak
installation can add the mirror (checking the signed summary) and lists every configured app; `flatpak_repo_remove`
stops and removes the services, and with `forgejo_flatpak_repo_remove_data` the published repositories, the signing
key and the password. To replace the key, remove with data and install again; clients then add the remote again.
