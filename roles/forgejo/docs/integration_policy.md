# Branch protection (entry point `integration_policy`)

The owner-run `integration_policy` entry creates missing exact protection rules on the listed private repositories
(`forgejo_integration_repositories`) and refuses incompatible existing or wildcard rules. It needs
`forgejo_integration_approved` and the owner administrator's sign-in.

- **main** and **develop** require pull requests, current base revisions and the checks named in
  `forgejo_integration_checks`. Rules apply to administrators and prohibit direct pushes. With an empty list (the
  default) no check is waited for.
- **cla-signatures** accepts writes only from the repository's `signature_writer`, without PR or CI requirements.
- **Only the coordinator may merge** is a setting: name a `coordinator` on a repository and only that account may
  merge into main and develop. Without a coordinator, any writer merges once the checks pass.

Each listed account must already exist, must not be an administrator, and must have write access. The signature
writer, the coordinator and the owner are all different accounts. Name the account that does the everyday work in
`forgejo_integration_writer`, and the entry also refuses it as coordinator or signature writer.

```yaml
forgejo_integration_approved: true
forgejo_integration_checks: ["quality", "cla"]
forgejo_integration_writer: "example-writer"     # optional
forgejo_integration_repositories:
  - namespace: "example-org"
    repository: "example-repo"
    signature_writer: "example-signer"
    coordinator: "example-coordinator"  # optional: only this account may merge into main and develop
```

A check's name is the context its status carries in Forgejo, for example `ci / quality (pull_request)` for the job
`quality` of the workflow `ci`.
