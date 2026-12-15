# File mirror (entry point `file_mirror`)

Pinned files (installer ISOs, drivers, other downloads that rarely change) kept in Forgejo's generic package
registry. Every later download comes from this host: fast, offline-capable, and checked against a pinned SHA-256,
so an upstream change, outage or bot check cannot break a build.

## How it works

Each entry of `forgejo_file_mirrors` is one file:

```yaml
forgejo_file_mirrors:
  - owner: example                 # an existing organization
    package: virtio-win
    version: "0.1.302"
    file: virtio-win.iso
    sha256: "<64 hex characters>"
    url: "https://fedorapeople.org/groups/virt/virtio-win/direct-downloads/archive-virtio/virtio-win-0.1.302-1/virtio-win-0.1.302.iso"
  - owner: example
    package: some-installer
    version: "2026.1"
    file: installer.iso
    sha256: "<64 hex characters>"
    source: /var/lib/hand-downloads/installer.iso   # downloaded by a person, see below
```

On every run, for each file:

1. If the registry already holds `<owner>/<package>/<version>/<file>` with the pinned SHA-256, nothing changes.
   If it holds a different file there, the run stops: a stored version is never overwritten. A new file always
   gets a new version.
2. Otherwise the file comes from `url` (downloaded with a plain client into `forgejo_file_mirror_work_dir`; some
   sites' bot checks refuse browser-like clients) or from `source` (a file already on this host). It must match
   the pinned SHA-256, or nothing is uploaded.
3. It is uploaded with the administrator login (`forgejo_admin_username` / `forgejo_admin_password`, from the
   Vault) and read back to confirm the stored SHA-256. A URL download is removed from the work folder afterwards;
   a `source` file is never touched.
4. The restricted read-only account `forgejo_file_mirror_username` is created once (password generated and kept
   in `forgejo_file_mirror_credential`, root only, mode 0600) and added to a read-only team
   (`forgejo_file_mirror_team`, packages only) in each owner organization. The run proves it can see every file.

Hosts download a file from

```
http://127.0.0.1:<forgejo_http_port>/api/packages/<owner>/generic/<package>/<version>/<file>
```

signed in as the reader (for example `cookscodeinc.utils.downloader` with its optional login settings), and check
the same SHA-256. The whole server requires a sign-in to view, so the reader is needed even for a public
organization.

## Runbook: adding a file someone has to download by hand

Some vendors only serve a file through a web form (Microsoft's evaluation ISOs, for example). That one download
is the only manual step; write it down so anyone can repeat it:

1. Download the file from the vendor's official page. Record the page, the choices made and the exact file name.
2. Copy it onto the Forgejo host into a folder only root can change, for example `/var/lib/hand-downloads/`.
3. Compute its hash: `sha256sum <file>`. Where the vendor publishes a hash, compare them.
4. Add an entry with `source:` (the path), the file name, a `version` that names the release (the build number,
   for example) and the `sha256`. Record the page and choices in a comment next to the entry.
5. Run the `file_mirror` entry point. Afterwards the hand-downloaded copy can be deleted; the registry is the copy
   every host uses.

For a newer release: download it, add a new entry with a new `version` (keep the old entry while anything still
uses it), run again, then point its users at the new version.

## Not covered yet

Machines other than the Forgejo host (a PXE server, for example) need a way to reach the registry over the LAN.
That read-only LAN front is still to be designed ([packages.md](packages.md), "Still to design").
