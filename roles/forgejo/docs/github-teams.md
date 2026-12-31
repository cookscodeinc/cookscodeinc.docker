# GitHub teams (entry point `github_teams`)

Keeps the teams of one GitHub organization in Ansible: which teams exist, who is in each, and which repositories
each one sees, at which level. It is run on demand by one person, as their normal account (never root), with
their own `gh auth login`; the token is read with `gh auth token` and never logged. The role does not install `gh`.
Nothing runs on a timer.

```yaml
- hosts: localhost
  connection: local
  tasks:
    - ansible.builtin.include_role:
        name: cookscodeinc.docker.forgejo
        tasks_from: github_teams
      vars:
        forgejo_github_teams_mode: plan          # or apply
        forgejo_github_teams_organization: example-org
        forgejo_github_teams_never: ["*-archive"]
        forgejo_github_teams_paid_repositories:
          - name: example-paid
            teams: ["Customers example-paid"]
        forgejo_github_teams_paid_allowed: ["Maintainers"]
        forgejo_github_teams:
          - name: "Maintainers"
            maintainers: ["example-owner"]
            repositories:
              - {name: "example-app", permission: "admin"}
              - {name: "example-paid", permission: "admin"}
          - name: "Customers"
            privacy: "closed"
          - name: "Customers example-paid"
            description: "Holders of a commercial licence for example-paid"
            privacy: "closed"
            parent: "Customers"
            members:
              - "example-customer"
              - {login: "example-reviewer", until: "2030-12-31"}
            repositories:
              - {name: "example-paid", permission: "pull"}
```

Adding a person to a team is one login in `members` and one apply. Taking a person out is deleting the login
and one apply with `forgejo_github_teams_prune: true`.

## Settings

| Variable | Default | What it is |
| --- | --- | --- |
| `forgejo_github_teams_mode` | `"plan"` | `plan` changes nothing; `apply` makes the plan. |
| `forgejo_github_teams_organization` | `""` | The GitHub organization. |
| `forgejo_github_teams_base_permission` | `"none"` | The widest base permission the organization may have: `none`, `read`, `write` or `admin`. |
| `forgejo_github_teams` | `[]` | The teams, see below. |
| `forgejo_github_teams_never` | `[]` | Repository name patterns (`*`, `?`) that may never be given to any team. |
| `forgejo_github_teams_paid_repositories` | `[]` | Entries `{name, teams}`: a repository that may be given only to the teams named for it. |
| `forgejo_github_teams_paid_allowed` | `[]` | Team names that may be given every repository of the list above. |
| `forgejo_github_teams_outside_collaborators` | `"report"` | `report` lists people who were added to a repository directly; `forbid` fails the run while one exists. |
| `forgejo_github_teams_prune` | `false` | Only when true does apply make the removals of the plan. |
| `forgejo_github_teams_backup_dir` | `~/.local/state/github-teams` | Private folder (0700) for what apply replaces. |
| `forgejo_github_teams_backup_file` | `backup-<time>.jsonl` in that folder | Backup file of this run. |

A team entry:

| Key | What it is |
| --- | --- |
| `name` | The team's name on GitHub. Teams are matched by name. |
| `description`, `privacy` | Optional. `privacy` is `closed` (visible to members of the organization) or `secret`. A key left out is never changed. |
| `parent` | Optional: the name of another team of the list. GitHub gives a child team everything its parent may see, so a parent that only groups teams is given no repository. A team with a parent or a child cannot be `secret`. |
| `members`, `maintainers` | GitHub logins, or `{login, until}`. |
| `repositories` | Entries `{name, permission}` and optionally `until`; `permission` is `pull`, `triage`, `push`, `maintain` or `admin`. The name is the repository's name inside the organization. |
| `until` | Optional date, written `"YYYY-MM-DD"`. After that day the entry counts as absent: the plan shows its removal. |

A repository that is not named for a team is not given to that team.

## What plan and apply do

Both read the organization (its base permission, teams, members, repository access, outside collaborators and
invitations) and print one JSON line per difference.

- **Additions**, made by apply: `create_team`, `update_team` (description, privacy, a parent for a team that has
  none), `add_member`, `change_role`, `give_repository`, `change_permission`.
- **Removals**, printed with `"removal": true` and made by apply only with `forgejo_github_teams_prune: true`:
  `remove_member`, `remove_repository`, `delete_team` (a team on GitHub that the settings do not name) and
  `change_parent` (moving a team away from the parent it has). Without prune each is printed with
  `"skipped": "prune is off"`.
- **Reported only**, never changed: `unknown_login` (a login that is not a member of the organization: nobody is
  invited, invite the person yourself first), `unnamed_member` (a member no team names), `outside_collaborator`,
  `invitation` (pending or failed; the address is not printed), `owner_not_in_team` and `unnamed_owner`, and `ok`
  for a team without a difference.

Before a change that replaces something (an update, a change of role or level, every removal) the old value is
appended to the backup file. A second apply with the same settings changes nothing.

It never deletes a repository, never changes a repository's visibility, never invites a person to the
organization, and never adds an owner of the organization to a team, removes one or changes an owner's role.

## Rules that stop the run before any change

- The organization's base permission is wider than `forgejo_github_teams_base_permission`.
- A repository that matches `forgejo_github_teams_never` is given to a team.
- A repository of `forgejo_github_teams_paid_repositories` reaches a team, directly or through its parent, that is
  neither named for it nor in `forgejo_github_teams_paid_allowed`.
- A named repository does not exist in the organization.
- `forgejo_github_teams_outside_collaborators` is `forbid` and the organization has an outside collaborator.
- A team that the settings do not name is the parent of a named team on GitHub (deleting it would delete both).
- The settings contradict themselves: a team named twice, an unknown parent, a wrong privacy or permission.

Each is printed as `{"action": "refuse", "reason": ...}` and the play fails.

## Role states

This entry point is not part of installing Forgejo. The role's `absent` and `teardown` states do not touch
GitHub: teams, members and repository access stay as they are.

## Testing

`tests/test_github_teams.py` runs the program against a made-up organization, without a network. The calls to
GitHub's REST API (organization, teams, team members, team repositories, members, outside collaborators,
invitations) are written from GitHub's documentation, among them that a parent team's member list includes the
members of its child teams and that a child team shows its parent's repositories.
