# Local Forgejo integration

This guide describes the role's local integration contract. The coordinator
and verifier have passed the native disposable-fixture integration test.
Production activation remains subject to the live evidence and security gates. Do not treat the examples as an activation playbook.

## Authority and trust boundaries

| Identity | Authorized responsibility |
| --- | --- |
| Operator administrator | Approve exact integration policy, existing account reconciliation and privileged activation. |
| Feature writer | Work on authorized private repositories and numbered features; no protected push or merge. |
| Controller | Submit exact approved verification and integration requests through private sockets. |
| Independent quality runner | Execute reviewed quality checks without Forgejo credentials or access to authoritative evidence. |
| Verifier | Validate independently produced evidence and CLA; publish only the two required local statuses. No protected push or merge. |
| Coordinator | Perform an exact authorized server-side PR merge after all checks pass; no protected push. |
| Signature writer | Maintain the dedicated signature branch under the approved CLA policy. |

Controller, verifier and coordinator host identities are distinct.
Verifier and coordinator Forgejo identities are distinct. All service
credentials stay in their own managed private directories. The role uses
loopback-only Forgejo access and never publishes to GitHub. The operator
retains control of upstream publication, releases and privileged changes.

## Standalone role entries

The entries below target an existing running deployment. Use normal Ansible
role invocation with `tasks_from`; never invoke internal scripts directly
with administrator credentials.

| Entry | Purpose | Important inputs |
| --- | --- | --- |
| `initialize` | Bootstrap or verify the designated administrator. | Explicit initialization approval and administrator inputs. |
| `agent_access` | Enroll a scoped non-administrator or verify existing access. | Agent approval, identity, host home and private repository list. |
| `agent_tools` | Refresh tools without rotating credentials. | Existing agent approval, host user and home. |
| `integration_identity` | Reconcile an existing account's approved email association. | Agent and identity approvals, expected account ID, existing and canonical addresses, repository scope. |
| `integration_policy` | Create missing exact branch protection rules. | Agent and integration approvals, repository scope, signature writer and coordinator. |
| `integration_broker` | Install the verifier and coordinator services (exact receipts and/or repository policies). | Broker approval, existing controller account, exact policy and private evidence directory. |

See the [role variable table](../README.md#role-variables) for types and
defaults. Approval flags default to false. Supply administrator secrets
through protected operator-managed Ansible variables, never examples,
command-line arguments, logs or committed files. Standalone entries do not
authorize installation of unrelated software or changes to existing accounts.

## Existing automation identity

Identity reconciliation uses the native authenticated administrator API.
It requires the exact existing restricted non-administrator account ID and
login, an existing verified address, the separately reviewed canonical
address, and the declared private repositories with write access.

The role corroborates each account-scoped email record against an exact
global administrator email search. In the pinned Forgejo version, the
account-scoped endpoint can return zero or empty owner metadata; this alone
does not prove ownership. Conflicting global ownership, incomplete search,
unverified existing canonical addresses, unexpected account properties or
repository permissions cause rejection.

The only requested mutation is the existing user's email field. The role
rechecks the same account, previous verified addresses, canonical verified
association and declared repository permissions. The already reconciled
case is read-only. No user creation, password or token reset, access grant
or signature write is performed by this entry.

The owner-run activation must also verify the original managed credential
is unchanged and usable. This was demonstrated with synthetic credentials
in native fixture testing. A failed postcondition after a mutation is an
uncertain result: inspect actual account state before considering recovery;
do not blindly retry or automatically roll back an identity.

## Protected branches

The policy entry creates missing exact rules and refuses incompatible
existing or wildcard rules. Main and develop require pull requests, current
base revisions and both `local-quality` and `local-cla` checks. Rules apply
to administrators, prohibit direct protected pushes and restrict merge
authority to the approved coordinator. The separate signature branch
permits writes only from the designated signature writer, without imposing
PR or CI requirements that prevent authorized signature storage.

Feature writing and integration remain separate. The low-level PR helper
supports numbered feature-to-develop and develop-to-main transitions.
The receipt-bound broker pilot only accepts feature-to-develop. Main
promotion, multi-contributor verification and release automation are not
accepted end-to-end capabilities of this pilot.

## CLA verification

Use the established versioned CLA standard. The pilot checks:

- The same private repository ID, default branch, PR number, submitting
  account, head and base, and exact live main/develop/signature revisions.
- The immutable `cla/v2/agreement.md` blob on all reviewed revisions.
- The pinned `.github/workflows/cla.yml` blob on base and head and exact
  membership in its reviewed literal automation allowlist.
- Valid `cla/v2/signatures.json` storage on the separate signature branch.
- Exactly one reviewed commit with the approved base as parent, and both
  author and committer associated by Forgejo with the approved local account.

Raw Git name and email strings do not establish identity. An explicit
reviewed mapping to an existing upstream automation account is required.
The verifier independently recomputes returned Git blob IDs. No agreement
or signature is created or changed during verification. The automation
pilot is not a general human-contributor signature verifier: additional
contributions and historical signature cases require further implementation
and acceptance of full contributor coverage.

Preserve historical signatures and immutable agreements. Do not fabricate
assent, broaden the automation allowlist, or replace the established CLA
workflow to clear a failing check. DCO is distinct from CLA.

## Exact integration policy

The private policy supplied through `forgejo_integration_broker_policy`
contains the loopback `port`, distinct `coordinator` and `verifier` objects
(each with `host_user` and `username`), and at least one approval: a
`receipts` list of exact per-PR receipts, a `repositories` list of
once-approved repository policies (see
[Repository policy mode](#repository-policy-mode)), or both. Each receipt
head and each repository must be unique within its list. When a request
matches an exact receipt, the receipt wins.

Each receipt contains the following exact request fields, plus nested
`cla` and `quality` objects:

| Field | Contract |
| --- | --- |
| `repository` | Approved namespace/repository. |
| `number` | Positive integer PR number. |
| `source` | Reviewed numbered feature branch. |
| `target` | Develop for the current broker pilot. |
| `head`, `base` | Full reviewed Git commit IDs (40 lowercase hexadecimal characters). |

The nested `cla` object repeats `repository`, `number`, `head` and
`base`. It also contains `repository_id`, `main`, `signature_head`,
`agreement_blob`, `workflow_blob`, `local_user_id`, `local_login`,
`upstream_login`, `reviewed_email` and the boolean
`automation_mapping_approved`. The CLA workflow blob is distinct from the
quality workflow blob. Exact IDs and mapping must come from independent
review, not from the feature writer's assertions.

The nested `quality` object contains `profile`, `runner`, `tree`,
`workflow_blob`, `required_steps`, `manifest_sha256` and `log_sha256`.
For the collection-specific `collection-reviewed-pr-quality` profile,
replace the singular `workflow_blob` with `workflow_blobs` in both the
receipt and manifest. This is the exact map of seven existing PR quality
workflow paths to Git blob hashes. The verifier requires the complete
fixed workflow set and execution-step set, and checks every workflow at
both head and base. It rejects missing workflows, steps, mismatched blobs,
and mixed singular/map formats. The trusted runner must actually execute
the complete profile; a developer diagnostic run cannot provide a receipt.
The original single-workflow HQ receipt remains compatible.

The required steps are a nonempty list of distinct names. The hashes are
SHA-256 digests of the actual reviewed evidence bytes. No tokens or
administrator credentials belong in this policy.

## Repository policy mode

Exact receipts need one owner approval per pull request. Repository policy
mode replaces that with one approval per repository. After that, every pull
request into `develop` is verified live and merges without an owner step,
just like a GitHub repository with required checks. Branch protection is
unchanged: the target stays protected, `local-quality` and `local-cla` stay
required, and the verifier and coordinator stay separate identities.

For each request, `integration_native.py` proves the following, read-only:

| Check | Evidence | Why it cannot be forged by the feature writer |
| --- | --- | --- |
| Native quality | Newest Forgejo Actions run of the pinned workflow on the exact head commit has status `success`, belongs to the approved repository ID, and is not a fork run or awaiting approval. | Actions run records are written by Forgejo and the runner, not by the API. Commit statuses are never accepted as quality evidence. A later failed or running run on the same commit overrides an earlier success. |
| Workflow integrity | The workflow file's Git blob equals the pinned `workflow_blob` on both head and base. | A pull request cannot weaken its own checks. Changing the workflow requires a new owner approval of the blob. |
| CLA agreement and policy | The agreement blob is unchanged on `main`, base, head and the `cla-signatures` tip. The CLA workflow blob on base is pinned and unchanged on head. | Same pinned-blob rule as the legacy CLA receipt. |
| CLA coverage | Every commit's author and committer resolve to exactly one approved identity. A Forgejo-associated account matches by user ID and login; an unassociated commit matches by an approved email. The identity's upstream login must be in the pinned workflow allowlist or in the signature record. | Unknown, ambiguous or uncovered identities fail closed. The submitting account must also be an approved identity. |

The broker re-proves native quality and CLA immediately before merging, and
then merges only through the existing protected-PR gate (`forgejo-pr`).

### Repository policy fields

```yaml
forgejo_integration_broker_policy:
  port: 3300
  coordinator: {host_user: "...", username: "..."}
  verifier: {host_user: "...", username: "..."}
  receipts: []               # optional legacy exact receipts
  repositories:
    - repository: "cookscodeinc/cookscodeinc.docker"
      repository_id: 1       # Forgejo repository ID; a renamed or recreated repository fails closed
      target: "develop"      # the only supported target
      quality:
        workflow: ".forgejo/workflows/native-quality.yml"
        workflow_blob: "<40-hex Git blob of the reviewed workflow>"
        bootstrap_heads: []  # optional; see below
      cla:
        agreement_blob: "<40-hex blob of cla/v2/agreement.md>"
        workflow_blob: "<40-hex blob of .github/workflows/cla.yml>"
        identities:
          - upstream_login: "cookscodeinc-bot"     # login in the CLA allowlist or signatures
            local_login: "cookscodeinc-local-agent"
            local_user_id: 2
            emails: ["cookscodeinc+github@gmail.com", "cookscodeinc@gmail.com"]
```

Each email may map to only one identity. The policy contains no secrets.

### Bootstrap and workflow changes

The first pull request that adds the native workflow cannot satisfy the
base check, because `develop` does not have the workflow yet. List that exact
head commit in `bootstrap_heads` to approve it once. The head must still
carry the pinned workflow and pass it. Remove the entry after it merges.

To change the native workflow later, merge the change under the old pin
using an exact receipt, or approve the new blob in the policy before the
change is proposed. The verifier never accepts a workflow it was not told
about.

### Residual risks

* A Forgejo account that can register a repository runner with the pinned
  label could execute the job on a runner it controls. The agent account
  cannot list or register repository runners (owner-only API); keep it that
  way.
* Email mappings attest attribution for CLA purposes only. Approve only
  addresses that belong to the identity.

## Independent quality evidence

The trusted execution supervisor must produce evidence from actual
reviewed quality execution on the exact head and base, using the exact
workflow, pinned dependencies and a separately accepted runner boundary.
The supervisor records real process exit codes. Contribution code must
not control the authoritative evidence or have access to verifier,
coordinator or administrator credentials.

The source evidence directory is a private absolute controller path.
For each receipt, it contains a directory named by the full head commit ID,
with two mode-0600 files: `quality.json` and `quality.log`. The manifest
contains:

- The six exact request fields and the approved `profile`, `runner`,
  source `tree` and quality `workflow_blob`.
- A `result` field of `pass` only when all required checks truly pass.
- A `steps` object mapping every required step to its integer exit code.
  Every code must be zero; missing, extra or boolean values are rejected.
- The exact `log_sha256` digest.

The manifest is limited to 64 KiB and the log to 8 MiB. The manifest
rejects duplicate JSON keys. The role checks both source file hashes,
installs root-owned evidence under the service's evidence directory, and
restricts read access to the verifier group. Runtime validation rejects
links, writable evidence, wrong hashes, wrong tree or changed workflow. The verifier reconstructs the
canonical Git tree hash from the complete nonrecursive native tree listing;
the commit-SHA alias returned by the pinned Forgejo API is not accepted
as a Git tree object. Incomplete or ambiguous listings are rejected.
Evidence directories are root-owned and must not be group/world writable.

The verifier is a publisher, not the quality executor or evidence
supervisor. The reviewed offline project execution has passed in a
disposable trusted runner. Its prepublication receipt still requires
exact live PR binding and production activation. A developer build, synthetic fixture, worker-supplied
log, or upstream check does not authorize a local success status.

## Installed service layout

The role installs root-owned implementation and policy under
`/opt/cookscodeinc-forgejo-integration/`. Policy is read-only to services;
evidence is stored under `evidence/<head>/` with root-owned mode-0750
directories and mode-0640 files for the verifier group.

Systemd socket units `cookscodeinc-forgejo-verify.socket` and
`cookscodeinc-forgejo-merge.socket` dispatch the respective service
instances. Their private socket paths in the controller home are
`.forgejo-verify.sock` and `.forgejo-merge.sock`, root-owned mode 0660
with the controller's group. Both services run as existing separate
non-login accounts, with restricted networking, read-only system/home
access, bounded requests and resource limits. Each uses only its own
managed scoped Forgejo credential.

The role installs the `forgejo-verify` and `forgejo-merge` clients in
the existing controller tool directory, `~/.forgejo-agent/`. The
controller supplies only the six exact request fields; it cannot submit
new evidence paths, pass arbitrary credentials, or override policy.

## Engineering coordinator procedure

The initial production pilot passed the complete feature-to-develop
transition. The coordinator procedure can be repeated for another
explicitly approved receipt, not for arbitrary work in the queue.
The installed policy is immutable to the controller; new heads, bases,
repositories or contributors require fresh review and Ansible-managed
policy and evidence updates. Do not reuse a prior success status.

After all acceptance and activation gates pass:

1. Confirm an explicitly authorized repository and branch transition,
   exact published feature head, current target base, and live protected PR.
2. Obtain independently supervised quality evidence and verified CLA
   mapping for those exact revisions. Install the reviewed policy and
   evidence through the approved Ansible workflow.
3. Request independent verification. Require a successful response and
   inspect the actual status provenance and current head/base.
4. Request integration using the same six fields. The broker rechecks
   CLA and the PR helper checks required statuses and protection before
   the native merge. Verify returned merge commit and both exact parents.
5. Record PR identity, head/base, evidence hashes, verifier, coordinator
   result and actual merge commit in the private integration ledger.
   Reconcile superseded features only within separately approved cleanup.
   Check all open PRs and current branch heads; preserve the exact commits
   in a verified private Git bundle and local branches before closing a
   superseded PR without merging it. Remove only reviewed finished remote
   features, re-read branch and PR state, and verify protected refs are
   unchanged. Never delete local branches or publish upstream.

Example client syntax, using fictional repository values and shell
variables populated from the exact approved receipt:

```bash
forgejo-pr example-org/example-repo 1 inspect
forgejo-verify example-org/example-repo 1 \
  --source feat-001 --target develop --head "$HEAD_SHA" --base "$BASE_SHA"
forgejo-merge example-org/example-repo 1 \
  --source feat-001 --target develop --head "$HEAD_SHA" --base "$BASE_SHA"
```

These commands do not authorize production activation.
The verifier requires both quality and CLA proof before publishing either
status. Each required status must be successful, created by the approved
verifier and carry the exact reviewed base in its description. Forged,
failed, stale, duplicate or incomplete status responses are rejected.
Already accepted statuses are not rewritten on a repeat request. An
already merged PR is returned only if its exact merge ancestry matches.

## Recovery and failure handling

Stop on stale revisions, conflicting protection, invalid CLA association,
missing evidence, mismatched digests, status ambiguity or an uncertain
response. Inspect the live PR, branches, statuses and service health using
authorized read-only operations. Never overwrite a suspicious status to
make the gate pass. Review a new exact receipt when source or base changes.
A partial status publication must be reconciled against the same approved
receipt before retrying. For an uncertain merge, inspect whether the PR
actually merged and verify both parents before issuing another request.

Do not reset credentials, remove protections, force-push, delete signature
storage or bypass execution controls. Keep the last accepted package and
private evidence. Recovery of production state requires a reviewed
operator-managed procedure appropriate to the actual mutation; there is
no automatic destructive rollback in this implementation.

See [validation and activation gates](integration-validation.md).
