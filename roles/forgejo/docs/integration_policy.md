# Branch protection (entry point `integration_policy`)

The owner-run `integration_policy` entry creates missing exact protection rules on the listed private repositories
(`forgejo_integration_repositories`) and refuses incompatible existing or wildcard rules. It needs
`forgejo_agent_access_approved`, `forgejo_integration_approved`, and the owner administrator's sign-in.

- **main** and **develop** require pull requests, current base revisions and both `local-quality` and `local-cla`
  checks. Rules apply to administrators and prohibit direct pushes.
- **cla-signatures** accepts writes only from the repository's `signature_writer`, without PR or CI requirements.
- **Only the coordinator may merge** is a setting: name a `coordinator` on a repository and only that account may
  merge into main and develop. cookscodeinc.ai's strict merge (`forgejo_strict_merge`, off by default) names it.
  Without a coordinator, any writer merges once the checks pass.

Each listed account must already exist, must not be an administrator, and must have write access. The signature
writer, the coordinator, the feature writer (`forgejo_agent_username`) and the owner are all different accounts.

```yaml
forgejo_integration_repositories:
  - namespace: "example-org"
    repository: "example-repo"
    signature_writer: "example-signer"
    coordinator: "example-coordinator"  # optional: only this account may merge into main and develop
```

The coordinator, the independent verifier and the automation identity reconciliation are documented with
cookscodeinc.ai's `forgejo_strict_merge` role.
