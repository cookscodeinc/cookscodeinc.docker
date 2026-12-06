# CI log relay

Lets the local agent read finished Forgejo Actions job logs, the way `gh run view --log`
works on GitHub, without widening its API access.

## Why it is needed

Forgejo 15 exposes run and task metadata through the API (`/repos/{owner}/{repo}/actions/tasks`)
but has no API endpoint for job logs. Logs are served only by the web route
`/{owner}/{repo}/actions/runs/{run}/jobs/{job}/logs`, which does not accept API tokens.

## Design

```text
agent ── forgejo-log ──► ~/.forgejo-ci-logs.sock (root:<agent> 0660, socket-activated)
                               │ one JSON request: {"repository": "owner/name", "task": N}
                               ▼
         cookscodeinc-forgejo-ci-logs@.service  (ci_log_relay.py, one process per request)
                               │ read-only
                               ▼
         <Forgejo data>/actions_log/<owner>/<repo>/<task%256 hex>/<task>.log[.zst]
```

- **Scope.** Only repositories in `forgejo_agent_repositories` are served: the same list the
  agent may already read through the API. The repository is part of the file path, so a
  request can never reach another repository's logs, and no file outside `actions_log` can be
  named.
- **No following of links.** Every path component is opened with `O_NOFOLLOW` relative to the
  previous directory; symbolic links are refused.
- **Isolation.** No network (`PrivateNetwork=yes`), read-only filesystem, home directories
  hidden, only `CAP_DAC_READ_SEARCH`, 128 MiB memory, 60 s runtime, at most four connections.
- **Output.** The tail of the log, up to `forgejo_ci_log_relay_max_bytes` (default 1 MiB), with
  the total size and a truncation flag. Compressed logs are decompressed with `zstd`.
- **Running jobs.** Forgejo keeps a job's log in its database until the job finishes; the relay
  reports such jobs as not yet available.
- **Audit.** Each request writes one JSON line (repository, task, result, size; never log
  content) to the journal of `cookscodeinc-forgejo-ci-logs@*.service`.

## Usage

```sh
~/.forgejo-agent/forgejo-log cookscodeinc/bin-scripts 435          # one task
~/.forgejo-agent/forgejo-log cookscodeinc/bin-scripts --sha 3514572 # failed jobs of a commit
~/.forgejo-agent/forgejo-log cookscodeinc/bin-scripts --sha 3514572 --all
```

Task numbers come from `/api/v1/repos/{owner}/{repo}/actions/tasks` (`id`).

## Enabling

Run the role's `ci_log_relay` entry point with `forgejo_ci_log_relay_enabled: true`,
`forgejo_ci_log_relay_root` set to the host path of the `actions_log` directory inside
Forgejo's data volume, and the existing `forgejo_agent_host_user`, `forgejo_agent_host_home`
and `forgejo_agent_repositories`. The task refuses a missing or symbolic-link root, verifies
the units with `systemd-analyze verify`, and finishes by checking through the live socket that
an unlisted repository is refused. Setting `forgejo_ci_log_relay_enabled: false` removes
everything it installed; Forgejo and its logs are never touched.

## Residual risks

- Logs contain whatever jobs print. Forgejo masks registered secrets and the automatic job
  token, but a workflow that prints a secret in another form would expose it to the agent.
  Keep CI free of secrets, or run secret-bearing jobs in repositories not on the agent's list.
- Logs larger than 64 MiB after decompression are cut at that point before the tail is taken.
