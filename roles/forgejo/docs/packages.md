# forgejo role: distributing packages

How software built on this Forgejo reaches the computers that install it, and how a new package format is added.
The Flatpak mirror (way B) and the file mirror for pinned files (way A, Forgejo's generic registry) exist today.

**Path forward (decided; being designed):** use Forgejo's built-in package registry for every format it
supports, and build an own publisher, shaped like the Flatpak mirror, only for formats it lacks (Flatpak today).
This page lays out both ways, so each new format is placed correctly before it is built.

## The two ways

| | A. Forgejo's built-in package registry | B. An own publisher, shaped like the Flatpak mirror |
| --- | --- | --- |
| Formats | Alpine, ALT, Arch, Cargo, Chef, Composer, Conan, Conda, Container (OCI), CRAN, Debian, Generic, Go, Helm, Maven, npm, NuGet, Pub, PyPI, RPM, RubyGems, Swift, Vagrant (check the `forgejo_image` version's docs) | Any format, including those Forgejo lacks (Flatpak today) |
| Code to build and keep per format | None on the server: Forgejo hosts the index, versions, UI, cleanup rules, and signs the Debian, RPM and Arch indexes itself | A publish backend, a server, tests and docs per format (less once the shared publish core exists) |
| CI publishing | Upload with a token that may write packages | Attach the package and `.sha256` to the release with the job's automatic token |
| Signing keys | Made and held by Forgejo, inside its data (backed up with it) | Made on the host by the role, outside Forgejo's data; never leave the host |
| Reaching LAN computers | Forgejo listens on loopback and requires sign-in to view, so this needs **one** read-only LAN front for the package paths plus a read token on each client (configured by the client-side roles) | One read-only server and port per format, no client credentials |
| Upgrades | Follows Forgejo releases (formats and fixes come with Forgejo) | Ours to maintain |

Both keep the CI side the same: builds on the CI guest, pinned images, internet only through the
CI guest's package proxy (`cookscodeinc.utils.egress_proxy`), a version tag per release.

The path forward is the middle path, and it changes nothing that exists: **A for every format Forgejo supports, B only
for formats it lacks** (Flatpak now; possibly Snap or Ansible collections). With it, the work per new format shrinks to a CI
publish step and a client-side role, and the server-side work is the one LAN front, built once.

### Still to design before the first new format

The file mirror (2026-12-15) answers item 2 for the Forgejo host itself: a restricted read-only account whose
password is kept root-only on that host. The `package_reader` entry point (2026-12-20,
[package-reader.md](package-reader.md)) answers it for clients: one restricted read-only account per client, limited
to listed organizations, removable on its own; guests reach the registry through a [guest relay](guest-relay.md).
Items 1 and 3, and rotation on a timer, are still open.

1. How LAN computers reach the registry's package paths: one read-only front on the Forgejo host, its port and
   networks.
2. How each client gets its read token, set by the client-side roles, and how tokens are rotated.
3. Where the Debian, RPM and Arch signing keys live (inside Forgejo's data) and how they are backed up.

Record each answer here and in the design ("Local Package Mirrors: Design (Draft)").

## If a format is served by Forgejo's registry (A)

- **Publish from CI** in the project template, so every repository gets the step: upload with a token allowed to
  write packages (the job's automatic token if the Forgejo version grants it, otherwise an Actions secret issued and
  rotated by Ansible the way [ci_read_credentials.md](ci_read_credentials.md) issues read tokens).
- **Clients** are configured by the collection that manages them (for example an apt source and key in
  `cookscodeinc.utils`), with the LAN address and a read token.
- **Document** the format in the table below and in the release guide of the template that publishes it.

## If a format gets its own publisher (B): the checklist

The Flatpak mirror is the reference; [pages.md](pages.md) follows the same shape. Every own publisher follows it, so
each is installed, proven, operated and removed the same way:

| Piece | Rule | In the Flatpak mirror |
| --- | --- | --- |
| Entry points | `<format>_repo` (install or update), `<format>_repo_accept` (run once and prove like a client), `<format>_repo_remove` (stop; data only with `<…>_remove_data`) | `flatpak_repo`, `flatpak_repo_accept`, `flatpak_repo_remove` |
| Settings | `forgejo_<format>_repo_*`, each in `meta/argument_specs.yml` and the README table; the list of repositories comes from the caller | `forgejo_flatpak_repo_apps` |
| Source | Releases (not drafts or pre-releases) of listed repositories only, read by a dedicated **restricted read-only** account enrolled once through `admin_session` | account `forgejo-flatpak` |
| Integrity | `.sha256` per file; refuse anything that is not the listed package; import each release once (a ledger such as `imported.json`); a failed check leaves the published repository as it was | checksum and app ID checks |
| Signing | Key made on the host, never copied; replacing it is remove-with-data and reinstall, and clients add the repository again | GPG key in `/var/lib/cookscodeinc-forgejo-flatpak/gnupg` |
| Programs | `files/<format>_publish.py`, `files/<format>_serve.py`, optional `files/<format>_key.py`; reuse the shared helpers, never copy them | `flatpak_publish.py` loads `pages_publish.py` (which loads `pages_client.py`) |
| Units | publish service + timer as the dedicated user, `ReadWritePaths` on its state only; serve service with `DynamicUser`; `daemon-reload` only when a unit changed | `cookscodeinc-forgejo-flatpak-{publish,serve}` |
| Layout | `/opt/cookscodeinc-forgejo-<format>`, `/etc/cookscodeinc-forgejo-<format>` (config and password, root only), `/var/lib/cookscodeinc-forgejo-<format>` (state and `public/`) | same |
| Network | Loopback by default; `_bind`, `_port`, `_allowed_networks` (systemd `IPAddressAllow`) and the URL clients use; the port registered in the host's port list | 4300 |
| Accept | The real client in a throwaway environment: add the repository, verify the signature or hashes, see every listed package | throwaway Flatpak installation |
| Tests | Stand-in Forgejo: first import, repeat with no change, new release, checksum mismatch, wrong package, repository without releases | `tests/test_forgejo_flatpak_repo.py` |
| Docs | A page in `docs/` with SVG diagrams in `docs/images/`, a row in the table below, a README section with the settings table | [flatpak-mirror.md](flatpak-mirror.md) |

If more than one own publisher is built, they move onto one shared publish core (read releases as the read-only
account, download, check, remember imported tags, serve read-only) with a small backend per format, as the design
proposes (item PM-19). Until then a new publisher reuses `pages_publish.py`'s helpers the way `flatpak_publish.py`
does, so moving to the core is a refactor, not a rewrite.

## Formats

| Format | Status | Where | Client |
| --- | --- | --- | --- |
| Flatpak (OSTree) | Running (own publisher; Forgejo has no Flatpak type) | [flatpak-mirror.md](flatpak-mirror.md), port 4300 | `flatpak remote-add` / `update` |
| Static sites | Running (previews, not a package format) | [pages.md](pages.md), port 4000 | browser |
| Pinned files (ISOs, drivers, installers) | Running (Forgejo's generic registry, way A) | [file-mirror.md](file-mirror.md) | signed-in download as the read-only mirror account, SHA-256 checked |
| Pinned container images (base images) | Entry point ready (Forgejo's container registry, way A) | [image-mirror.md](image-mirror.md) | pull on the Forgejo host as the read-only mirror account, by tag, digest pinned |
| Any other release file | Release assets on the Forgejo release | — | download |
| apt, Python, containers built here, dnf, pacman and the rest | Planned in the design; path forward: Forgejo's registry (see "Still to design") | — | — |
