# forgejo role: Flatpak mirror (flatpak_repo entry points)

A signed Flatpak repository on the Forgejo host for the desktop apps built in this Forgejo. A computer adds it once
and gets every new release with `flatpak update`. Forgejo's package registry has no Flatpak type, so this role
provides one; it is the reference implementation of the publisher pattern in [packages.md](packages.md).

## How a release reaches a computer

![Flatpak mirror: how a release reaches a computer](images/flatpak-mirror.svg)

Where it runs on the reference installation (second-chance), next to Forgejo and the CI guest:

![Where each part runs](images/where-each-part-runs.svg)

1. **The app's CI** (`.forgejo/workflows/flatpak.yml`, runner label `cookscodeinc-flatpak`, pinned image
   `ci-flatpak`) builds the bundles on a version tag and attaches them to that tag's Forgejo release with the job's
   automatic token only, each with a `.sha256` file next to it. Full and demo editions are separate bundles because they share one app ID.
2. **The publish timer** (`cookscodeinc-forgejo-flatpak-publish.timer`, every `forgejo_flatpak_repo_interval`)
   reads the newest release that is neither a draft nor a pre-release of every listed repository, with the
   restricted account `forgejo_flatpak_repo_username`. For each edition it downloads the bundle, checks the
   checksum, refuses a bundle whose app ID is not the listed one, imports it into that edition's repository and
   signs it. A release is imported once (`imported.json`); a failed check leaves the published repository untouched.
3. **The repositories**: `forgejo_flatpak_repo_name` (full versions) and `forgejo_flatpak_repo_demo_name` (demo
   editions). Their summaries are signed with a GPG key made on this host. The publisher writes a `.flatpakrepo`
   per repository and a `.flatpakref` per app (`<app ID>.flatpakref`, demos `<app ID>.demo.flatpakref`), whose
   runtime repository is `forgejo_flatpak_repo_runtime_repo` (Flathub by default).
4. **The read-only server** (`cookscodeinc-forgejo-flatpak-serve`) serves only those files: GET and HEAD, no
   directory listings, nothing outside the published directory.

## Clients

```bash
flatpak remote-add --user <name> <forgejo_flatpak_repo_url><name>.flatpakrepo
flatpak install --user <name> <app ID>
flatpak update
```

Use the demo repository's name for demo editions. A computer that already has the remote gets new releases with
`flatpak update` after the next timer run (at most one interval after the release's bundles are attached).

## Adding, renaming or removing an app

- **Add:** the app's CI must attach `bundle` (and `demo_bundle`, if any) plus `.sha256` files to its releases. Add
  `{repository, app_id, title, bundle, demo_bundle}` to `forgejo_flatpak_repo_apps` and run `flatpak_repo`, then
  `flatpak_repo_accept`. An app without a version release is not in the repository until it has one.
- **Rename the repository:** change `repository` in the list in the same change that renames it; the app ID and
  the clients' remotes do not change.
- **Remove:** take it out of the list. Already published versions stay in the repository until it is rebuilt.

## Operating it

| Need | Do |
| --- | --- |
| Import a new release now instead of waiting | `systemctl start cookscodeinc-forgejo-flatpak-publish.service` (or run `flatpak_repo_accept`) |
| See why a release did not appear | `journalctl -u cookscodeinc-forgejo-flatpak-publish.service`; check the release is not a draft or pre-release and has both the bundle and its `.sha256` |
| Check the server | `systemctl status cookscodeinc-forgejo-flatpak-serve.service`; `curl <url><name>.flatpakrepo` |
| Prove it end to end | run `flatpak_repo_accept`: imports once, then a throwaway Flatpak installation adds each repository, checks the signed summary and lists every configured app |
| Replace the signing key | `flatpak_repo_remove` with `forgejo_flatpak_repo_remove_data: true`, then `flatpak_repo`; every client adds the remote again |

Files: `/opt/cookscodeinc-forgejo-flatpak` (programs), `/etc/cookscodeinc-forgejo-flatpak` (config and the
account password, root only), `/var/lib/cookscodeinc-forgejo-flatpak` (`gnupg/` key, repositories, `public/`,
`imported.json`). The publisher runs as the system user `forgejo-flatpak`; the server runs with `DynamicUser`.

## Security

- The account sees only the listed repositories, read only; its password is enrolled once through the
  administrator session and never rotated by a normal run.
- Nothing is imported without a matching checksum and app ID; the key never leaves the host.
- The server binds `forgejo_flatpak_repo_bind` (loopback by default) and systemd allows only localhost plus
  `forgejo_flatpak_repo_allowed_networks`. Serving to a LAN is a setting, not a code change.

Every setting is in the README ("Local Flatpak mirror") and `meta/argument_specs.yml`.
