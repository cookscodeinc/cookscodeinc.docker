# forgejo role: admin_session entry point

An administrator session for Ansible on a Forgejo server, with nothing stored anywhere. The caller (for example a
site playbook) opens it at the start of a run and closes it at the end in an `always` block, so also after a
failure. `ci_read_credentials`, `pages` and `flatpak_repo` use it, and a role
of yours can too: hand it the password and never let it open a session itself (see
[architecture.md](architecture.md), "The interface other programs use").

- `present` (open): runs the Forgejo CLI (`forgejo_admin_session_cli`, with `become`; `forgejo_admin_session_cli_options`
  are options placed after each `admin user <command>`, for example `--work-path` and `--config`) to create the dedicated
  administrator account `forgejo_admin_session_user` when it is missing, or to give it a fresh random password.
  The password exists only in memory for this run, as the fact `forgejo_admin_session_password`, and is never
  logged (`no_log`). The run fails unless the session signs in to the API as that administrator.
- `absent` (close): replaces the password with an unknown one and proves the session password is now refused.
- `teardown`: deletes the account instead.

An existing account of that name that is not an administrator is never promoted: creating it fails and the run
stops. Use an account reserved for Ansible, never a person's account.

The CLI receives the password as a command-line argument inside the Forgejo container for a moment; it is a
one-run value, replaced at the end of the same run.

## Example

```yaml
- ansible.builtin.include_role:
    name: "cookscodeinc.docker.forgejo"
    tasks_from: "admin_session"
  vars:
    forgejo_admin_session_url: "http://127.0.0.1:3000"
    forgejo_admin_session_cli: ["docker", "exec", "forgejo", "forgejo", "--config", "/data/gitea/conf/app.ini"]
    forgejo_admin_session_user: "ansible-admin"
    forgejo_admin_session_email: "ansible-admin@example.invalid"
```

Every option is in `meta/argument_specs.yml`.
