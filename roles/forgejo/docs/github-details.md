# GitHub repository details (entry point `github_details`)

Keeps what is otherwise typed by hand on a repository's GitHub pages in Ansible: the description, the website,
the topics, whether it is public or private, which features are shown (issues, discussions, sponsorships, wiki,
projects), the merge settings and the security settings. One place holds every repository, so forty of them are
not set one by one. It is run on demand by one person, as their normal account (never root), with their own `gh auth login`; the token
is read with `gh auth token` and never logged. The role does not install `gh`. Nothing runs on a timer.

```yaml
- hosts: localhost
  connection: local
  tasks:
    - ansible.builtin.include_role:
        name: cookscodeinc.docker.forgejo
        tasks_from: github_details
      vars:
        forgejo_github_details_mode: plan          # or apply
        forgejo_github_details_every:
          has_issues: true
          has_wiki: false
          delete_branch_on_merge: true
          vulnerability_alerts: true
          secret_scanning: true
        forgejo_github_details:
          - name: "example-org/example-app"
            visibility: "public"
            description: "An example application"
            homepage: "https://example.org/example-app"
            topics: ["example", "application"]
            has_discussions: true
          - name: "example-org/example-library"
            description: "An example library"
```

## What can be named

| Detail | Kind |
| :--- | :--- |
| `description`, `homepage` | text |
| `topics` | a list; small letters, digits and hyphens, at most 50 characters each and 20 topics |
| `visibility` | `public` or `private`; changed only as described below |
| `has_issues`, `has_projects`, `has_wiki`, `has_discussions`, `has_sponsorships` | true or false |
| `is_template`, `allow_forking`, `web_commit_signoff_required` | true or false |
| `allow_squash_merge`, `allow_merge_commit`, `allow_rebase_merge`, `allow_auto_merge`, `allow_update_branch`, `delete_branch_on_merge` | true or false |
| `squash_merge_commit_title` | `PR_TITLE` or `COMMIT_OR_PR_TITLE` |
| `squash_merge_commit_message` | `PR_BODY`, `COMMIT_MESSAGES` or `BLANK` |
| `merge_commit_title` | `PR_TITLE` or `MERGE_MESSAGE` |
| `merge_commit_message` | `PR_BODY`, `PR_TITLE` or `BLANK` |
| `vulnerability_alerts`, `automated_security_fixes` | true or false (Dependabot alerts; Dependabot security updates) |
| `secret_scanning`, `secret_scanning_push_protection` | true or false |
| `archived` | true or false; see "Archived" below |

`forgejo_github_details_every` holds what is the same in every listed repository. A repository's own entry adds
to it and wins. What is named nowhere is left as GitHub has it.

## Public or private

`visibility` is shown in every plan when it differs. `apply` changes it only in a direction that
`forgejo_github_details_visibility_changes` names: `to_public`, `to_private`, both or neither. With the default,
an empty list, the line is printed with `"skipped"` and nothing is changed, so a mistake in the values can never
make a repository public. A repository's visibility is changed last, after its other details. Making a
repository private removes its stars and watchers on GitHub; making it public shows its whole history.

## Archived

`archived: true` archives a repository on GitHub: it stays where it is with its whole history, its issues and
its pull requests, and becomes read-only (no pushes, no new issues or pull requests, and GitHub refuses most
changes to its settings). Nothing is deleted. `archived: false` brings it back, so the step is reversible. This
entry point never deletes a repository.

Because GitHub refuses changes to an archived repository, the order is fixed for each repository: `archived:
false` is made first and alone, before its other changes; `archived: true` is made last and alone, after all of
them (after the visibility too). While a repository is archived on GitHub and the settings do not set `archived:
false`, every other difference of it is printed with `"skipped": "archived"` and is not made; that is not a
failure.

## Plan and apply

`plan` (the default) prints one line per difference and changes nothing:

```json
{"action": "set_details", "repository": "example-org/example-app", "changes": {"description": {"from": "", "to": "An example application"}}}
{"action": "set_topics", "repository": "example-org/example-app", "from": [], "to": ["application", "example"]}
{"action": "unnamed", "repository": "example-org/example-app", "detail": "has_projects", "github": true}
{"action": "unnamed", "repository": "example-org/example-app", "detail": "allow_auto_merge", "github": false}
{"action": "unnamed", "repository": "example-org/example-app", "detail": "merge_commit_title", "github": "MERGE_MESSAGE"}
{"action": "unnamed", "repository": "example-org/example-app", "detail": "has_sponsorships", "github": false}
{"action": "unnamed", "repository": "example-org/example-app", "detail": "archived", "github": false}
{"action": "unnamed", "repository": "example-org/example-library", "detail": "topics", "github": ["library"]}
{"action": "unnamed", "repository": "example-org/example-library", "detail": "visibility", "github": "private"}
{"action": "done", "applied": false, "failures": 0}
```

(The example is shortened: a real plan prints one `unnamed` line for each detail that is not named. A
repository with no line of its own prints `{"action": "ok", ...}`.)

`unnamed` is every detail of the table above that GitHub holds and the settings do not name, one line per detail
with GitHub's value in `github`, always in the same order: the texts, the switches, the choices for merge
messages, then `topics`, `visibility`, `has_sponsorships`, the security settings and `archived`. A text or a topic list is printed only when it is not empty; a
switch or a choice is printed also when it is `false`. These lines are what a person copies into
`forgejo_github_details` (or, when all repositories agree, into `forgejo_github_details_every`), so that a
repository that is made again gets everything back. When every detail is named, no `unnamed` line is left. An
unnamed detail is never changed, and one that GitHub does not show (for example a security setting the account
may not read) is left out without an error; the same detail, once named, is an error when it cannot be read.

`apply` appends what each change replaces to `forgejo_github_details_backup_file` and then makes it.

## When nothing is done

The run changes nothing and fails when the settings name something this entry point does not set (for example
the name, the owner or the default branch), give the wrong kind of value, name a repository twice or
not as `owner/name`, or name a topic GitHub would refuse. A repository that cannot be read is reported as an
error; the others go on, and the run fails at its end.

## What it does not do

It never changes a repository's name, owner, default branch, branches, teams or secrets, and never creates or
deletes a repository. Two things have no interface and stay set by hand: the picture shown when a
repository is shared, and which of releases, packages and deployments its front page shows.
