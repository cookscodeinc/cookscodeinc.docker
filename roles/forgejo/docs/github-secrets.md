# GitHub Actions secrets (entry point `github_secrets`)

Sets the Actions secrets of GitHub repositories from variables the caller already holds, for example in an
Ansible vault, so that no secret is gathered and typed in by hand a second time. For a secret the settings hold
names only: the name of each secret and the name of the variable its value comes from. It also keeps the Actions
variables of those repositories, which are not secret (see "Variables"). It is run on demand by one person, as
their normal account (never root), with their own `gh auth login`; the token is read with `gh auth token` and
never logged. The role does not install `gh`. Nothing runs on a timer.

```yaml
- hosts: localhost
  connection: local
  tasks:
    - ansible.builtin.include_role:
        name: cookscodeinc.docker.forgejo
        tasks_from: github_secrets
      vars:
        forgejo_github_secrets_mode: plan          # or apply
        forgejo_github_secrets:
          - name: "example-org/example-app"
            secrets:
              - {name: "EXAMPLE_API_KEY", value_from: "vault_example_api_key"}
              - {name: "EXAMPLE_DEPLOY_TOKEN", value_from: "vault_example_deploy_token"}
            variables:
              - {name: "EXAMPLE_FLAG", value: "true"}
```

`value_from` is the name of a variable of the play (`vault_example_api_key` above). The value itself is written
nowhere in the settings.

## Variables

An Actions variable is a named value a workflow reads as `vars.NAME`. It is not secret: GitHub shows it, and so
do the settings and the plan. A repository's entry names them under `variables`, each with `name` and `value` (a
text, so `"true"` in quotes), beside `secrets` or without it; an entry names at least one of the two. The
variables of a repository are read only when its entry has `variables`. No fingerprint is kept for a variable,
because its value can be read and compared.

## Where a value goes

- The role writes the values of the named variables into one file in a private working directory of the run
  (`no_log`, mode 0600) and removes the directory when the run ends, also after a failure.
- The program gives each value to `gh secret set NAME --repo owner/name` on standard input. The encryption for
  GitHub is done by `gh`; the value is in no argument and in no line the program prints.
- GitHub never shows a stored secret, so a changed value cannot be seen there. After each secret it sets, the
  program keeps a fingerprint of the value (a salted SHA-256, never the value) in
  `forgejo_github_secrets_state_file`, a private file of the person who runs it.

## Plan and apply

`plan` (the default) prints one line per secret, with names only, and changes nothing:

```json
{"action": "set_secret", "repository": "example-org/example-app", "secret": "EXAMPLE_API_KEY", "reason": "missing"}
{"action": "ok", "repository": "example-org/example-app", "secret": "EXAMPLE_DEPLOY_TOKEN"}
{"action": "unnamed", "repository": "example-org/example-app", "secret": "OLD_TOKEN"}
{"action": "done", "applied": false, "failures": 0}
```

| `reason` | Meaning |
| :--- | :--- |
| `missing` | GitHub does not have the secret. |
| `changed` | The value's fingerprint differs from the one kept at the last apply. |
| `not recorded` | GitHub has the secret and no fingerprint is kept, for example one typed in by hand earlier. |

`unnamed` is a secret GitHub has and the settings do not name. It is printed and never changed or removed.

`apply` sets every `set_secret` and then records its fingerprint. A secret is never deleted.

After the secrets of a repository comes one line per variable, with its value:

```json
{"action": "set_variable", "repository": "example-org/example-app", "variable": "EXAMPLE_FLAG", "reason": "differs", "from": "false", "to": "true"}
{"action": "set_variable", "repository": "example-org/example-app", "variable": "EXAMPLE_CHANNEL", "reason": "missing", "to": "stable"}
{"action": "ok", "repository": "example-org/example-app", "variable": "EXAMPLE_REGION"}
{"action": "unnamed", "repository": "example-org/example-app", "variable": "OLD_FLAG"}
```

| `reason` | Meaning |
| :--- | :--- |
| `missing` | GitHub does not have the variable; `to` is the value it gets. |
| `differs` | GitHub has it with another value: `from` is GitHub's, `to` the one it gets. |

`unnamed` is a variable GitHub has and the settings do not name. It is printed and never changed or removed.

`apply` creates every missing variable and updates every differing one. A variable is never deleted.

## When nothing is done

The run changes nothing and fails when a secret's or a variable's name is not one GitHub accepts (letters,
digits and underscores, not starting with a digit or with `GITHUB_`), a repository, a secret or a variable is
named twice, a repository is not named as `owner/name` or names neither `secrets` nor `variables`, a named
variable of the play is missing or empty, or the value of an Actions variable is not text. A repository that
cannot be read is reported as an error; the others go on, and the run fails at its end.

## What it does not do

It sets repository secrets and repository variables for Actions only: no organization or environment secrets or
variables, no Dependabot or Codespaces secrets. It never reads a secret's value back, never removes a secret or
a variable and never changes a repository.
