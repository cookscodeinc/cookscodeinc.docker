# forgejo role: Pages, local static site previews (pages entry points)

Static sites built in Forgejo CI (Jekyll, Sphinx and similar) served on this host, one host name per site:
`http://<alias>.localhost:<forgejo_pages_port>/`. Pages is the first of this role's release publishers; the
[Flatpak mirror](flatpak-mirror.md) reuses its Forgejo client and safe-download helpers.

## How a site gets published

1. **The site's CI** runs a `pages.yml` workflow on a push to a protected branch (`main`, `master` or `develop`, as
   listed per site). It builds the site and uploads it with `pages_upload.py` as the workflow artifact named `pages`.
2. **The publish timer** (`cookscodeinc-forgejo-pages-publish.timer`, every 60 seconds) uses the restricted
   read-only account `forgejo_pages_username` to find, for each listed site, the successful `pages.yml` push run of
   the branch's current revision. It downloads the `pages` artifact, validates and extracts it, and switches the
   site to the new version atomically. Only listed repositories are ever read or served. A site that fails is
   named in the journal and keeps its last version; the others are still refreshed, and the service ends as failed.
3. **The server** (`cookscodeinc-forgejo-pages-serve`) serves each site on its own host name on loopback; unknown
   and retired host names get 404.

An application preview (a program with its own sign-in, not a built static site) can use the same host name
pattern: each `{alias, port}` in `forgejo_pages_apps` makes the server forward requests for
`http://<alias>.localhost:<forgejo_pages_port>/` unchanged to that loopback port, where the application already listens. Nothing is published for it; the
application keeps its own access control, and the server answers 502 while it is not running.

Pages never publishes to GitHub and never listens beyond loopback. Confidential builds must not be listed.

## How the run is found

Forgejo's list of a repository's runs carries the whole event of every run and grows with every check; asked without a
page it comes as one answer. The publisher never reads that list. `files/pages_client.py` asks only for the successful
push runs of `pages.yml` at the branch's current revision, eight at a time and the newest first, and checks each run
again when it arrives, so a Forgejo that ignores one of the filters cannot lead to a wrong run. When the newest run
cannot be told from what Forgejo lists, the site fails with a line that says so. The role
[live_site](../../live_site/README.md) finds the runs of its extra artifacts with the same file.

## Entry points

| Entry point | Does |
| --- | --- |
| `pages` | Installs or updates the publisher, timer and server for `forgejo_pages_sites`. Needs `forgejo_admin_username` and `forgejo_admin_password` (from `admin_session`) only to enroll and verify the restricted account; the retained credential is reused, never rotated. |
| `pages_accept` | Publishes once and proves every listed site answers on its host name, and that unlisted and `forgejo_pages_retired_aliases` names are refused. |
| `pages_remove` | Stops and removes the services; the enrollment credential and published data stay for reactivation. |

## Operating it

| Need | Do |
| --- | --- |
| Add a site | Add `{repository, alias, branch}` to `forgejo_pages_sites`, give the repository a `pages.yml` that uploads the `pages` artifact, run `pages` then `pages_accept`. |
| Show an application preview | Add `{alias, port}` to `forgejo_pages_apps` (the loopback port it already listens on), run `pages` then `pages_accept`. |
| Rename a repository | Change `repository` (and the alias) in the list in the same change, run `pages` then `pages_accept`; the old alias is pruned (`forgejo_pages_prune_stale`) and, if listed as retired, proven refused. Until the list is updated, the publisher fails on that site on every run and still refreshes the others; published content keeps being served. |
| See why a site did not update | `journalctl -u cookscodeinc-forgejo-pages-publish.service`; check the branch's newest push run of `pages.yml` succeeded and uploaded `pages`. |

Files: `/opt/cookscodeinc-forgejo-pages` (programs), `/etc/cookscodeinc-forgejo-pages` (config and password, root
only), `/var/lib/cookscodeinc-forgejo-pages` (published versions). The publisher runs as `forgejo-pages`, the
server with `DynamicUser`. Every setting is in the README ("Local static previews") and `meta/argument_specs.yml`.
