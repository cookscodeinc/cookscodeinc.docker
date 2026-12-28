# Package readers (entry point `package_reader`)

A read-only sign-in of its own for each client of Forgejo's package registry: a guest behind a
[guest relay](guest-relay.md), or later another machine on the LAN. With it a client pulls the mirrored container
images ([image-mirror.md](image-mirror.md)) and files ([file-mirror.md](file-mirror.md)) and can do nothing else.

One account per client, instead of handing out the mirror's own reader: a client's access can be withdrawn or
replaced without touching any other client, and a credential that sits inside a guest is never the one the host's
mirrors depend on.

Run it on the host that runs Forgejo.

## What each listed client gets

```yaml
forgejo_package_readers:
  - name: test-vm               # at most 20 letters, digits, dots, dashes, underscores
    owners: [example]           # the organizations whose packages it may read
    repositories: [example/app] # optional: repositories whose code it may read, too
```

- a restricted Forgejo account `<forgejo_package_reader_prefix><name>` (`pkg-test-vm`); restricted accounts see only
  what they are given;
- membership of the read-only packages team (`forgejo_file_mirror_team`, the same team the mirrors use: packages
  only, read only) in **exactly** the listed organizations. On every run membership of that team in any other
  organization is removed;
- with `repositories`: read access, as a collaborator, to the code of **exactly** those, for a client that also
  fetches code (AWX, for example). A repository that is no longer listed is taken from it;
- its password, a random value made on the host, in
  `<forgejo_package_reader_credential_dir>/<name>/password` (root only, 0600). It is never printed or logged.

Every run proves the account is restricted, can list the packages of each listed organization and read each listed repository, or the run stops.

## Using it on a client

The account signs in to the registry with its name and that password (HTTP basic authentication), for example in a
containers auth file for Podman, skopeo and buildah:

```json
{"auths": {"<registry address the client uses>": {"auth": "<base64 of name:password>"}}}
```

For container images the registry address a client uses has to be Forgejo's own address (its `ROOT_URL` host and
port), because the registry sends clients there for the sign-in token; a guest behind a guest relay forwards that
address to the relay ([guest-relay.md](guest-relay.md), "In the guest").

Getting the password from the host's root-only file into the client is the job of the play that manages the client
(it reads the file as root with `no_log` and writes the client's auth file with mode 0600). Nothing else should read
the file.

## Removing or replacing a client's access

```yaml
forgejo_package_readers:
  - name: test-vm
    state: absent
```

deletes the account and its credential folder. To replace a password, run once with `state: absent` and once without;
the client then needs the new password delivered again.

The entry point never touches the mirror's own reader (`forgejo_file_mirror_username`) or the administrator; a
client whose account name would equal either is refused.

## Recovering

- "The account … exists without …/password; recover by hand" or the reverse: the account and its file no longer
  match (for example the file was deleted). Run once with `state: absent` for that client, then again without.

## Not covered

- Rotation on a timer: a password changes only when the client is removed and added again.
- The read-only LAN front for other machines ([packages.md](packages.md), "Still to design", item 1). Guests reach
  the registry through a guest relay today.
