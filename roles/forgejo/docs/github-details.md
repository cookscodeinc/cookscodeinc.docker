# GitHub repository details (entry point `github_details`)

Keeps what is otherwise typed by hand on a repository's GitHub page in Ansible: the description, the website, the
topics, which features are shown (issues, discussions, sponsorships, wiki, projects) and the merge settings. It
is run on demand by one person, as their normal account (never root), with their own `gh auth login`; the token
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
        forgejo_github_details:
          - name: "example-org/example-app"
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
| `has_issues`, `has_projects`, `has_wiki`, `has_discussions`, `has_sponsorships` | true or false |
| `allow_squash_merge`, `allow_merge_commit`, `allow_rebase_merge`, `allow_auto_merge`, `delete_branch_on_merge` | true or false |

`forgejo_github_details_every` holds what is the same in every listed repository. A repository's own entry adds
to it and wins. A detail that is named nowhere is left as GitHub has it.

## Plan and apply

`plan` (the default) prints one line per difference and changes nothing:

```json
{"action": "set_details", "repository": "example-org/example-app", "changes": {"description": {"from": "", "to": "An example application"}}}
{"action": "set_topics", "repository": "example-org/example-app", "from": [], "to": ["application", "example"]}
{"action": "ok", "repository": "example-org/example-library"}
{"action": "unnamed", "repository": "example-org/example-library", "detail": "topics", "github": ["library"]}
{"action": "done", "applied": false, "failures": 0}
```

`unnamed` is a description, website or topic list that GitHub has and the settings do not name. It is printed so
it can be written into the settings, and it is never changed.

`apply` appends what each change replaces to `forgejo_github_details_backup_file` and then makes it.

## When nothing is done

The run changes nothing and fails when the settings name a detail this entry point does not set (for example the
visibility, the name or the default branch), give a detail the wrong kind of value, name a repository twice or
not as `owner/name`, or name a topic GitHub would refuse. A repository that cannot be read is reported as an
error; the others go on, and the run fails at its end.

## What it does not do

It never changes a repository's visibility, name, owner, default branch, branches, teams or secrets, and never
archives, creates or deletes a repository. The picture shown when a repository is shared has no interface and
stays a thing set by hand.
