# forgejo role: ci_image entry point

Builds a list of CI images on a CI guest. Each image is a base image plus version-pinned, checksum-verified
toolchains, installed with `--network none` and proven by a smoke test. Bases are never changed, and a failed build
leaves nothing behind.

The role runs against the guest (Docker, `become`). Downloads happen on the controller, into an operator-owned
cache, and are verified again on the guest. Reach the guest first, for example with
`cookscodeinc.ai.ci_guest_identity` (`tasks_from: connect`).

A base the guest does not have can come from a registry, pinned by digest (`from_pull`, for example the official
ROS 2 image). The controller pulls it, tags it with the image's `from` name and saves it in the cache; the guest
loads that archive, and it must be the same image as the controller's ("The same image" below). The guest never reaches
a registry.

## Lifecycle

`forgejo_ci_image_state` applies to every listed image; while it is `present`, an image's own `state` can retire it.

- `present`: if an image exists and passes its smoke test, nothing changes. Otherwise the role imports its pinned
  base if needed, stages the downloads and installers in a root-only directory, runs them in a container from the
  base without network, commits the image and runs the smoke test again. Installers run as root, like a Dockerfile `RUN`; a base
  that declares another default user (the GNOME runtime images use `build`) keeps it in the committed image. On failure it removes only the new tag
  (and an unproven imported base).
- `absent`: removes only the image tag (Docker refuses while a container uses it), plus a base the role imported
  when no present image still uses it, and any leftover build container or staging directory.
- `teardown`: `absent`, plus the image's toolchain downloads and saved base archive in the controller cache, the
  controller's copy of the pinned base, and the cache directory when it is then empty.

## Cleanup: the list plus one previous version

After every present run the guest keeps the images and bases of the current list plus those of the previous run, and
removes only images an earlier run of this role recorded as created by it: the images it built and the bases it
imported (`from_pull`). The controller does the same for the bases it pulled. A tag this role never recorded is never
touched, even in a repository it builds into (a tag made by hand that workflows still use, for example), nor a base
the role did not import, nor any image in another repository, nor untagged layers. Docker refuses an image a
container still uses: it is reported and kept until the next run. The record is kept in `forgejo_ci_image_record_dir`
(`applied.json` on the guest, `applied-controller.json` on the controller): the applied list and `created`, the images
this role made that are still there. A record from before `created` existed counts only its own list as created. To
roll back, put the previous tag back in the list; to keep everything, set `forgejo_ci_image_retain: false`.

Workflows name their images directly (`container: image:`), so an image a workflow still uses must stay in the list
or be one the role never recorded.

## A second CI guest

A guest with a runner of its own needs the same images. Give it the same list and name the first guest in
`forgejo_ci_image_copy_from`: every listed base and image the first guest has and this one lacks is copied from Docker to
Docker over the controller's SSH logins, without a file on the way, and must then be the same image ("The same image"
below). What the first guest does not have yet is built or imported here as usual, and each image still has to pass its
smoke test. This is also how a base made by hand (no `from_pull`) reaches the second guest.

`forgejo_ci_image_copy_extra` copies images outside the list, for example the one a runner label names.
`forgejo_ci_image_exclude` leaves listed images out on this guest, for example those only a privileged runner uses.
Both guests need `ci_guest_identity/connect` earlier in the same play, and their administrator needs `sudo` without a
password.

```yaml
forgejo_ci_image_copy_from: "ci-runner-1"
forgejo_ci_image_copy_extra: ["registry.example.invalid/tools/default:1.0"]
forgejo_ci_image_exclude: ["example/ci-flatpak:1"]
```

## The same image

After an import or a copy the role compares three things between the two Dockers, and removes the new image when one differs:

- the layers (the content hash of each, in order) and the platform (OS/architecture);
- the image's own settings, each only when it is set: `User`, `ExposedPorts`, `Env`, `Entrypoint`, `Cmd`, `Volumes`,
  `WorkingDir`, `Labels` and `StopSignal` (the OCI image config), and `Healthcheck`, `Shell` and `OnBuild` (Docker's own).

The two Dockers may have different versions or image stores. Not compared, because they differ between those for the same
image: the image ID, and the fields that describe a container and that old versions print for an image too (`Hostname`,
`Domainname`, `AttachStdin`, `AttachStdout`, `AttachStderr`, `Tty`, `OpenStdin`, `StdinOnce`, `Image`, `NetworkDisabled`,
`MacAddress`, `StopTimeout`).

## Toolchains

Each item of an image's `toolchains` names one of the role's installers (`files/installers/<name>.sh`):

| Name | Download | Installs | Smoke test |
| :--- | :--- | :--- | :--- |
| `rust` | official standalone `rust-<version>-<target>.tar.xz` | rustc, cargo, std, clippy, rustfmt in `/opt/rust`, linked into `/usr/local/bin` | versions of rustc, cargo, clippy, rustfmt |
| `rust-std` | official standalone component `rust-std-<version>-<target>.tar.xz` (same dist date as the image's Rust) | one more compilation target in the sysroot of the image's `rustc` (from the base image or an earlier `rust` toolchain in the list); refuses a version that is not the image's Rust. A cross target usually also needs its linker, for example Debian's MinGW-w64 as `debian-package` toolchains | `rustc --version` and the sysroot's targets; list the target name in the image's `smoke_checks` |
| `actionlint` | official `actionlint_<version>_linux_amd64.tar.gz` | `actionlint` in `/usr/local/bin` | `actionlint -version` |
| `hadolint` | official `hadolint-linux-x86_64` binary | `hadolint` in `/usr/local/bin` | `hadolint --version` |
| `git-cliff` | official `git-cliff-<version>-<target>.tar.gz` | `git-cliff` in `/usr/local/bin` | `git-cliff --version` |
| `flatpak-source` | a source archive a Flatpak manifest lists (`url`, `sha256`) | the archive at `/opt/flatpak-sources/downloads/<sha256>/<file>`, for `flatpak-builder --extra-sources=/opt/flatpak-sources` (the CI proxy never allows GitHub, so such sources come with the image) | the file is listed (`version` appears in its name) |
| `msys2-package` | one MSYS2 package `<name>-<version>-any.pkg.tar.zst` from `https://repo.msys2.org/mingw/<environment>/`, with the SHA-256 from that environment's repository database (`<environment>.db`) | unpacked under `/opt/msys2` with its environment folder (for example `/opt/msys2/ucrt64`), for cross-building Windows programs on Linux: Debian's `pkg-config` reads its `.pc` files with `PKG_CONFIG_SYSROOT_DIR=/opt/msys2`. Refuses a package with files outside an environment folder. pacman does not run, so the list must hold every dependency, and pacman's install hooks (`usr/share/libalpm`: compiled GLib schemas, the gdk-pixbuf loader cache, icon caches) are skipped: a bundling step that needs them does them itself. The image needs `zstd` as a `debian-package` | `/opt/msys2/packages.list` names the package with its `version` |
| `mingw-autotools` | one autotools release archive `<name>-<version>.tar.bz2` (or `.xz`, `.gz`) as the project publishes it, with its generated `configure`, and its published SHA-256 | cross-built for Windows with Debian's MinGW-w64 UCRT compiler (`--host=x86_64-w64-mingw32ucrt`, shared libraries, no Python bindings) and installed under `/opt/msys2/ucrt64` with the prefix `/ucrt64`, beside the `msys2-package` libraries it builds against, which must be listed before it. For libraries MSYS2 has only in older versions (for example libimobiledevice 1.4.0, whose `afcclient` MSYS2's 1.3.0 lacks). libtool's `.la` files are left out, so later builds link through `pkg-config`. Refuses an archive with files outside `<name>-<version>/`. The compilers are passed by name (`CC=x86_64-w64-mingw32ucrt-gcc`, `CXX=x86_64-w64-mingw32ucrt-g++`), so a missing one stops the build instead of configure falling back to the Linux compiler. Windows library names ignore case, so a project's `-lIphlpapi` finds MinGW-w64's `libiphlpapi.a` through links with the first letter capitalised (this build only), and a static-only result (libtool could not make the DLL) stops the build. The image needs `make` and both compilers (`gcc-mingw-w64-ucrt64`, `g++-mingw-w64-ucrt64`) | `/opt/msys2/packages.list` names it with its `version` |
| `example-app` | a example-app release's command line, `example-app-<version>-x86_64-linux-gnu.tar.xz`, from the local Forgejo (`<forgejo>/cookscodeinc/example-app/releases/download/v<version>/…`), with the SHA-256 from the release's `.sha256` (example-app's CI writes both) | `example-app` in `/usr/local/bin` and its licence files in `/usr/local/share/doc/example-app-<version>`, so the image's builds make MSIs in the same job (example-app-2, example-app-3). It needs `wixl` in the image too (for example Debian's as a `debian-package`; add an MSI-building smoke check to the image). example-app's releases are private: list it with `private: true` | `/usr/local/share/doc` lists `example-app-<version>` and `command -v example-app` finds it |
| `debian-package` | one `.deb` from the base image's distribution archive, pinned by a snapshot URL (for example `https://snapshot.debian.org/archive/debian/<time>/pool/...`), with the SHA-256 from that snapshot's `Packages` index | staged, then installed together with every other staged package by one offline `apt-get install` before the other installers run (they may need them, for example `xz` on a slim base); the list must include every dependency the base lacks | `dpkg-query` lists the `version` |

### Private toolchains

A toolchain with `private: true` (example-app's, whose repository is private) is downloaded on the controller as a
read-only Forgejo account: `forgejo_ci_image_private_username`, whose password the run reads (with become, never
logged) from the root-only file `forgejo_ci_image_private_password_file` on the inventory host
`forgejo_ci_image_private_host`. ansible-config uses the local Flatpak mirror's account, which already reads the
company's release files (decided). Its URL may be the local Forgejo on the controller's loopback
(`http://127.0.0.1:<port>/`), which no other toolchain may use. The checksum decides as for every download.

Each toolchain's `checksum` uses the `ansible.builtin.get_url` form, `<algorithm>:<hex digest>` with `sha256`,
`sha384` or `sha512` (a bare digest means `sha256`). Take it from what the publisher releases (its checksum file
or release page), never from a file you downloaded yourself, and keep the source URL next to it. The download
is verified on the controller and again on the guest with the same algorithm.

An image's `smoke_checks` add checks for what its base already provides (each: `command`, `expect`).
Every image is also checked for the commands the standard CI workflow runs (`forgejo_ci_image_required_commands`), one
`command -v` per name: `/bin/sh` on Debian and Ubuntu is dash, whose `command -v a b c` prints only the first name
and still exits 0, so never list several names in one smoke check. An image that runs another workflow lists its
own `required_commands` instead (the Flatpak build image needs `flatpak-builder`, not `make`).

## Example

```yaml
forgejo_ci_image_images:
  - name: "example/ci-python311:base-rust1100"
    from: "example/ci-python311:base"
    toolchains:
      - name: "rust"
        version: "1.100.1"
        url: "https://static.rust-lang.org/dist/2026-11-27/rust-1.100.1-x86_64-unknown-linux-gnu.tar.xz"
        file: "rust-1.100.1-x86_64-unknown-linux-gnu.tar.xz"
        # sha256 published by the Rust project (channel-rust-1.100.1.toml, xz_hash)
        checksum: "sha256:cf0d1dc00dbccc0bc63ec0bdb3da8bafe3e969cb3fbfa36dc5e6205467a50fea"
    smoke_checks:
      - command: "node --version"
        expect: ["v24.23.0"]
  - name: "example/ci-ros2:lyrical"
    from: "example/ros-base:lyrical"
    from_pull: "ros:lyrical-ros-base-resolute@sha256:<digest>"
    smoke_checks:
      - command: "colcon --help"
        expect: ["usage: colcon"]
```

## Role Variables

| Variable | Type | Description | Default |
| :--- | :--- | :--- | :--- |
| `forgejo_ci_image_state` | str | `present`, `absent` or `teardown` for every listed image. | `present` |
| `forgejo_ci_image_images` | list | Images: `name`, `from`, optional `from_pull`, `toolchains` (`name`, `version`, `url`, `file`, `checksum`), `smoke_checks` (`command`, `expect`), optional `required_commands`, `state`. | `[]` (required) |
| `forgejo_ci_image_required_commands` | list | Commands every image must provide for the standard CI workflow, each checked on its own. | `["python3", "git", "make", "useradd", "runuser"]` |
| `forgejo_ci_image_cache_dir` | str | Controller download cache (toolchains and saved bases). | `~/.cache/cookscodeinc-ci-toolchains` |
| `forgejo_ci_image_stage_dir` | str | Root-only staging directory on the guest. | `/var/lib/cookscodeinc-ci-images/stage` |
| `forgejo_ci_image_build_container` | str | Temporary build container name. | `cookscodeinc-ci-image-build` |
| `forgejo_ci_image_docker_command` | str | Docker CLI on the guest. | `/usr/bin/docker` |
| `forgejo_ci_image_controller_docker_command` | str | Docker CLI on the controller (`from_pull` only). | `/usr/bin/docker` |
| `forgejo_ci_image_controller_docker_become` | bool | Run the controller's Docker CLI with become. | `true` |
| `forgejo_ci_image_exclude` | list | Names in the list this guest leaves out (treated as absent). | `[]` |
| `forgejo_ci_image_copy_from` | str | Inventory name of another CI guest whose images are copied here instead of being built again. | `""` |
| `forgejo_ci_image_copy_extra` | list | Images outside the list to copy from that guest too. | `[]` |
| `forgejo_ci_image_retain` | bool | After a present run, keep the current list plus the previous run's images and bases (one rollback version) and remove the older tags of the images it builds and the bases it imported (never a base it did not import), on the guest and the controller. | `true` |
| `forgejo_ci_image_record_dir` | path | Root-only directory (guest and controller) with the list the previous run applied. | `/var/lib/cookscodeinc-ci-images/record` |

