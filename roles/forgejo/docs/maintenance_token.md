# forgejo role: maintenance_token entry point

A short-lived Forgejo token for maintenance work by the machine's owner (for example a one-time tool that must
write to every repository), issued by Ansible instead of by hand. The value is written to one file that only its
owner can read; it is never logged or committed.

Run it on the host that runs Forgejo. The token belongs to the dedicated administrator account of the
`forgejo_admin_session` session (fresh password per run, never stored, closed at the end even after a failure).

## Lifecycle

- `present`: revokes every token of that account whose name starts with `forgejo_maintenance_token_name`, issues
  one new token `<name>-<unix time>` with the scopes `forgejo_maintenance_token_scopes`, and writes its value and a
  newline to `forgejo_maintenance_token_file` (owner `forgejo_maintenance_token_owner`, that user's own group, mode 0600; the folder is
  created with mode 0700 when it is missing). Every run makes a fresh token, so the file always holds a working one.
  The run then checks that exactly one such token exists.
- `absent` (the default): revokes those tokens, removes the file and checks that no such token is left.
- `teardown`: `absent`, then deletes the Ansible administrator account.

Run `absent` as soon as the maintenance work is done. Another entry point's `teardown` deletes the same
administrator account and with it this token.

## Example

```yaml
forgejo_maintenance_token_state: "present"
forgejo_maintenance_token_url: "http://127.0.0.1:3000"
forgejo_maintenance_token_cli: ["docker", "exec", "forgejo", "forgejo", "--config", "/data/gitea/conf/app.ini"]
forgejo_maintenance_token_admin_user: "ansible-admin"
forgejo_maintenance_token_admin_email: "ansible-admin@example.invalid"
forgejo_maintenance_token_file: "/var/lib/example-app/token"
forgejo_maintenance_token_owner: "owner"
```

`forgejo_maintenance_token_cli_options` (default `[]`): options placed after each `admin user <command>` of that CLI
(`--work-path`, `--config`).

Every option is in `meta/argument_specs.yml`.
