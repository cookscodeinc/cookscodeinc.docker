# forgejo role: local package mirrors

How software built on this Forgejo reaches the computers that install it, and how a new package format is added
without reworking the ones that exist. Read this before adding any mirror.

The design and its decisions are recorded in the company's "Local Package Mirrors: Design (Draft)"; this page is
the repository copy of the parts that govern the code. Only the Flatpak mirror exists today.

![Local package mirrors: the plan](images/mirror-roadmap.svg)

## One shape for every format (owner decision, 2026-12-09)

Every mirror works the way the [Flatpak mirror](flatpak-mirror.md) does, so each new format adds a CI image, a
packaging step and a publish backend, and reuses everything else:

1. **Tag** a version in a Forgejo repository.
2. **CI builds it** on the CI guest, in a pinned image, reaching the internet only through the
   [CI package proxy](ci-package-proxy.md).
3. **Release assets:** the package and a `.sha256` file next to it are attached to the tag's release with the
   job's automatic token only. No other tokens or secrets.
4. **Publish timer:** a restricted read-only Forgejo account reads the releases, checks every checksum, imports
   each release once and leaves the published repository untouched when a check fails.
5. **Repository:** signed with a key made on the Forgejo host that never leaves it (OSTree for Flatpak, a signed
   `Release` for apt, `repomd.xml` and signed rpms for dnf), or hash-indexed where the format verifies hashes itself
   (a PEP 503 index for Python).
6. **Read-only server** for the LAN networks allowed in systemd; hosts add it once (`flatpak remote-add`, or
   `cookscodeinc.utils.repo_add` for system package managers).

Why this shape rather than Forgejo's own package registry, which supports Debian, RPM, Arch, Alpine, PyPI,
containers and more: the owner chose it; the signing key then stays with the mirror instead of inside Forgejo's
data; Forgejo listens on loopback only and would need a LAN proxy anyway; and one pattern is easier to check and
tear down than two. For Python packages and container images, where no system signing is involved, Forgejo's
registry behind a read-only LAN proxy remains the open alternative (design open question 8).

## Building a new mirror: the checklist

| Piece | Rule | In the Flatpak mirror |
| --- | --- | --- |
| Entry points | Three: `<format>_repo` (install or update), `<format>_repo_accept` (run once and prove like a client), `<format>_repo_remove` (stop; data only with `<…>_remove_data`) | `flatpak_repo`, `flatpak_repo_accept`, `flatpak_repo_remove` |
| Settings | `forgejo_<format>_repo_*`, each in `meta/argument_specs.yml` and the README table; the list of repositories and asset names comes from the caller (ansible-config) | `forgejo_flatpak_repo_apps`, set in `ai_forgejo_flatpak_repo.yml` |
| Source | Releases (not drafts or pre-releases) of listed repositories only, read by a dedicated **restricted read-only** account enrolled once through `admin_session` | account `forgejo-flatpak`, newest release per app |
| Integrity | `.sha256` per file; refuse anything that is not the listed package; import once per tag (a ledger such as `imported.json`) | checksum and app ID checks |
| Signing | Key made on the host by the role, never copied; replacing it is remove-with-data and reinstall, and clients add the repository again | GPG key in `/var/lib/cookscodeinc-forgejo-flatpak/gnupg` |
| Programs | `files/<format>_publish.py`, `files/<format>_serve.py`, optional `files/<format>_key.py`; reuse the shared helpers instead of copying them (see "Shared publish core") | `flatpak_publish.py` loads `pages_publish.py` |
| Units | publish service + timer as the dedicated system user, `ReadWritePaths` on its state only; serve service with `DynamicUser`; `daemon-reload` only when a unit changed | `cookscodeinc-forgejo-flatpak-{publish,serve}` |
| Layout | `/opt/cookscodeinc-forgejo-<format>`, `/etc/cookscodeinc-forgejo-<format>` (config and password, root only), `/var/lib/cookscodeinc-forgejo-<format>` (state and `public/`) | same |
| Network | Loopback by default; `_bind`, `_port`, `_allowed_networks` (systemd `IPAddressAllow`) and the URL clients use. One port per format, registered in the host's port list | 4300 (proposed: apt 4301, dnf 4302, pacman 4303, Python 4304, containers 4305) |
| Accept | Uses the real client in a throwaway environment: add the repository, verify the signature or hashes, see every listed package | throwaway Flatpak installation |
| Tests | Stand-in Forgejo: first import, repeat with no change, new release, checksum mismatch, wrong package, repository without releases | `tests/test_forgejo_flatpak_repo.py` |
| Docs | A page in `docs/` with SVG diagrams in `docs/images/`, a row in the table below, a README section with the settings table | [flatpak-mirror.md](flatpak-mirror.md) |

## Shared publish core

Instead of copying `flatpak_publish.py` for every format, the role gets one publish core (read releases as the
read-only account, download, check each `.sha256`, remember imported tags, serve read-only) with a small backend
per format: flatpak, apt, pypi, oci, dnf and pacman. The Flatpak mirror moves onto it once the apt repository
works, with no change for the computers that use it (design item PM-19). Until then, a second format reuses
`pages_publish.py`'s helpers the way `flatpak_publish.py` does, so the move to the core is a refactor, not a rewrite.

## Formats

| Format | Status | Where | Client |
| --- | --- | --- | --- |
| Flatpak (OSTree) | Running | [flatpak-mirror.md](flatpak-mirror.md), port 4300 | `flatpak remote-add` / `update` |
| apt, Ubuntu 22.04 amd64 | Proposed (phase 1, after the Deskflow source work); packages from a new `cookscodeinc/source-packages` | port 4301 (proposed) | `cookscodeinc.utils.repo_add` |
| Python index (PEP 503) | Planned (phase 2), or Forgejo's registry (open question 8) | port 4304 (proposed) | `pip --index-url` |
| Container registry | Planned (phase 3), or Forgejo's registry (open question 8) | port 4305 (proposed) | pull by digest |
| dnf, Fedora and EL | Planned (phase 4) | port 4302 (proposed) | `cookscodeinc.utils.repo_add` |
| apt arm64, newer releases | Planned (phase 5) | port 4301 | `cookscodeinc.utils.repo_add` |
| pacman, Arch | Planned (phase 6, lowest priority) | port 4303 (proposed) | pacman |
| Static sites | Running (previews, not a package format) | [pages.md](pages.md), port 4000 | browser |
| Any other release file | Release assets on the Forgejo release | — | download |

Ports, the HTTP-or-TLS choice for the Python index and the container registry, and the build routes are open owner
questions; update this table when they are decided.
