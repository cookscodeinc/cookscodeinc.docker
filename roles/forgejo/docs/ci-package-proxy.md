# CI package proxy

The native Forgejo CI runner lives on a dedicated libvirt guest whose network
has no forwarding. Job containers can reach exactly one thing: the Forgejo
relay on the host side of the isolated bridge. That keeps private code from
leaving the machine, but it also means a job cannot download the packages its
tests need.

The CI package proxy is the controlled exception. It is an HTTPS `CONNECT`
proxy on the host side of the same bridge that lets jobs reach a short,
exact list of package registries (PyPI, npm and RubyGems by default) and
nothing else. Jobs install dependencies the same way they do on GitHub
Actions; everything else stays blocked.

It is optional and off by default (`forgejo_ci_package_proxy_enabled: false`).

## What it allows and refuses

| Request | Result |
| --- | --- |
| `CONNECT pypi.org:443` from the CI guest | Tunnel opened; TLS stays end to end. |
| Any host not in `forgejo_ci_package_proxy_allowed_hosts` (exact match, no wildcards, no subdomains) | `403` |
| Any port other than 443 | `403` |
| Plain HTTP (`GET http://...`) | `405` |
| An allowed name that resolves to a loopback, private, link-local, documentation or multicast address | `403`. This stops a registry name from ever being pointed at the host, the LAN or the guest. |
| Any client other than the CI guest's address | `403` |
| Direct connections from jobs to the internet (no proxy) | Still impossible: the CI network has no forwarding. |

The role confirms the service by its listening socket (`ss`) rather than by
connecting: the service's IP filter admits only the CI guest, so a test connection from
the host itself is dropped by design.

Each connection is logged as one JSON line in the journal
(`journalctl -u cookscodeinc-forgejo-ci-package-proxy`), with the client,
host, result, and bytes sent and received.

## How it is built

```text
job container ──> CI guest 192.168.253.66 ──(isolated bridge, no forward)──> host 192.168.253.65:3128
                                                                                │  ci_package_proxy.py
                                                                                │  (allowlist, public-address check)
                                                                                └──> pypi.org / registry.npmjs.org / rubygems.org :443
```

| Piece | Location | Purpose |
| --- | --- | --- |
| `files/ci_package_proxy.py` | `/opt/cookscodeinc-forgejo-ci-package-proxy/` | The proxy itself: Python standard library only, asyncio. |
| `files/ci_package_proxy_guard.py` | same | Adds or removes exactly two tagged nftables rules (guest to proxy port, and replies) in the existing CI guard table. It checks the guest's libvirt UUID, the bridge name, the no-forward network and the presence of the existing drop rules first. It never touches the relay's rules or the drop rules. |
| `templates/ci-package-proxy-config.json.j2` | `/etc/cookscodeinc-forgejo-ci-package-proxy/config.json` | Listen address (the bridge host IP), port, allowed client (the guest IP) and allowed hosts. |
| `templates/cookscodeinc-forgejo-ci-package-proxy.service.j2` | `/etc/systemd/system/` | Hardened unit with a dynamic user, no capabilities and a read-only system. systemd IP filtering admits only the guest inbound, and only the host's resolvers plus public addresses outbound. It restarts until the bridge address exists after boot. |

## Variables

| Variable | Default | Meaning |
| --- | --- | --- |
| `forgejo_ci_package_proxy_enabled` | `false` | Install when true; remove (service, rules, files) when false. |
| `forgejo_ci_package_proxy_guest_uuid` | `""` | libvirt UUID of the dedicated CI guest. Required. The guard refuses any other guest. |
| `forgejo_ci_package_proxy_port` | `3128` | Port on the bridge host address. Must not be the relay port. |
| `forgejo_ci_package_proxy_allowed_hosts` | PyPI, npm, RubyGems | Exact host names. Add only registries you trust. |
| `forgejo_ci_package_proxy_max_clients` | `64` | Concurrent tunnel limit. |
| `forgejo_ci_package_proxy_idle_timeout` | `300` | Seconds before an idle tunnel closes. |

Enable it standalone with the `ci_package_proxy` entry point:

```yaml
- hosts: forgejo_host
  become: true
  tasks:
    - ansible.builtin.include_role:
        name: cookscodeinc.docker.forgejo
        tasks_from: ci_package_proxy
      vars:
        forgejo_ci_package_proxy_enabled: true
        forgejo_ci_package_proxy_guest_uuid: "03e7b3a3-071a-4df1-b2e3-2613f75aeed4"
```

## Using it from a workflow

Set the proxy only for the steps that install packages, and exclude the
Forgejo relay so checkout keeps going direct:

```yaml
env:
  HTTPS_PROXY: "http://192.168.253.65:3128"
  HTTP_PROXY: "http://192.168.253.65:3128"
  NO_PROXY: "192.168.253.65"
```

pip, uv, npm, yarn and Bundler honour these variables. Jobs still get only
the automatic read-only job token. The proxy carries no credentials.

## Residual risks

* A job can download any package from an allowed registry, as on GitHub
  Actions. Pin dependencies and hashes in each repository to control what is
  installed.
* A malicious job could hide data in requests to an allowed registry. It
  cannot reach any other destination, and jobs hold no secrets beyond the
  read-only job token.
* Registries change their hosting. If installs fail with `403 destination not
  allowed` in the proxy log, add the exact new host name deliberately rather
  than widening the list.
