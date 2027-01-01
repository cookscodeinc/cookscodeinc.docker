# forgejo role: ci_read_credentials entry point

Read-only Forgejo credentials for CI, managed end to end by Ansible: a repository's CI may read the private
repositories listed for it (for example template repositories it checks out), and nothing else. Nothing is set by
hand; no token value is written to disk, logged or committed.

Run it on the host that runs Forgejo. All administrator API calls use a `forgejo_admin_session` session (fresh
password per run, never stored, closed at the end even after a failure).

## What each listed consumer gets

For `{repository: "owner/app", reads: ["owner/template-a", "owner/template-b"]}`:

- a restricted Forgejo account `<prefix>owner-app` (restricted accounts see only what they are given), a read
  collaborator on exactly the listed repositories; any other access is removed;
- one token `read-<unix time>` with scope `read:repository`, limited to the listed repositories, stored as the
  Actions secret `CI_READ_TOKEN` (or the item's `secret`) of `owner/app`. CI uses it for `git` over HTTP like the
  job token, as the password of HTTP basic authentication (any user name, for example `x-access-token`).

## Lifecycle

- `present`: creates or corrects the account and its access, then rotates the token when it is older than
  `forgejo_ci_read_credentials_rotate_days`, missing, duplicated, when the secret is missing, or when
  `forgejo_ci_read_credentials_rotate` is true. Rotation issues the new token, stores it, proves it, and only then
  revokes the old one. Tokens of the account that Ansible did not issue are revoked.
- Proof on every run: a throw-away probe token of the same account, scope and repository limit must read every
  listed repository, be refused on the consumer repository (not listed) and on a write, and be refused once
  revoked. The run then checks that exactly one managed token and the secret exist. Any failure fails the run.
- `absent` (or an item with `state: absent`): issues a proof token, deletes the account (with its tokens and
  collaborations), proves the token is now refused, deletes the secret and checks both are gone.
- `teardown`: `absent`, then deletes the Ansible administrator account.

The account's password is set to a random value for each run (token management needs the account's own sign-in)
and replaced again at the end; it is never stored.

## Example

```yaml
forgejo_ci_read_credentials_url: "http://127.0.0.1:3000"
forgejo_ci_read_credentials_cli: ["docker", "exec", "forgejo", "forgejo", "--config", "/data/gitea/conf/app.ini"]
forgejo_ci_read_credentials_admin_user: "ansible-admin"
forgejo_ci_read_credentials_admin_email: "ansible-admin@example.invalid"
forgejo_ci_read_credentials_list:
  - repository: "example/app"
    reads: ["example/template-a", "example/template-b"]
```

## Role Variables

The settings this page does not name above:

| Variable | Type | Description | Default |
| :--- | :--- | :--- | :--- |
| `forgejo_ci_read_credentials_state` | str | present manages and proves the credentials; absent revokes them; teardown also deletes the Ansible administrator account. Choices: `present`, `absent`, `teardown`. | `present` |
| `forgejo_ci_read_credentials_cli_options` | list | Options placed after each `admin user <command>` of that CLI (--work-path, --config). | `[]` |
| `forgejo_ci_read_credentials_secret` | str | Default Actions secret name (A-Z, 0-9, _; not starting with GITHUB_, GITEA_ or FORGEJO_). | `CI_READ_TOKEN` |
| `forgejo_ci_read_credentials_user_prefix` | str | Prefix of the per-consumer accounts (`<prefix><owner>-<name>`, lower case, at most 40 characters). | `ci-read-` |
| `forgejo_ci_read_credentials_email_domain` | str | E-mail domain of those accounts. | `noreply.localhost` |

Every option is in `meta/argument_specs.yml`.
