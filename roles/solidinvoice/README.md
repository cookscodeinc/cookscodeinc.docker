# SolidInvoice

Private, offline invoicing acceptance candidate using the official
SolidInvoice 3.1.3 image and a dedicated loopback Nginx ingress. This role
does not create a Stripe account, process payments, send email, issue
invoices, provision a public endpoint, or enable an agent integration.
It is an opt-in candidate, not an accepted production billing deployment.

## Requirements and acceptance

Use Docker Engine 28 or newer, Docker Compose v2 or v5, Python 3, the
`community.docker` collection and the matching Utils collection.
The role does not install system packages. Use the Packages Docker CE
role or an independently reviewed installation.

The official [3.1.3 release](https://github.com/SolidInvoice/SolidInvoice/releases/tag/3.1.3)
resolves to commit `e31ed879865aed3f4d75b9960a5fbae555329d84`.
The image index and amd64 manifest/config digests were independently
checked against the registry. The image does not declare a non-root
user; this candidate explicitly selects numeric UID/GID 1000, a
read-only container root, bounded resources and a private writable data
directory. The exact runtime compatibility of those settings still
requires testing. Do not fall back to root or expose the service if
startup fails.

The bundled executable extracts its application into its user's home
directory. HOME and the configuration directory are both within the
dedicated persistent mount. The setup wizard must be verified to keep
SQLite and all application state in that mount; do not connect an
external database for this offline acceptance. Background messenger
workers are disabled. The application has no published port and is on
an internal network. Only the bounded ingress publishes a loopback
port; it rejects non-local hostnames and MCP/OAuth discovery routes.
Network separation is not a substitute for live denied-access testing.

After a separately approved disposable deployment, open
`http://localhost:8765` on the target host, use synthetic data and verify
the first-run wizard, account authentication, expected SQLite path,
persistent data, restart and backup restoration. The health endpoint
only indicates web server reachability, not completed installation or
database readiness. Do not enter real customer information or payment
credentials. Do not connect financial tools or activate online billing.

The role intentionally uses no automatic restart policy until the
candidate is accepted. Later payment and messaging connectivity must
be designed and approved separately. SolidInvoice owns invoice records;
Stripe is an external processor, not an invoice database.

## Role Variables

| Variable | Type | Default | Description |
| --- | --- | --- | --- |
| `solidinvoice_container_engine` | str | `docker` | Supported engine. |
| `solidinvoice_state` | str | `present` | Prepare, stop or remove configuration. |
| `solidinvoice_debug_mode` | bool | `false` | Non-sensitive diagnostics. |
| `solidinvoice_deployment_approved` | bool | `false` | Explicit offline fixture lifecycle approval. |
| `solidinvoice_base_dir` | path | `/opt/solidinvoice` | Dedicated root-owned path. |
| `solidinvoice_image` | str | See defaults | Exact reviewed image digest. |
| `solidinvoice_ingress_image` | str | See defaults | Reviewed Nginx image digest. |
| `solidinvoice_pull_images` | bool | `false` | Request explicit image pulls. |
| `solidinvoice_external_port` | int | `8765` | Loopback ingress port. |
| `solidinvoice_ingress_extra_networks` | list | `[]` | Networks besides the project's own two that the ingress alone may be in, such as a TLS proxy's. |
| `solidinvoice_server_names` | list | `[]` | Names a TLS proxy passes to the front; the front proxy answers for them and tells the app the request came by https. See below. |
| `solidinvoice_memory_limit` | str | `3g` | Application memory bound. |
| `solidinvoice_cpu_limit` | str | `2.0` | Application CPU bound. |
| `solidinvoice_pids_limit` | int | `256` | Application process bound. |
| `solidinvoice_initialize` | bool | `false` | Opt in to first-run native CLI initialization. |
| `solidinvoice_admin_email` | str | empty | Initial administrator email for a fresh fixture. |
| `solidinvoice_admin_password` | str | empty | Vault-managed 24–128 printable non-whitespace characters. |
| `solidinvoice_onboarding_enabled` | bool | `false` | Opt in to company-only onboarding. |
| `solidinvoice_company_name` | str | empty | Company name, at most 45 characters. |
| `solidinvoice_company_currency` | str | `USD` | Supported three-letter currency code. |

## Automated first-run initialization

Enable initialization explicitly for a reviewed private fixture. The native
3.1.3 console installer uses persistent SQLite, English locale, the loopback
application URL and disabled telemetry. Supply the administrator password
through encrypted Ansible variables; the role sends it through standard input
without placing it in the executable arguments, environment or logs.

The role verifies the application container, mount and internal network
before invoking the installer. The application writes its own database and
encrypted configuration. A persistent exclusive attempt marker prevents
automatic retries after an interrupted or partial installation; do not
delete it or reset data to bypass a failure. The reviewed release can create a build ID and its vault keys on first boot.
Only that exact bootstrap state, without any database or installation attempt,
is treated as fresh. Existing complete persistent installation evidence skips
the native installer. The upstream embedded
console wrapper does not reliably propagate PHP exit status, so a zero
exit code alone is not accepted. Verify actual authenticated login,
restart persistence and backup restoration before operational use.
No customer data, public endpoint or payment integration is enabled.

## Optional company onboarding

For a reviewed initialized private fixture, enable company onboarding and
provide the company name, currency and administrator credentials through
inventory variables and encrypted secret storage. The role submits the native
authenticated first-run forms over loopback. It preserves the application's
session and CSRF checks, skips the optional client and invoice stages, and
requires persistent company membership, name, currency and completion evidence.
It does not write directly to the database. Read-only verification is limited
to the reviewed SQLite schema and rollback journal mode.

Existing matching completed onboarding is a no-op. Conflicting companies,
partial business state, unexpected form or network identities and interrupted
onboarding attempts fail closed. The exclusive attempt marker is deliberately
retained; investigate a partial attempt before retrying. The feature is pinned
to the reviewed 3.1.3 form contract and requires live acceptance on the actual
image before operational use. No customer, invoice, email, payment or public
network integration is provisioned.

## Lifecycle and ownership

Check mode performs read-only path validation. Normal operations
require explicit approval. The role refuses unmarked deployment
directories, unsafe ancestors, symlinks and conflicting Compose
resources. It does not adopt existing unrelated installations. Use a
single authorized lifecycle controller; path and resource checks are
not a concurrency lock against other privileged host administrators.

Both absent and teardown retain all persistent data and the ownership
marker. Teardown removes only the two managed configuration files.
No automated deletion of data or secrets is implemented. Back up and
verify restoration before retiring the instance or changing the image.

Review the exact application and image contract before using the role.
The upstream Compose quick start publishes unrestricted ports and
allows an empty database password; do not use it as a production
security configuration.

## Behind a TLS proxy by name

The role's own front stays on this host's loopback address. To open SolidInvoice by a name, a TLS proxy on the same
host reaches the front over a container network and passes the name on. List the name, and the front proxy answers for
them and tells the app the request came by https:

```yaml
solidinvoice_server_names:
  - "solidinvoice.example.com"
```

The first name also becomes the application's address (`SOLIDINVOICE_APPLICATION_URL`): SolidInvoice answers pages
only for that host and loopback, and "not found" for any other.

### An installation from before

An installation with **no client and no invoice** whose only account is not `solidinvoice_admin_email` (and which
holds no other company) cannot be used with the configured account. The role stops it, moves its data folder and
setup markers, whole, to `replaced-<UTC time>/` inside `solidinvoice_base_dir`, says so, and makes a new one.
Nothing is deleted. The way back, as root in `solidinvoice_base_dir`:

```sh
docker compose -p cookscodeinc-solidinvoice -f compose.yml down
mv data data.new && mv replaced-TIME/data data
mv replaced-TIME/.cookscodeinc-solidinvoice-* .
```

(move `.cookscodeinc-solidinvoice-initialization` and `-onboarding` of the new one away first), then set
`solidinvoice_admin_email` to the old account and run the role again.

An installation with clients or invoices, more accounts or another company is left as it is: the run goes on and
says with which account to sign in. A `-journal` or `-wal` file that a hard stop left is no reason to stop.

When the proxy attaches the ingress container to its network, name that network too, or the next run stops at
onboarding:

```yaml
solidinvoice_ingress_extra_networks:
  - "example_proxy"
```

Empty (the default) changes nothing.

## Example

```yaml
- name: "Prepare SolidInvoice"
  ansible.builtin.include_role:
    name: "cookscodeinc.docker.solidinvoice"
```

Normal operations require explicit approval: set `solidinvoice_deployment_approved` in the inventory first.

The collection ships a play for this role. Run it, and remove the role's work again:

```shell
ansible-playbook cookscodeinc.docker.solidinvoice -K
ansible-playbook cookscodeinc.docker.solidinvoice -K -e "solidinvoice_state=absent"
```
