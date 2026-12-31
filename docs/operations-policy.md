# Operations controller acceptance fixtures

This collection includes offline security-policy review fixtures for a
proposed approval-gated operations controller. They are not an installed
controller, a production authorization mechanism, or a deployment role.
No runtime permission or service is enabled by these files.

## Boundaries

Use the existing development environment for source changes, static
validation, collection builds and unprivileged synthetic tests. Run real
Compose and Molecule runtime tests only within a separately accepted
disposable lab with no production Docker socket, volumes, credentials or
personal files. A Compose document that passes static validation is not
proof of runtime containment. Ansible check mode is not a sandbox.

Production jobs must use independent operator authorization, reviewed
immutable inputs, fixed targets and protected credentials. Agents must not
approve their own requests. Expiry, single-use approvals, emergency stop,
bounded execution, redacted audit results and recovery acceptance must be
enforced by the eventual trusted controller, not by agent instructions.
Source publication and security-policy changes remain separate operator
decisions.

## Offline acceptance

The review catalog is deliberately disabled. The decision-model tests
use synthetic roles and time values, not authenticated users. The
Compose fixture deliberately references an invalid registry and example
digest; it must not be deployed.

From the collection development environment, run:

```shell
python -m pytest tests/test_operations_policy.py tests/test_operations_review_catalog.py
ansible-playbook -i localhost, -c local tests/fixtures/operations_policy/synthetic.yml --syntax-check
ansible-playbook -i localhost, -c local tests/fixtures/operations_policy/synthetic.yml
```

The synthetic playbook contains only local assertions and a fixed status
message. It requires no privileges, private inventory or network access.

Before enabling any real runtime integration, independently verify lab
isolation and cleanup, then test authenticated request and approval
separation using synthetic workloads. The fixtures do not grant
production execution authority and must not be used as an authorization
service.

## Hosted Compose acceptance

The existing Code Tests workflow runs a separate, fixed synthetic Compose
fixture on a disposable GitHub-hosted runner. It pulls an image by the
same digest used by the collection's ingress roles, runs a non-root
offline probe, inspects its actual resource and isolation settings,
and removes only its own project resources. The fixture has no published
ports, host binds, provider keys or production inventory. The initial
image pull uses the hosted runner's normal registry access.

The local static fixture remains deliberately non-runnable. Hosted
acceptance does not authorize access to a private Docker daemon or establish
containment of arbitrary workloads. Live private-lab acceptance remains
a separate gate.

## Local Ansible acceptance

The unit test suite also executes the actual Molecule runtime guard with
synthetic local inventory. Tests cover missing opt-in, absent inventory or
targets, local connections, loopback addresses, unmarked targets and
missing verification expectations. The fixed synthetic acceptance
playbook runs without escalation or changes. These tests never run
convergence or contact a test guest. A caller-supplied disposable marker
is an accidental-use guard, not proof of independent lab containment.
