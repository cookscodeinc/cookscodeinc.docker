# Image mirror (entry point `image_mirror`)

Pinned container images kept in Forgejo's container registry. Builds and hosts then take their base images from
this host: fast, offline-capable, and fixed by digest, so an upstream change or outage cannot change or break a
build. The local CI needs it: its jobs have no internet access and never reach the public registries.

It is the container counterpart of the [file mirror](file-mirror.md) and shares its reader account.

## How it works

Each entry of `forgejo_image_mirrors` is one image tag:

```yaml
forgejo_image_mirrors:
  - owner: example                 # an existing organization
    name: base-image
    tag: "1.2.3-1"
    source: registry.example/group/base-image      # no tag here
    digest: "sha256:<64 hex characters>"           # as the publisher lists it for that tag
```

On every run, for each image:

1. If the registry already holds `<owner>/<name>:<tag>` with the pinned digest, nothing changes. If it holds
   another image there, the run stops: a stored tag is never overwritten. A new image always gets a new tag.
2. Otherwise the free space on `forgejo_image_mirror_free_path` is checked, and the image is copied from
   `source@digest` with `skopeo copy --all` (plus `--preserve-digests` when the installed skopeo has it; Debian 12's
   does not): every platform of the image, with the digests
   unchanged, so the digest the registry reports for the tag is the one the publisher lists.
3. The tag is read back and its digest must equal the pinned one, or the run stops.
4. The file mirror's restricted read-only account (`forgejo_file_mirror_username`, password in the root-only file
   `forgejo_file_mirror_credential`) is created if missing and added to the read-only team
   (`forgejo_file_mirror_team`, packages only) in each owner organization. The run proves it can read every image.

## An image of your own, built here

```yaml
forgejo_image_mirrors:
  - owner: example
    name: tool
    tag: "1.0.0-0123456"           # holds the first seven characters of the commit
    build:
      repository: example/tool-image                        # on this Forgejo
      commit: "0123456789abcdef0123456789abcdef01234567"
      python: "python3.12"                                 # optional; default python3
      files: "{{ forgejo_file_mirrors | selectattr('package', 'match', 'example-') | list }}"   # optional
```

When the registry lacks the tag, the repository is fetched at that commit into a folder of its own, and
`make build ENGINE=docker PYTHON=<python> IMAGE=... VERSION=<tag>` runs there **as root on this host, with internet access**: list only
repositories you trust. The repository's Makefile has to make `IMAGE:VERSION` with that target; Docker, git, make and
what the Makefile needs (for an execution environment: Python 3.11 or newer with venv, named in `python` when the
host's own is older) have to be on the host; the run names what is missing before it fetches anything. The result is
copied into the registry and the folder is removed. A run that finds the tag builds nothing.

`files` are entries of the [file mirror](file-mirror.md). The build then gets them from this Forgejo, checked against their SHA-256, in a folder that
`make` is told as `FILES=<folder>`, and what the repository fetches itself from there needs no other site.

For the newest code write its commit and a new tag. A build is not repeatable to the byte, so there is no digest to
pin beforehand; the run reports the one it stored.

## The sign-in

Credentials reach skopeo in a file only its owner can read, inside a folder of `forgejo_file_mirror_work_dir`
that is removed when the run ends; they are never on a command line or in the output.

Hosts pull an image as

```
127.0.0.1:<forgejo_http_port>/<owner>/<name>:<tag>
```

signed in as the reader. The registry is served over plain HTTP on loopback, so a client has to allow that for
this address (for example `--tls-verify=false` with Podman and skopeo). When `forgejo_external_url` is a name, the
registry sends every client there for its sign-in, this entry point's skopeo too: the host has to reach the name and
trust its certificate ([addresses.md](addresses.md)).

## Finding the digest

Use the digest the publisher shows for the tag (the registry's version list, or the release notes). It is the
digest of the tag's manifest, the value after `@` in `image@sha256:...`. Record where it came from in a comment
next to the entry. Never take it from a copy you pulled yourself.

## A newer image

Add a new entry with the new tag and digest (keep the old entry while anything still uses it), run again, then
point its users at the new tag.

## Removing an image

The entry point never deletes. Remove the entry from the list, then delete the tag in Forgejo
(the package's page in the owner's Packages).

## Not covered yet

Machines other than the Forgejo host need a way to reach the registry over the LAN; see
[packages.md](packages.md), "Still to design". Guests on a guarded network pull through a
[guest relay](guest-relay.md) at Forgejo's own address, with an account of their own
([package-reader.md](package-reader.md)).
