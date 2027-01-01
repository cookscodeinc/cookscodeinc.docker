# Stale pull requests on GitHub (entry point `github_pull_requests`)

Closes the pull requests of listed authors that were opened before a stated moment, and removes their branches.
The usual case: a bot's pull requests that were opened against files the repository no longer has, for example
after its history was started again. It is run on demand by one person, as their normal account (never root),
with their own `gh auth login`; the token is read with `gh auth token` and never logged. The role does not
install `gh`. Nothing runs on a timer.

```yaml
- hosts: localhost
  connection: local
  tasks:
    - ansible.builtin.include_role:
        name: cookscodeinc.docker.forgejo
        tasks_from: github_pull_requests
      vars:
        forgejo_github_pull_requests_mode: plan          # or apply
        forgejo_github_pull_requests_organization: example-org
        forgejo_github_pull_requests_repositories: ["example-app", "example-library"]
        forgejo_github_pull_requests_opened_before: "2030-01-31T00:00:00Z"
```

## Which pull requests are stale

A pull request is closed, and its branch removed, only when all of this holds:

- it is open;
- it was opened by one of `forgejo_github_pull_requests_authors` (default: `dependabot[bot]`);
- its branch is in the repository itself, not in a fork, and starts with one of
  `forgejo_github_pull_requests_branch_prefixes` (default: `dependabot/`);
- it was opened before `forgejo_github_pull_requests_opened_before` (UTC, `YYYY-MM-DDTHH:MM:SSZ`).

Every other open pull request is left as it is and printed with `"action": "keep"` and the reason: another
author, a branch in another repository, another branch name, or opened at or after the moment. A pull request a
bot opens after the moment, against the files as they are now, is therefore never touched.

## Plan and apply

`plan` (the default) prints one line per open pull request and changes nothing:

```json
{"action": "close_pull_request", "repository": "example-app", "number": 12, "opened": "2030-01-05T08:00:00Z"}
{"action": "delete_branch", "repository": "example-app", "number": 12, "branch": "dependabot/pip/example-1.2.3", "sha": "..."}
{"action": "keep", "repository": "example-app", "number": 14, "reason": "another author"}
{"action": "done", "applied": false, "failures": 0}
```

`apply` closes each stale pull request and then removes its branch. A branch is removed only after its pull
request was closed; the line of a removed branch holds its last commit (`sha`), so the branch can be made again.
A branch that is already gone is no failure.

## When nothing is done

The run changes nothing and fails when `forgejo_github_pull_requests_opened_before` is empty or not a UTC time in
the form above, when the authors or the branch prefixes are empty, or when a named repository cannot be read.

## What it does not do

It changes no repository, no other branch and no setting, and it never reopens or deletes a pull request.
GitHub keeps the commits of a closed pull request reachable by its number; no program of the role can remove
those.
