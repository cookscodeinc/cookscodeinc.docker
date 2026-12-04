# Integration validation and activation gates

This record describes the acceptance scope of the current implementation.
It deliberately excludes actual deployment identifiers, private evidence
paths, personal information and credentials. Exact revisions, package
digests, execution logs and approvals belong in the private operator
acceptance ledger. Counts below are historical observed results, not
claims that the current production installation is accepted.

## Observed acceptance

| Scope | Observed result | What it establishes |
| --- | --- | --- |
| Separated merge authority, earlier native Forgejo fixture | 122 successful tasks; zero failures | The previously validated protected-branch and separated authority design on the pinned runtime. |
| Existing automation identity, native Forgejo fixture | 140 successful tasks; zero failures | Canonical verified email reconciliation; previous verified address, existing account and repository scope preserved; original credential bytes and usability retained; repeat unchanged; fixture cleanup and configuration restoration. |
| Independent synthetic runner, disposable guest | 24 successful guest tasks; zero failures | Non-root execution, loopback-only networking, private file and evidence write denial, UNIX socket denial, persistent job state, actual failing exit detection and cleanup. |
| Reviewed project quality, private development copy | 13 steps passed | Local build and check feasibility; 49 of 50 generated files byte-identical to the prior build, with only sitemap timestamp differences. A pinned local theme was substituted in a disposable copy and original source restored. |
| Actual independent project quality, disposable guest | 15 fixed steps (13 required project checks plus initialization and restoration); 39 guest tasks, zero failures | Exact reviewed archive, offline toolchain, root-supervised exit codes, local-only execution, unchanged tracked source and cleanup. Optional rendered browser acceptance was not run. |
| Native verifier/coordinator integration attempt | 187 guest tasks completed, one failure | Both separate services installed and socket ownership verified; unauthorized direct merge, missing checks, mismatched head/base requests and forged-check requests rejected. Positive verifier request failed, so end-to-end integration is not accepted. |
| Native verifier/coordinator acceptance | 197 successful tasks; zero failures | Actual independent verifier statuses, protected coordinator merge, exact merge ancestry, resulting tree, repeat convergence, and verified cleanup. Rejected direct merge by feature writer, missing checks, mismatched requests and forged statuses. |
| Native adversarial security acceptance | 216 successful tasks; zero failures | Actual protected-push and unauthorized native merge denial, forged green status rejection, tampered/missing/writable/symlinked evidence denial, real source and target drift after genuine verification, exact repository-state preservation on rejection, successful authorized merge and cleanup. |
| Corrected implementation regression | 961 tests passed; three skipped | Collection regression, including eight additional first-status revision tests. |
| Actual Git tree proof regression | 976 tests passed; three skipped | Canonical Git tree reconstruction, including rejection of malformed, incomplete and mismatched tree data. |
| Native activation wrapper | 223 successful tasks; zero failures | Exact deployment tasks, four live authority probes, real synthetic verification and protected merge, complete allocated-resource cleanup and configuration restoration. |
| Packaging and static checks | Passed | Collection construction and private installation, syntax checks for identity and broker tasks, lint and exact patch replay. |

Initial native identity attempts exposed incomplete owner fields in the
account-scoped email API. The corrected implementation independently
corroborates exact ownership using the global administrator email search.
The successful native acceptance supersedes those failed attempts.

Initial native verifier attempts exposed an empty combined-status response
with no SHA before the first check is published. The correction accepts only
an explicitly empty response for first publication on an independently
verified live head. Once checks exist, their exact head and provenance
remain mandatory. The native fixture subsequently published both checks,
merged the protected PR through the separate coordinator, verified exact
parents and resulting tree, and repeated the merge without another mutation.

The development and synthetic-runner evidence alone does not establish
independent project CI. The subsequent actual offline project execution
passed with a pinned local theme and restored exact source. An initial run
failed on a missing dynamic library and was retained as failure evidence;
the corrected full run passed. The receipt is prepublication evidence, not
a live pull request check. Exact live PR binding is required before
publishing production statuses. The optional rendered
browser workflow was not executed.

## Native security matrix

The final run used four independently reviewed synthetic pull requests.
Both required checks were forged by the feature writer on one pull request;
the verifier and coordinator rejected them without overwriting the checks
or merging. Native merge attempts by the feature writer were denied even
with genuine checks. Direct pushes to main, develop and the signature
branch were denied.

The fixture changed actual evidence bytes, file permissions and file type,
and tested missing evidence. The verifier rejected each condition and
the original evidence bytes, ownership and permissions were restored.
The feature writer could not read or write protected evidence, and the
verifier could not write it.

Genuine independent checks were published before advancing a source
branch and, separately, advancing the target through an authorized
merge. A feature push can leave the pull request's separate head ref
unchanged; the services still reject a stale receipt by checking the
actual source branch. The first attempt exposed this fixture assumption;
the corrected test retained the same production implementation.
Both services rejected stale receipts with genuine prior checks, and
read-only snapshots confirmed that refs, pull request state, protection
rules and status histories did not change during the rejected requests.

The authorized merge, repeated verification and merge, removal of all
allocated integration resources, and byte-for-byte restoration of the
guest daemon configuration also passed.

## Required before activation

Use a disconnected disposable fixture with verified identity and its
existing exclusive reservation. Reuse previously accepted native tests
and exact artifacts, preserve synthetic-only identities and credentials,
and verify cleanup and restoration. Never bypass execution restrictions.

- Retain accepted actual independent quality execution and evidence
  supervision; bind the receipt to the exact authorized live PR, and
  verify current head, base, tree, workflow and evidence digests.
- Retain native verifier/coordinator functional acceptance, including
  separate service identities, real CLA association, exact status provenance,
  successful merge ancestry, repeat convergence and cleanup, plus the
  accepted adversarial matrix. Revalidate production-specific policy and
  live evidence before activation.
- Prepare a single checksum-verified reviewed Ansible activation package.
  Record exact source revision, package and evidence hashes, approved
  account mappings, repository scope, planned changes and recovery gates.
  Do not reuse a source-only collection as an activation package.
- Obtain the necessary operator privileged execution. Verify the actual
  production identity, unchanged credentials and permissions, protected
  branches, separate authority, service health and approved evidence.
- Demonstrate a genuine authorized production PR merge through the
  coordinator, verify exact ancestry, and reconcile superseded features
  only within cleanup authorization. Record the actual result.

Main promotion and general contributor CLA verification require additional
implementation and acceptance. The pilot does not authorize unrestricted
Gitflow operations, automatic release or GitHub publication.

## Current status

Native identity reconciliation, independent execution, native integration
and adversarial security testing are accepted. The initial production
pilot has also passed; see the record below. Acceptance is limited to the
reviewed repository, exact receipt, and feature-to-develop transition.
New receipts and additional repositories need their own reviewed evidence,
policy and authorized activation. General contributor verification and
main promotion are not implemented by the broker pilot.

Return to the [integration guide](integration.md) for the operating contract.

## Initial production pilot

The owner-run activation passed 100 tasks with zero failures. All four
account authority probes, original credential preservation and private
socket checks passed. The installed independent verifier published both
required statuses and the separate coordinator merged the reviewed local
feature into the protected integration branch. Read-only verification
confirmed exact merge ancestry, canonical reviewed tree, status provenance
and unchanged production and signature branches. The feature writer
retains no protected push or merge authority. No upstream publication
occurred. The superseded pull request was closed without merging;
both completed remote feature branches were removed after preservation
in an independently verified Git bundle and private local checkout.
The protected branches and original feature histories remained intact.
