# GitHub releases (entry point `github_releases`)

Passes the releases of Forgejo repositories to GitHub: for each release the same tag at the same commit, the
same title, notes and pre-release mark, and every file attached to it. The publisher (`github_publish`) copies
branches only; a release made on Forgejo, with the files a build attached, reaches GitHub through this entry
point. It is run on demand by one person, as their normal account (never root), with their own `gh auth login`;
the token is read with `gh auth token` and never logged. The role does not install `gh`. Nothing runs on a
timer.

```yaml
- hosts: localhost
  connection: local
  tasks:
    - ansible.builtin.include_role:
        name: cookscodeinc.docker.forgejo
        tasks_from: github_releases
      vars:
        forgejo_github_releases_mode: plan          # or apply
        forgejo_github_releases:
          - name: "example-org/example-app"
            tags: ["v*"]
```

`name` is the repository, the same on Forgejo and on GitHub. `tags` holds patterns (`*`, `?`, `[abc]`; capital
and small letters differ): only a release whose tag matches one of them is copied. `["v*"]` copies the version
releases and leaves out a release that is rebuilt under one name, such as a nightly build.

## How Forgejo is read

Forgejo is reached the way the publisher reaches it: the program reads the publisher's configuration file
(`config.json` in `forgejo_github_publish_config_dir`, written by entry point `github_publish`) for Forgejo's
addresses and signs in with the token in the token file named there, which `github_publish` issued. So
`github_publish` is run once before this entry point, and no other token is made or asked for. Forgejo is only
read: its releases, the commit of each tag and the attached files.

## Plan and apply

`plan` (the default) prints one line per release, oldest first, each followed by one line per attached file,
and changes nothing:

```json
{"action": "ok", "repository": "example-org/example-app", "tag": "v1.0.0"}
{"action": "ok", "repository": "example-org/example-app", "tag": "v1.0.0", "asset": "example-app.flatpak", "verified": "sha256"}
{"action": "upload_asset", "repository": "example-org/example-app", "tag": "v1.0.0", "asset": "example-app.flatpak.sha256", "size": 84}
{"action": "create_release", "repository": "example-org/example-app", "tag": "v1.1.0", "commit": "0123456789abcdef0123456789abcdef01234567"}
{"action": "upload_asset", "repository": "example-org/example-app", "tag": "v1.1.0", "asset": "example-app.flatpak", "size": 52428800}
{"action": "unnamed", "repository": "example-org/example-app", "tag": "made-on-github"}
{"action": "done", "applied": false, "failures": 0}
```

| `action` | Meaning |
| :--- | :--- |
| `ok` (a release) | GitHub has the release and its tag is at the same commit. |
| `ok` (a file) | GitHub's release has the file with the same size, and with the same SHA-256 when `verified` is `sha256`. `verified` is `size` when GitHub reports no digest for the file: then only the size was compared and no checksum is claimed. |
| `create_release` | GitHub does not have the release and has its commit. |
| `upload_asset` | GitHub's release does not have the file. |
| `differs` | On GitHub the tag points at another commit (`forgejo` and `github` hold the two; the files are then not compared), the release is a draft, or a file of that name has another size or checksum. It is reported and never replaced, and the run fails. |
| `unnamed` | A release GitHub has that is not one of the Forgejo releases copied here, or a file GitHub has that Forgejo's release has not. It is printed and never touched. |
| `error` | A side could not be read, or GitHub does not have the commit of the tag. |

To compare a checksum the plan reads the file from Forgejo; nothing of it is kept.

`apply` makes every `create_release` and then sends every `upload_asset`:

- The release is created with the tag at the full hash of the commit the tag has on Forgejo. Before that the
  program asks GitHub for the commit. When GitHub does not have it, the line is an `error` with
  `publish the branch first`, and no tag, release or file is made for that release.
- Each file is read from Forgejo into a temporary file in a private directory of the run, which is removed when
  the run ends, also after a failure. No file is kept.
- After a file is sent, GitHub's own record of it is read back: its size is held against what Forgejo sent, and
  its SHA-256 against the digest GitHub reports. The line says which was proven (`"verified": "sha256"` or
  `"size"`). A file that does not prove equal is a failure; it is left as it is, and the next plan shows it as
  `differs`.

A second run after a complete apply prints `ok` only.

## When nothing is done

The run changes nothing and fails when a repository is not named as `owner/name`, is named twice, or names no
tag pattern. A repository that cannot be read on either side is reported as an error; the others go on. The run
fails at its end when anything was refused, could not be read, differs or could not be made.

## What it does not do

It never deletes or replaces a release, a tag or a file, on either side, and never changes a release GitHub
already has (a title or notes edited later on Forgejo are not compared). It writes nothing to Forgejo and runs no
`git`. It never makes a tag at a commit GitHub does not have. It leaves out a draft on Forgejo, a tag no pattern
matches and a link attached to a release (a link is not a file). It copies no branch (that is `github_publish`)
and no package of a registry.
