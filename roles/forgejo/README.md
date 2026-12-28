# Forgejo

Private, local-first Git collaboration using a rootless Docker Compose image and
SQLite. The initial deployment binds HTTP and SSH only to loopback, denies
anonymous viewing and registration, and forces private repositories. The
application owns generated settings and persistent keys in its data volume;
Ansible enforces the declared settings through the Compose environment.

## Guides

Start with the architecture page; it maps every part of the Forgejo package and the line between this collection
and `cookscodeinc.ai`.

| Guide | What it covers |
| --- | --- |
| [Architecture](docs/architecture.md) | The parts, where they run, every entry point, the interface `cookscodeinc.ai` uses, conventions |
| [The two addresses](docs/addresses.md) | The address for people and the one for programs, giving Forgejo a name, the way back, sending browsers on |
| [Operations](docs/operations.md) | Running order, services and logs, rules that keep the host healthy, recovery, upgrades |
| [Daily backup](docs/backup.md) | A full backup every day, the proof that it can be restored, and how to restore it, step by step |
| [Distributing packages](docs/packages.md) | Forgejo's registry where it supports the format, an own publisher only where it doesn't, the checklist for each |
| [Flatpak mirror](docs/flatpak-mirror.md) | How a release reaches a computer, clients, adding apps, operating it |
| [File mirror](docs/file-mirror.md), [image mirror](docs/image-mirror.md), [organizations](docs/organizations.md) | Pinned files (ISOs, installers) in the generic package registry; pinned container images in the container registry; organization settings kept in Ansible |
| [Guest relay](docs/guest-relay.md) | Forgejo for guarded guest networks (agent VMs) |
| [Pages](docs/pages.md) | Local static site previews |
| [GitHub sync](docs/github-sync.md) | Publishing to GitHub, contribution sync, making GitHub's repositories match |
| [Branch protection](docs/integration_policy.md), [admin session](docs/admin_session.md), [transport](docs/transport.md) | Server-side building blocks |
| [CI runner](docs/ci_runner.md), [CI images](docs/ci_image.md), [CI guest key](docs/ci_guest_identity.md), [CI read credentials](docs/ci_read_credentials.md), [CI package proxy](docs/ci-package-proxy.md) | CI/CD |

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
| `forgejo_local_url` | str | Address for programs on this host, with a trailing slash. Always the loopback address and `forgejo_http_port`. | `"http://<forgejo_bind_ip>:<forgejo_http_port>/"` |
| `forgejo_external_url` | str | Address for people, with a trailing slash: Forgejo's own address (`ROOT_URL`). `forgejo_local_url`, or an https address that a proxy in front serves. | `forgejo_local_url` |
| `forgejo_hostname` | str | Host name in `forgejo_external_url` (Forgejo's `DOMAIN`). | from `forgejo_external_url` |
| `forgejo_ssh_hostname` | str | Host shown in SSH clone addresses. SSH is published on `forgejo_bind_ip` only. | `forgejo_bind_ip` |
| `forgejo_noreply_address` | str | Domain of the addresses Forgejo writes into commits for people who hide their e-mail address. | `"noreply.<forgejo_hostname>"` |
| `forgejo_cookie_secure` | bool | Mark Forgejo's cookies `Secure`. Needs an https `forgejo_external_url`. | true when it is https |
| `forgejo_send_browsers_on` | bool | Send browsers that open `forgejo_local_url` on to the same page at `forgejo_external_url`. | `false` |
| `forgejo_http_port` | int | Host HTTP port. | `3300` |
| `forgejo_ssh_port` | int | Host SSH port. | `2322` |
| `forgejo_actions_enabled` | bool | Native Forgejo Actions (CI); `false` disables CI. | `true` |
| `forgejo_teardown_confirm` | bool | Required for destructive teardown. | `false` |
| `forgejo_restore_database` | bool | Going back to an older `forgejo_image`: put back the database copy made before that version was replaced. | `false` |
| `forgejo_upgrade_rehearsal` | bool | Let a newer version migrate a second copy of the database before it starts on the live one. | `true` |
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

Another `forgejo_image` version is a version change: the role keeps a checked copy of the database first, see
[Upgrading Forgejo](docs/operations.md#upgrading-forgejo).

`absent` preserves the named volume. `teardown` explicitly destroys managed data;
back up and verify restoration before using it ([daily backup](docs/backup.md)). No existing GitHub remote is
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
and a list of private repositories with a preexisting non-administrator
`signature_writer` and, optionally, a `coordinator` (set by the strict merge), each distinct from the feature
writer and owner. It creates only
missing exact main, develop and cla-signatures rules, and refuses conflicting
existing or wildcard rules. Main/develop require local-quality and local-cla
checks, reject direct pushes and outdated PRs, apply rules to administrators, and,
when a coordinator is named, restrict merges to it (otherwise any writer merges once the checks pass). The client also requires each
status to come from the exact trusted verifier identity and bind the reviewed
base SHA, not just a matching status name.
The signature branch allows only the designated signing identity to push.
The separate authority design passed native pinned-version fixture testing.
This entry does not provision a signer or runner, or post status checks.

A separately scoped CI/CLA execution and status publishing design is required
before enabling integration on a production repository. Never manufacture
successful checks or substitute GitHub check results. Local checks must cover
the exact head and reviewed base. GitHub remains owner-published.

The coordinator, the independent verifier and the automation identity reconciliation (strict merge) are
cookscodeinc.ai's `forgejo_strict_merge` role, off by default. It installs this role's client with the `client`
entry point and, when turned on, names the coordinator in the `integration_policy` repositories.

## Integration operations and acceptance

The [branch protection guide](docs/integration_policy.md) and cookscodeinc.ai's strict merge guide document account
separation, approval inputs, exact receipt and evidence contracts, protected
branch rules, CLA verification, coordinator usage, and failure recovery.

The strict merge's validation record (native fixture acceptance, per-receipt production activation gates and
initial production results) moved with it to cookscodeinc.ai. The role does not yet provide a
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

## CI guests that are not there yet

`tasks_from: ci_guest_identity/pass_over` ends the play for a guest whose host key is not pinned (its VM is not
created yet). `tasks_from: ci_runner/guest_checks`, with the runner state, does the same, takes only the registrations
of such a guest out for `absent` and `teardown`, and refuses a runner name that another guest of
`forgejo_ci_runner_guest_group` lists.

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
| `forgejo_pages_apps` | list | Application previews on a loopback port, forwarded under their own host name: `{alias, port}`. | `[]` |
| `forgejo_pages_prune_stale` | bool | Remove the published state (symlink, version directories) of sites no longer listed, for example under an old alias after a repository rename. | `true` |
| `forgejo_pages_retired_aliases` | list | Host names `pages_accept` requires to be refused (old aliases). | `[]` |

The workflow uses `pages_upload.py` to upload the completed static site
as the artifact named `pages`. Disabling the publisher stops both
services and retains protected enrollment credentials and published data for reactivation.

Entry points (`tasks_from`): `pages` installs or updates the publisher (needs `forgejo_admin_username` and `forgejo_admin_password` of a Forgejo administrator, used only to enroll and verify the restricted account; the retained credential is reused, never rotated); `pages_accept` runs the publisher once and proves every configured site answers on its own host name and that unconfigured and retired host names get 404; `pages_remove` stops and removes the services. Renaming a listed repository: change `repository` (and the alias) in `forgejo_pages_sites`, run `pages` then `pages_accept`; the old alias is pruned and, when listed in `forgejo_pages_retired_aliases`, proved refused. Until the site list is updated after a rename, the publisher fails on that site on every run, names it in its journal and still refreshes the other sites; already published content keeps being served. The account is restricted to read-only access to the configured repositories.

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

## On-demand GitHub publishing, rules and repositories (optional)

Three entry points, run as the person's normal account (never root) with that person's own `gh auth login`.
Nothing runs on a timer. `github_publish` asks for the Forgejo password only when a token is issued or revoked.

```yaml
- hosts: localhost
  connection: local
  tasks:
    - ansible.builtin.include_role:
        name: cookscodeinc.docker.forgejo
        tasks_from: github_publish   # or github_rules, github_repos
      vars:
        forgejo_github_publish_forgejo_user: owner
        forgejo_github_publish_repositories: ["owner/example-app"]
        forgejo_github_publish_acceptance_repository: owner/example-app
```

| Variable | Default | What it is |
| --- | --- | --- |
| `forgejo_github_publish_state` | `"present"` | Entry point github_publish: present, rotate (a new token) or absent. |
| `forgejo_github_publish_forgejo_url` | `"{{ forgejo_local_url \| regex_replace('/$', '') }}"` | Forgejo's address, without a trailing slash. |
| `forgejo_github_publish_forgejo_user` | `""` | The Forgejo account that owns the dedicated token. |
| `forgejo_github_publish_token_name` | `"github-publish"` | Name of the dedicated token. |
| `forgejo_github_publish_token_scopes` | `["write:repository", "write:issue", "read:user"]` | Scopes of the dedicated token. |
| `forgejo_github_publish_acceptance_repository` | `""` | OWNER/REPO of the dry run that proves the setup. |
| `forgejo_github_publish_repositories` | `[]` | Every OWNER/REPO that may be published. |
| `forgejo_github_publish_home` | `"{{ ansible_facts['user_dir'] }}"` | Home folder of the person who publishes. |
| `forgejo_github_publish_config_dir` | `"{{ forgejo_github_publish_home }}/.config/github-publish"` | Private configuration folder. |
| `forgejo_github_publish_token_file` | `"{{ forgejo_github_publish_config_dir }}/forgejo-token"` | File that holds the token (0600). |
| `forgejo_github_publish_cache_dir` | `"{{ forgejo_github_publish_home }}/.cache/github-publish"` | Cache of the program. |
| `forgejo_github_publish_share_dir` | `"{{ forgejo_github_publish_home }}/.local/share/github-publish"` | Folder the program is installed in. |
| `forgejo_github_publish_command` | `"{{ forgejo_github_publish_home }}/.local/bin/github-publish"` | The installed command. |
| `forgejo_github_publish_api` | `"{{ forgejo_github_publish_forgejo_url }}/api/v1"` | Forgejo's API address. |
| `forgejo_github_rules_mode` | `"plan"` | Entry point github_rules: plan (changes nothing) or apply. |
| `forgejo_github_rules_repositories` | `[]` | Every OWNER/REPO the rules are for (private ones are skipped). |
| `forgejo_github_rules_exceptions` | `[]` | OWNER/REPO left alone. |
| `forgejo_github_rules_branches` | `[]` | Branch names the rules protect. |
| `forgejo_github_rules_ruleset` | `{}` | The GitHub ruleset every public repository gets. |
| `forgejo_github_rules_backup_dir` | `"{{ ansible_facts['user_dir'] }}/.local/state/github-rules"` | Private folder for what apply replaces. |
| `forgejo_github_rules_backup_file` | `"{{ forgejo_github_rules_backup_dir }}/backup-{{ ansible_facts['date_time']['iso8601_basic_short'] }}.jsonl"` | Backup file of this run. |
| `forgejo_github_repos_mode` | `"plan"` | Entry point github_repos: plan (changes nothing) or apply. |
| `forgejo_github_repos_list` | `[]` | The Forgejo repository list (namespace, repository, previous_names, previous_owner). |
| `forgejo_github_repos_only` | `[]` | OWNER/REPO that are published to GitHub; only these are acted on. |
| `forgejo_github_repos_create_private` | `true` | Create a repository GitHub does not have as private. |
| `forgejo_github_repos_public` | `[]` | OWNER/REPO that are public on GitHub. |
| `forgejo_github_repos_program` | `"{{ role_path }}/files/github_repos.py"` | The program. |

## Organization settings (optional)

Settings of existing organizations kept in Ansible, so a rebuilt Forgejo or another engineer's copy gets the same
ones. Each entry of `forgejo_organizations` names an organization and the settings to keep (`visibility`:
`public`, `limited` or `private`; `full_name`; `description`; `website`); keys left out are not touched.
Organizations are never created, renamed or deleted here. Entry point (`tasks_from`): `organizations` (needs
`forgejo_admin_username` and `forgejo_admin_password`). The whole server still requires a sign-in to view
(`REQUIRE_SIGNIN_VIEW`), so `public` means visible to every signed-in account, not anonymous.
Guide: [docs/organizations.md](docs/organizations.md).

| Variable | Type | Description | Default |
| --- | --- | --- | --- |
| `forgejo_organizations` | list | `name` and any of `visibility`, `full_name`, `description`, `website`. | `[]` |

## File mirror (optional)

Pinned files, such as installer ISOs, kept in Forgejo's generic package registry so every later download is fast,
local and repeatable. Each entry is taken from its `url` (a plain download) or its `source` (a file on this host,
for downloads a person has to make by hand), checked against its pinned SHA-256, uploaded when the registry lacks
it, and read back. A stored version is never overwritten: a new file means a new version. Hosts download with a
restricted read-only account whose password is kept in a root-only file on this host. Entry point (`tasks_from`):
`file_mirror` (needs `forgejo_admin_username` and `forgejo_admin_password`). Guide and runbook:
[docs/file-mirror.md](docs/file-mirror.md).

| Variable | Type | Description | Default |
| --- | --- | --- | --- |
| `forgejo_file_mirrors` | list | `owner`, `package`, `version`, `file`, `sha256` and one of `url` or `source`. | `[]` |
| `forgejo_file_mirror_username` | str | Restricted read-only account for downloads. | `"forgejo-mirror"` |
| `forgejo_file_mirror_email` | str | Its email. | `"forgejo-mirror@localhost.invalid"` |
| `forgejo_file_mirror_team` | str | Team in each owner organization giving the reader read access to packages. | `"mirror-readers"` |
| `forgejo_file_mirror_credential` | str | Root-only file (0600) with the reader's password. | `"/etc/cookscodeinc-forgejo-mirror/password"` |
| `forgejo_file_mirror_work_dir` | str | Where URL downloads wait until uploaded (removed afterwards). | `"/var/tmp/cookscodeinc-forgejo-mirror"` |
| `forgejo_file_mirror_timeout` | int | Seconds allowed for one download or upload. | `7200` |

## Image mirror (optional)

Pinned container images, such as the base images a build starts from, kept in Forgejo's container registry so
builds and hosts take them from this host and get exactly the image that was pinned. Each entry is copied from its
`source` by its pinned `digest` with skopeo when the registry lacks the tag, and read back. A stored tag is never
overwritten: a new image means a new tag. The reader account, its credential, the work folder and the time allowed
are the file mirror's settings above. Entry point (`tasks_from`): `image_mirror` (needs `forgejo_admin_username` and
`forgejo_admin_password`; installs `skopeo`). Guide: [docs/image-mirror.md](docs/image-mirror.md).

| Variable | Type | Description | Default |
| --- | --- | --- | --- |
| `forgejo_image_mirrors` | list | `owner`, `name`, `tag`, `source` (registry/path, no tag) and `digest` (`sha256:...`); or `build` (`repository`, `commit`) instead of the last two. | `[]` |
| `forgejo_image_mirror_skopeo` | str | The skopeo program. | `"/usr/bin/skopeo"` |
| `forgejo_image_mirror_free_path` | str | Folder on the disk that holds Forgejo's data, checked for free space before a copy. | `"/var/lib/docker"` |
| `forgejo_image_mirror_min_free_gib` | int | Free space in GiB required there before an image is copied (0: no check). | `20` |

## Package readers (optional)

A restricted read-only account per client of the registry (a guest behind a guest relay, another machine), so a
client pulls mirrored images and files with a sign-in of its own that can be withdrawn without touching any other
client. Each account is a member of the read-only packages team (`forgejo_file_mirror_team`) in exactly the listed
owner organizations. Entry point (`tasks_from`): `package_reader` (needs `forgejo_admin_username` and
`forgejo_admin_password`). Guide: [docs/package-reader.md](docs/package-reader.md).

| Variable | Type | Description | Default |
| --- | --- | --- | --- |
| `forgejo_package_readers` | list | `name`, `owners` (organizations) and optionally `repositories` (`OWNER/NAME`) and `state` (`present`, `absent`). | `[]` |
| `forgejo_package_reader_prefix` | str | Start of each account name. | `"pkg-"` |
| `forgejo_package_reader_email_domain` | str | Domain of the accounts' email addresses. | `"localhost.invalid"` |
| `forgejo_package_reader_credential_dir` | str | Root-only folder holding `<name>/password`. | `"/etc/cookscodeinc-forgejo-package-readers"` |

## Daily backup (optional)

A full backup of Forgejo every day, made by a systemd timer: the data volume, the deployment folder and the settings of
the role's parts on the host, in one dated folder that is complete by itself. Unchanged files are shared between the
days (hard links). The shared helper `cookscodeinc.utils.container_app_backup` does the work. Forgejo is stopped only
for the second of two copies, which copies what changed since the first one, and is started again whatever happens. A
run refuses to start when the backup disk is not mounted or would get too full. Entry points (`tasks_from`): `backup`
installs or removes the timer; `backup_accept` makes a backup now, restores it into a stand-in folder and proves that
the Forgejo version that runs opens it, with every repository, attachment, LFS file and package file. Off unless
`forgejo_backup_state` is `present`.

**How to restore:** step by step in [docs/backup.md](docs/backup.md#how-to-restore), also
[after an upgrade that went wrong](docs/backup.md#after-an-upgrade-that-went-wrong).

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| `forgejo_backup_state` | str | `present`, `absent` or `teardown`. The backups themselves are never deleted by the role. | `"absent"` |
| `forgejo_backup_dir` | path | Folder that holds the backups (root only). | `"/var/backups/cookscodeinc-forgejo"` |
| `forgejo_backup_mount_point` | str | Mount point of the backup disk; a run refuses while nothing is mounted there. Empty: no check. | `""` |
| `forgejo_backup_time` | str | Time of day of the run, `HH:MM`, by the host's own clock and time zone. | `"04:30"` |
| `forgejo_backup_keep_days` | int | Days a backup is kept; the three newest always stay. | `14` |
| `forgejo_backup_min_free_gib` | int | GiB that must stay free on the backup disk after a run. | `20` |
| `forgejo_backup_longest_stop_minutes` | int | Longest time a backup may keep Forgejo stopped. After it the copy is ended, Forgejo is started and the run fails. | `30` |
| `forgejo_backup_accepted_links` | list | Links that lead to a place outside the backup and that you accept as a gap: full paths on the host, exactly as a run prints them, no patterns. Any other makes the proof fail. | `[]` |

## Guest relay (optional)

Forgejo for guarded guest networks: a relay on each network's bridge that reaches only Forgejo's loopback front,
and two tagged rules in the network's guard. Entry point (`tasks_from`): `guest_relay`. Guide:
[docs/guest-relay.md](docs/guest-relay.md).

| Variable | Type | Description | Default |
| :--- | :--- | :--- | :--- |
| `forgejo_guest_relay_state` | str | `present` or `absent`. | `"present"` |
| `forgejo_guest_relays` | list | `name`, `bridge`, `guard_table`, `listen_address`, `client` (/32) and `port`. | `[]` |
| `forgejo_guest_relay_upstream` | str | Forgejo's loopback front, or the SSH of another guest (its address, port 22). | `forgejo_bind_ip:forgejo_http_port` |
| `forgejo_guest_relay_upstream_container` | str | The Docker container that publishes the upstream's port itself. | `""` |
