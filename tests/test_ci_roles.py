# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline checks for the forgejo role's ci_guest_identity and ci_image entry points."""

import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ENTRIES = ("ci_guest_identity", "ci_image")
ROLE = ROOT / "roles/forgejo"


def load(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("entry", ENTRIES)
def test_entry_point_has_its_settings_and_states(entry: str) -> None:
    """The forgejo role's entry point exists, has an argument spec, and present / absent / teardown dispatch."""
    specs = load(ROLE / "meta/argument_specs.yml")["argument_specs"]
    assert entry in specs
    options = specs["main"]["options"]
    assert options[f"forgejo_{entry}_state"]["choices"] == ["present", "absent", "teardown"]
    defaults = load(ROLE / "defaults/main.yml")
    for name, spec in options.items():
        if name.startswith(f"forgejo_{entry}_") and "default" in spec:
            assert spec["default"] == defaults[name], name
    main = (ROLE / "tasks" / f"{entry}.yml").read_text(encoding="utf-8")
    assert f"{entry}/state/install.yml" in main and f"{entry}/state/uninstall.yml" in main
    assert '["absent", "teardown"]' in main


def test_no_machine_specific_values_in_the_ci_parts() -> None:
    """The CI parts of the forgejo role carry no hosts, addresses, UUIDs or home paths; those belong in the inventory."""
    banned = ("192.168.", "10.0.0.", "/home/")
    for entry in ("ci_runner", "ci_image", "ci_guest_identity", "ci_read_credentials", "admin_session"):
        paths = [ROLE / "tasks" / f"{entry}.yml", ROLE / "docs" / f"{entry}.md"]
        for kind in ("tasks", "files", "templates"):
            paths += [p for p in (ROLE / kind / entry).rglob("*") if p.is_file()]
        for path in paths:
            text = path.read_text(encoding="utf-8")
            for word in banned:
                assert word not in text, f"{path.relative_to(ROOT)}: {word}"


def test_installers_match_the_argument_spec() -> None:
    """Every supported toolchain has an installer and a smoke test, and nothing else is accepted."""
    role = ROOT / "roles/forgejo"
    installers = {p.stem for p in (role / "files/ci_image/installers").glob("*.sh")}
    checks = load(role / "vars/main.yml")["__forgejo_ci_image_installers"]
    spec = load(role / "meta/argument_specs.yml")["argument_specs"]["main"]["options"]
    toolchains = spec["forgejo_ci_image_images"]["options"]["toolchains"]["options"]
    assert installers == set(checks) == set(toolchains["name"]["choices"])
    for check in checks.values():
        assert any("{version}" in item for item in check["expect"])


def fake_rust_tarball(tmp: Path, version: str) -> Path:
    """A tarball shaped like an official Rust standalone installer, with fake tools."""
    name = f"rust-{version}-x86_64-unknown-linux-gnu"
    top = tmp / name
    top.mkdir()
    (top / "install.sh").write_text(
        "#!/bin/sh\nset -eu\nprefix=\nfor a; do case $a in --prefix=*) prefix=${a#--prefix=};;"
        " --components=*) echo \"$a\" > \"$prefix.components\";; esac; done\n"
        "mkdir -p \"$prefix/bin\"\n"
        f"printf '#!/bin/sh\\necho rustc {version}\\n' > \"$prefix/bin/rustc\"\n"
        f"printf '#!/bin/sh\\nif [ \"$1\" = clippy ]; then echo clippy 0.1; else echo cargo {version}; fi\\n'"
        " > \"$prefix/bin/cargo\"\n"
        "printf '#!/bin/sh\\necho rustfmt 1.8\\n' > \"$prefix/bin/rustfmt\"\n"
        "chmod +x \"$prefix\"/bin/*\n",
        encoding="utf-8",
    )
    (top / "install.sh").chmod(0o755)
    tarball = tmp / f"{name}.tar.xz"
    with tarfile.open(tarball, "w:xz") as archive:
        archive.add(top, arcname=name)
    shutil.rmtree(top)
    return tarball


def test_install_toolchains_runs_offline_without_root(tmp_path: Path) -> None:
    """The staged layout the role builds installs Rust through the driver script."""
    ctx, opt, bin_dir, work = (tmp_path / d for d in ("ctx", "opt", "bin", "work"))
    for folder in (ctx / "installers", opt, bin_dir, work):
        folder.mkdir(parents=True)
    tarball = fake_rust_tarball(ctx, "1.100.1")
    files = ROOT / "roles/forgejo/files/ci_image"
    shutil.copy(files / "install-toolchains.sh", ctx)
    shutil.copy(files / "installers/rust.sh", ctx / "installers")
    (ctx / "toolchains.list").write_text(f"# name file\n\nrust {tarball.name}\n", encoding="utf-8")
    env = dict(os.environ, CTX=str(ctx), OPT=str(opt), BIN=str(bin_dir), WORK=str(work))
    result = subprocess.run(
        ["sh", str(ctx / "install-toolchains.sh")], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for line in ("rustc 1.100.1", "cargo 1.100.1", "clippy", "rustfmt"):
        assert line in result.stdout
    components = (opt / "rust.components").read_text(encoding="utf-8")
    assert "rust-std-x86_64-unknown-linux-gnu" in components
    assert {p.name for p in bin_dir.iterdir()} == {"rustc", "cargo", "rustfmt"}
    assert not (work / "rust-src").exists()


def fake_rust_std(tmp: Path, version: str, rustc_version: str) -> tuple[Path, Path, dict[str, str]]:
    """A component tarball shaped like an official rust-std one, plus a fake rustc with its own sysroot."""
    target = "x86_64-pc-windows-gnu"
    ctx, bin_dir, work, sysroot = (tmp / d for d in ("ctx", "bin", "work", "sysroot"))
    for folder in (ctx / "installers", bin_dir, work, sysroot):
        folder.mkdir(parents=True)
    (bin_dir / "rustc").write_text(
        f"#!/bin/sh\ncase $1 in --version) echo 'rustc {rustc_version} (abc 2026-11-25)';;"
        f" --print) echo '{sysroot}';; esac\n",
        encoding="utf-8",
    )
    (bin_dir / "rustc").chmod(0o755)
    name = f"rust-std-{version}-{target}"
    top = tmp / name
    top.mkdir()
    (top / "install.sh").write_text(
        "#!/bin/sh\nset -eu\nprefix=\nfor a; do case $a in --prefix=*) prefix=${a#--prefix=};;"
        " --components=*) echo \"$a\" > \"$prefix/components\";; esac; done\n"
        f"mkdir -p \"$prefix/lib/rustlib/{target}/lib\"\n",
        encoding="utf-8",
    )
    (top / "install.sh").chmod(0o755)
    with tarfile.open(ctx / f"{name}.tar.xz", "w:xz") as archive:
        archive.add(top, arcname=name)
    shutil.rmtree(top)
    files = ROOT / "roles/forgejo/files/ci_image"
    shutil.copy(files / "install-toolchains.sh", ctx)
    shutil.copy(files / "installers/rust-std.sh", ctx / "installers")
    (ctx / "toolchains.list").write_text(f"rust-std {name}.tar.xz\n", encoding="utf-8")
    env = dict(os.environ, CTX=str(ctx), WORK=str(work), PATH=f"{bin_dir}:{os.environ['PATH']}")
    return ctx, sysroot, env


def test_rust_std_adds_a_target_to_the_existing_rust(tmp_path: Path) -> None:
    """rust-std installs one target's component into the sysroot of the rustc already in the image."""
    ctx, sysroot, env = fake_rust_std(tmp_path, "1.100.1", "1.100.1")
    result = subprocess.run(
        ["sh", str(ctx / "install-toolchains.sh")], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "rust-std 1.100.1 x86_64-pc-windows-gnu" in result.stdout
    assert (sysroot / "lib/rustlib/x86_64-pc-windows-gnu/lib").is_dir()
    assert (sysroot / "components").read_text(encoding="utf-8").strip() == (
        "--components=rust-std-x86_64-pc-windows-gnu"
    )
    assert list((tmp_path / "work").iterdir()) == []


def test_rust_std_refuses_another_rust_version(tmp_path: Path) -> None:
    """A component for another Rust version would not load; the installer stops before touching the sysroot."""
    ctx, sysroot, env = fake_rust_std(tmp_path, "1.100.1", "1.99.0")
    result = subprocess.run(
        ["sh", str(ctx / "install-toolchains.sh")], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert "rust-std 1.100.1 does not match rustc 1.99.0" in result.stderr
    assert list(sysroot.iterdir()) == []


def program_release(tmp: Path, file: str, members: dict[str, str]) -> tuple[Path, dict[str, str]]:
    """A tarball shaped like a program's release, staged with the program-archive installer."""
    ctx = tmp / "ctx"
    (ctx / "installers").mkdir(parents=True)
    with tarfile.open(ctx / file, "w:xz") as archive:
        for name, text in members.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755 if name.endswith("/hello-tool") else 0o644
            archive.addfile(info, io.BytesIO(data))
    files = ROOT / "roles/forgejo/files/ci_image"
    shutil.copy(files / "install-toolchains.sh", ctx)
    shutil.copy(files / "installers/program-archive.sh", ctx / "installers")
    (ctx / "toolchains.list").write_text(f"program-archive {file}\n", encoding="utf-8")
    env = dict(os.environ, CTX=str(ctx), BIN=str(tmp / "bin"), DOC=str(tmp / "doc"), WORK=str(tmp))
    return ctx, env


def test_program_archive_installs_the_program_and_its_licence_files(tmp_path: Path) -> None:
    """The command line goes to BIN, its licence files to DOC/<program>-<version>, which the smoke check finds."""
    top = "hello-tool-0.9.0-x86_64-linux-gnu"
    ctx, env = program_release(tmp_path, f"{top}.tar.xz", {
        f"{top}/hello-tool": "#!/bin/sh\necho hello-tool\n",
        f"{top}/LICENSE.md": "licence",
        f"{top}/THIRD-PARTY-NOTICES.md": "notices",
    })
    result = subprocess.run(
        ["sh", str(ctx / "install-toolchains.sh")], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    program = tmp_path / "bin/hello-tool"
    assert program.is_file() and os.access(program, os.X_OK)
    doc = tmp_path / "doc/hello-tool-0.9.0"
    assert sorted(p.name for p in doc.iterdir()) == ["LICENSE.md", "THIRD-PARTY-NOTICES.md"]
    check = load(ROOT / "roles/forgejo/vars/main.yml")["__forgejo_ci_image_installers"]["program-archive"]
    assert "-{version}" in check["expect"] and "ls /usr/local/share/doc" in check["command"]


@pytest.mark.parametrize("file, members", [
    ("hello-tool-0.9.0-x86_64-linux-gnu.tar.xz", {"hello-tool-0.9.0-x86_64-linux-gnu/README.md": "no program"}),
    ("other-0.9.0.tar.xz", {"other-0.9.0/hello-tool": "#!/bin/sh\n"}),
    ("other-0.9.0-x86_64-linux-gnu.tar.xz", {"other-0.9.0-x86_64-linux-gnu/hello-tool": "#!/bin/sh\n"}),
])
def test_program_archive_refuses_an_archive_without_its_program(tmp_path: Path, file: str, members: dict[str, str]) -> None:
    """A tarball without its program, or with another name inside, installs nothing."""
    ctx, env = program_release(tmp_path, file, members)
    result = subprocess.run(
        ["sh", str(ctx / "install-toolchains.sh")], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert not (tmp_path / "bin/hello-tool").exists()


def test_private_toolchains_download_with_the_read_only_account() -> None:
    """private: true downloads as the read-only Forgejo account; its password is read with become and never logged,
    and only a private toolchain may use the local Forgejo over http on loopback."""
    tasks = load(ROOT / "roles/forgejo/tasks/ci_image/state/install.yml")
    reads = [t for t in tasks if "Read the password" in t["name"]]
    assert len(reads) == 1 and "selectattr(\"private\")" in reads[0]["when"]
    slurp = [t for t in reads[0]["block"] if "ansible.builtin.slurp" in t][0]
    assert slurp["no_log"] is True and slurp["become"] is True
    assert slurp["delegate_to"] == "{{ forgejo_ci_image_private_host | default('localhost', true) }}"
    downloads = [t for t in tasks if t["name"].startswith("Download each toolchain")][0]["block"]
    public, private = [t for t in downloads if "ansible.builtin.get_url" in t]
    assert "url_password" not in public["ansible.builtin.get_url"]
    assert public["when"] == "not (item.private | default(false))"
    assert private["when"] == "item.private | default(false)"
    assert private["ansible.builtin.get_url"]["force_basic_auth"] is True
    assert private["ansible.builtin.get_url"]["checksum"] == public["ansible.builtin.get_url"]["checksum"]
    checks = "\n".join(c for t in load(ROOT / "roles/forgejo/tasks/ci_image.yml") if "ansible.builtin.assert" in t
                       for c in t["ansible.builtin.assert"]["that"])
    assert "(127[.]0[.]0[.]1|localhost)(:[0-9]+)?/" in checks and 'rejectattr("private", "defined")' in checks
    spec = load(ROOT / "roles/forgejo/meta/argument_specs.yml")["argument_specs"]["ci_image"]["options"]
    for name in ("host", "username", "password_file"):
        assert spec[f"forgejo_ci_image_private_{name}"]["default"] == ""
    images = spec["forgejo_ci_image_images"]["options"]["toolchains"]["options"]
    assert images["private"] == {**images["private"], "type": "bool", "default": False}


def msys2_package(tmp: Path, file: str, members: dict[str, str]) -> tuple[Path, dict[str, str]]:
    """A package shaped like an MSYS2 one (a tar with pacman's metadata files), plus a stand-in zstd.

    The stand-in decompresses by copying, so the "compressed" package is a plain tar: the tests check the
    installer's own logic, not zstd."""
    ctx, bin_dir, root = (tmp / d for d in ("ctx", "bin", "root"))
    for folder in (ctx / "installers", bin_dir):
        folder.mkdir(parents=True, exist_ok=True)
    (bin_dir / "zstd").write_text("#!/bin/sh\nexec cat\n", encoding="utf-8")
    (bin_dir / "zstd").chmod(0o755)
    with tarfile.open(ctx / file, "w") as archive:
        for name, text in {".PKGINFO": "pkgname = x\n", **members}.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    files = ROOT / "roles/forgejo/files/ci_image"
    shutil.copy(files / "install-toolchains.sh", ctx)
    shutil.copy(files / "installers/msys2-package.sh", ctx / "installers")
    (ctx / "toolchains.list").write_text(f"msys2-package {file}\n", encoding="utf-8")
    env = dict(os.environ, CTX=str(ctx), MSYS2_ROOT=str(root), PATH=f"{bin_dir}:{os.environ['PATH']}")
    return ctx, env


def test_msys2_package_unpacks_its_environment_folder(tmp_path: Path) -> None:
    """An MSYS2 package lands under MSYS2_ROOT with its environment folder; pacman's metadata stays out."""
    file = "mingw-w64-ucrt-x86_64-gtk4-4.24.2-1-any.pkg.tar.zst"
    ctx, env = msys2_package(tmp_path, file, {
        "ucrt64/bin/libgtk-4-1.dll": "dll",
        "ucrt64/lib/pkgconfig/gtk4.pc": "prefix=/ucrt64\nVersion: 4.24.2\n",
        # pacman's install hook, as real UCRT64 packages carry (gtk-update-icon-cache, gdk-pixbuf2, glib2): skipped.
        "usr/share/libalpm/hooks/mingw-w64-ucrt-x86_64-gtk-update-icon-cache.hook": "[Trigger]\n",
    })
    result = subprocess.run(
        ["sh", str(ctx / "install-toolchains.sh")], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    root = tmp_path / "root"
    assert (root / "ucrt64/lib/pkgconfig/gtk4.pc").read_text(encoding="utf-8").startswith("prefix=/ucrt64")
    assert (root / "ucrt64/bin/libgtk-4-1.dll").is_file() and not (root / ".PKGINFO").exists()
    assert not (root / "usr").exists()
    listed = (root / "packages.list").read_text(encoding="utf-8")
    check = load(ROOT / "roles/forgejo/vars/main.yml")["__forgejo_ci_image_installers"]["msys2-package"]
    assert all(e.replace("{version}", "4.24.2-1") in listed for e in check["expect"])


@pytest.mark.parametrize("bad", ["usr/bin/evil", "usr/share/evil", "/etc/evil", "ucrt64/../../evil"])
def test_msys2_package_with_files_outside_its_environment_is_refused(tmp_path: Path, bad: str) -> None:
    """A package that would write outside its environment folder is refused before anything is unpacked."""
    file = "mingw-w64-ucrt-x86_64-evil-1.0-1-any.pkg.tar.zst"
    ctx, env = msys2_package(tmp_path, file, {"ucrt64/bin/ok.dll": "dll", bad: "x"})
    result = subprocess.run(
        ["sh", str(ctx / "install-toolchains.sh")], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert not (tmp_path / "root").exists()


CONFIGURE = """#!/bin/sh
# A stand-in configure: records its arguments and the pkg-config settings, writes a Makefile.
printf '%s\\n' "$@" > args.txt
env | grep '^PKG_CONFIG_' | sort > pkg-config.txt
# The extra library folder (the last -L of LDFLAGS) and what it holds while the build runs.
for a; do case "$a" in LDFLAGS=*) ls "${a##* -L}" > case-links.txt;; esac; done
cat > Makefile <<'MAKE'
all:
\tprintf 'built\\n' > tool.exe
install:
\tmkdir -p $(DESTDIR)/ucrt64/bin $(DESTDIR)/ucrt64/lib/pkgconfig
\tcp tool.exe args.txt pkg-config.txt case-links.txt $(DESTDIR)/ucrt64/bin/
\tprintf 'Version: 1.4.0\\n' > $(DESTDIR)/ucrt64/lib/pkgconfig/x.pc
\tprintf 'libtool\\n' > $(DESTDIR)/ucrt64/lib/libx.la
MAKE
"""


def mingw_autotools(tmp: Path, file: str, members: dict[str, str]) -> tuple[Path, dict[str, str]]:
    """A release archive shaped like an autotools project's (one top folder with a configure script)."""
    ctx, root, work, bin_dir, winlibs = (tmp / d for d in ("ctx", "root", "work", "bin", "winlibs"))
    for folder in (ctx / "installers", work, bin_dir, winlibs):
        folder.mkdir(parents=True, exist_ok=True)
    # MinGW-w64's import libraries, named in lower case as Debian ships them, and a stand-in compiler that
    # answers -print-file-name like the real one.
    for lib in ("libws2_32.a", "libiphlpapi.a", "libOle32.a", "libole32.a"):
        (winlibs / lib).write_text("import library\n", encoding="utf-8")
    gcc = bin_dir / "x86_64-w64-mingw32ucrt-gcc"
    gcc.write_text(f'#!/bin/sh\necho "{winlibs}/${{1#-print-file-name=}}"\n', encoding="utf-8")
    gcc.chmod(0o755)
    with tarfile.open(ctx / file, "w:bz2") as archive:
        for name, text in members.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            archive.addfile(info, io.BytesIO(data))
    files = ROOT / "roles/forgejo/files/ci_image"
    shutil.copy(files / "install-toolchains.sh", ctx)
    shutil.copy(files / "installers/mingw-autotools.sh", ctx / "installers")
    (ctx / "toolchains.list").write_text(f"mingw-autotools {file}\n", encoding="utf-8")
    env = dict(os.environ, CTX=str(ctx), MSYS2_ROOT=str(root), WORK=str(work),
               PATH=f"{bin_dir}:{os.environ['PATH']}")
    return ctx, env


def test_mingw_autotools_cross_builds_into_the_ucrt64_folder(tmp_path: Path) -> None:
    """The archive is configured for the UCRT MinGW-w64 host with the prefix /ucrt64 and installed under
    MSYS2_ROOT; pkg-config looks only in that sysroot; libtool's .la files and the build folder are removed."""
    file = "libimobiledevice-1.4.0.tar.bz2"
    ctx, env = mingw_autotools(tmp_path, file, {"libimobiledevice-1.4.0/configure": CONFIGURE})
    result = subprocess.run(
        ["sh", str(ctx / "install-toolchains.sh")], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    root = tmp_path / "root"
    bin_dir = root / "ucrt64/bin"
    assert (bin_dir / "tool.exe").read_text(encoding="utf-8") == "built\n"
    args = (bin_dir / "args.txt").read_text(encoding="utf-8").split("\n")
    assert "--host=x86_64-w64-mingw32ucrt" in args and "--prefix=/ucrt64" in args and "--disable-static" in args
    # Windows names ignore case: -lIphlpapi (libusbmuxd) finds MinGW-w64's libiphlpapi.a through a link; a library
    # that already has the capitalised name (libOle32.a) gets no link.
    assert (bin_dir / "case-links.txt").read_text(encoding="utf-8").split() == ["libIphlpapi.a", "libWs2_32.a"]
    # The cross compilers by name: configure must never fall back to the Linux C++ compiler (libplist++).
    assert "CC=x86_64-w64-mingw32ucrt-gcc" in args and "CXX=x86_64-w64-mingw32ucrt-g++" in args
    pkg = (bin_dir / "pkg-config.txt").read_text(encoding="utf-8")
    assert f"PKG_CONFIG_SYSROOT_DIR={root}" in pkg and f"PKG_CONFIG_LIBDIR={root}/ucrt64/lib/pkgconfig" in pkg
    assert not (root / "ucrt64/lib/libx.la").exists() and (root / "ucrt64/lib/pkgconfig/x.pc").is_file()
    assert list((tmp_path / "work").iterdir()) == []
    listed = (root / "packages.list").read_text(encoding="utf-8")
    check = load(ROOT / "roles/forgejo/vars/main.yml")["__forgejo_ci_image_installers"]["mingw-autotools"]
    assert all(e.replace("{version}", "1.4.0") in listed for e in check["expect"])


@pytest.mark.parametrize("bad", ["other-1.0/configure", "/etc/evil", "libplist-2.8.1/../../evil"])
def test_mingw_autotools_with_files_outside_its_folder_is_refused(tmp_path: Path, bad: str) -> None:
    """An archive that would unpack outside its own folder is refused before anything is written."""
    file = "libplist-2.8.1.tar.bz2"
    ctx, env = mingw_autotools(tmp_path, file, {"libplist-2.8.1/configure": CONFIGURE, bad: "x"})
    result = subprocess.run(
        ["sh", str(ctx / "install-toolchains.sh")], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert not (tmp_path / "root").exists()


def test_mingw_autotools_refuses_a_static_only_library(tmp_path: Path) -> None:
    """With --disable-static, a static library in the result means libtool could not make the DLL: stop."""
    file = "libusbmuxd-2.1.1.tar.bz2"
    static = CONFIGURE.replace("\tprintf 'libtool\\n' > $(DESTDIR)/ucrt64/lib/libx.la",
                               "\tprintf 'archive\\n' > $(DESTDIR)/ucrt64/lib/libusbmuxd-2.0.a")
    assert static != CONFIGURE
    ctx, env = mingw_autotools(tmp_path, file, {"libusbmuxd-2.1.1/configure": static})
    result = subprocess.run(
        ["sh", str(ctx / "install-toolchains.sh")], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert "only a static library" in result.stdout + result.stderr
    listed = tmp_path / "root/packages.list"
    assert not listed.exists() or "libusbmuxd-2.1.1" not in listed.read_text(encoding="utf-8")


def test_mingw_autotools_shows_the_build_log_when_the_build_fails(tmp_path: Path) -> None:
    """A failing configure stops the image build and shows the end of the build log."""
    file = "libtatsu-1.1.1.tar.bz2"
    failing = "#!/bin/sh\necho 'configure: error: libcurl not found' >&2\nexit 1\n"
    ctx, env = mingw_autotools(tmp_path, file, {"libtatsu-1.1.1/configure": failing})
    result = subprocess.run(
        ["sh", str(ctx / "install-toolchains.sh")], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert "libcurl not found" in result.stdout + result.stderr


def test_binary_installers_run_offline_without_root(tmp_path: Path) -> None:
    """actionlint, hadolint and git-cliff install from archives shaped like their official releases."""
    ctx, bin_dir, work = (tmp_path / d for d in ("ctx", "bin", "work"))
    for folder in (ctx / "installers", bin_dir, work):
        folder.mkdir(parents=True)

    def tool(name: str, output: str) -> Path:
        script = tmp_path / "src" / name
        script.parent.mkdir(exist_ok=True)
        script.write_text(f"#!/bin/sh\necho '{output}'\n", encoding="utf-8")
        script.chmod(0o755)
        return script

    with tarfile.open(ctx / "actionlint_1.7.12_linux_amd64.tar.gz", "w:gz") as archive:
        archive.add(tool("actionlint", "1.7.12"), arcname="actionlint")
        archive.add(tool("README.md", "docs"), arcname="README.md")
    shutil.copy(tool("hadolint", "Haskell Dockerfile Linter 2.15.1"), ctx / "hadolint-linux-x86_64")
    with tarfile.open(ctx / "git-cliff-2.14.2-x86_64-unknown-linux-gnu.tar.gz", "w:gz") as archive:
        archive.add(tool("git-cliff", "git-cliff 2.14.2"), arcname="git-cliff-2.14.2/git-cliff")
    files = ROOT / "roles/forgejo/files/ci_image"
    shutil.copy(files / "install-toolchains.sh", ctx)
    for name in ("actionlint", "hadolint", "git-cliff"):
        shutil.copy(files / f"installers/{name}.sh", ctx / "installers")
    (ctx / "toolchains.list").write_text(
        "actionlint actionlint_1.7.12_linux_amd64.tar.gz\nhadolint hadolint-linux-x86_64\n"
        "git-cliff git-cliff-2.14.2-x86_64-unknown-linux-gnu.tar.gz\n",
        encoding="utf-8",
    )
    env = dict(os.environ, CTX=str(ctx), BIN=str(bin_dir), WORK=str(work))
    result = subprocess.run(
        ["sh", str(ctx / "install-toolchains.sh")], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    checks = load(ROOT / "roles/forgejo/vars/main.yml")["__forgejo_ci_image_installers"]
    for name, version in (("actionlint", "1.7.12"), ("hadolint", "2.15.1"), ("git-cliff", "2.14.2")):
        for expect in checks[name]["expect"]:
            assert expect.replace("{version}", version) in result.stdout
    assert {p.name for p in bin_dir.iterdir()} == {"actionlint", "hadolint", "git-cliff"}
    assert list(work.iterdir()) == []


def test_playbook_syntax(tmp_path: Path) -> None:
    """Both roles and both entry points load in a playbook."""
    collections = tmp_path / "ansible_collections/cookscodeinc"
    collections.mkdir(parents=True)
    (collections / "docker").symlink_to(ROOT)
    playbook = tmp_path / "play.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "all",
                    "gather_facts": False,
                    "tasks": [
                        {"ansible.builtin.include_role": {"name": "cookscodeinc.docker.forgejo", "tasks_from": "ci_guest_identity"}},
                        {
                            "ansible.builtin.include_role": {
                                "name": "cookscodeinc.docker.forgejo",
                                "tasks_from": "ci_guest_identity/connect",
                            }
                        },
                        {"ansible.builtin.include_role": {"name": "cookscodeinc.docker.forgejo", "tasks_from": "ci_image"}},
                    ],
                }
            ]
        ),
        encoding="utf-8",
    )
    path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
    playbook_cmd = shutil.which("ansible-playbook", path=path)
    assert playbook_cmd, "ansible-playbook is not on PATH (install the project venv); this test never skips"
    env = dict(os.environ, ANSIBLE_COLLECTIONS_PATH=str(tmp_path), ANSIBLE_LOCAL_TEMP=str(tmp_path / "tmp"), PATH=path)
    result = subprocess.run(
        [playbook_cmd, "-i", "localhost,", "--syntax-check", str(playbook)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_toolchain_checksum_uses_the_get_url_form() -> None:
    """checksum is "<algorithm>:<hex>" as ansible.builtin.get_url takes it; a bare digest means sha256."""
    spec = load(ROOT / "roles/forgejo/meta/argument_specs.yml")["argument_specs"]["main"]["options"]
    options = spec["forgejo_ci_image_images"]["options"]["toolchains"]["options"]
    assert options["checksum"]["required"] is True
    assert "sha256" not in options
    role_vars = load(ROOT / "roles/forgejo/vars/main.yml")
    find, replace = role_vars["__forgejo_ci_image_checksum_default"]
    pattern = re.compile(role_vars["__forgejo_ci_image_checksum"])

    def normalised(value: str) -> str:
        return re.sub(find, replace.replace("\\1", r"\1"), value)

    accepted = ["a" * 64, "sha256:" + "b" * 64, "sha384:" + "c" * 96, "sha512:" + "d" * 128]
    refused = ["md5:" + "e" * 32, "sha1:" + "f" * 40, "sha512:" + "0" * 64, "sha256:" + "A" * 64, "", "sha256:"]
    for value in accepted:
        assert pattern.fullmatch(normalised(value)), value
    for value in refused:
        assert not pattern.fullmatch(normalised(value)), value
    assert normalised("a" * 64) == "sha256:" + "a" * 64


def test_required_commands_are_checked_one_name_each() -> None:
    """`command -v a b` in dash (Debian/Ubuntu /bin/sh) prints only `a` and exits 0: one name per check."""
    role = ROOT / "roles/forgejo"
    install = (role / "tasks/ci_image/state/install.yml").read_text(encoding="utf-8")
    assert '"command -v " ~ (item | quote)' in install
    assert "loop: \"{{ __ci_image.required_commands | default(forgejo_ci_image_required_commands) }}\"" in install
    defaults = load(role / "defaults/main.yml")
    assert {"useradd", "runuser"} <= set(defaults["forgejo_ci_image_required_commands"])
    several = re.compile(r"command -v +[^\s&|;'\"]+ +[A-Za-z0-9_./-]")
    for path in [*role.glob("tasks/**/*.yml"), *role.glob("vars/*.yml"), *role.glob("files/**/*.sh")]:
        if path.is_file():
            assert not several.search(path.read_text(encoding="utf-8")), path.relative_to(ROOT)



def test_flatpak_source_installer_files_archives_where_flatpak_builder_looks(tmp_path: Path) -> None:
    """downloads/<sha256>/<file name> under FLATPAK_SOURCES, as flatpak-builder --extra-sources expects."""
    ctx, sources = tmp_path / "ctx", tmp_path / "flatpak-sources"
    (ctx / "installers").mkdir(parents=True)
    files = ROOT / "roles/forgejo/files/ci_image"
    shutil.copy(files / "install-toolchains.sh", ctx)
    shutil.copy(files / "installers/flatpak-source.sh", ctx / "installers")
    archives = {"libexample-2.8.1.tar.bz2": b"one", "libother-1.4.0.tar.bz2": b"two"}
    for name, data in archives.items():
        (ctx / name).write_bytes(data)
    (ctx / "toolchains.list").write_text("".join(f"flatpak-source {n}\n" for n in archives), encoding="utf-8")
    env = dict(os.environ, CTX=str(ctx), FLATPAK_SOURCES=str(sources))
    result = subprocess.run(
        ["sh", str(ctx / "install-toolchains.sh")], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for name, data in archives.items():
        target = sources / "downloads" / hashlib.sha256(data).hexdigest() / name
        assert target.read_bytes() == data
    check = load(ROOT / "roles/forgejo/vars/main.yml")["__forgejo_ci_image_installers"]["flatpak-source"]
    assert check["expect"] == ["{version}"]


def test_debian_package_installer_installs_all_staged_packages_together(tmp_path: Path) -> None:
    """Each item is only staged; one offline apt-get install takes them all, then the staged files go."""
    ctx, debs = tmp_path / "ctx", tmp_path / "debs"
    (ctx / "installers").mkdir(parents=True)
    files = ROOT / "roles/forgejo/files/ci_image"
    shutil.copy(files / "install-toolchains.sh", ctx)
    shutil.copy(files / "installers/debian-package.sh", ctx / "installers")
    packages = {"libexample1_1.2-3_amd64.deb": b"one", "tool_2.0-1_all.deb": b"two"}
    for name, data in packages.items():
        (ctx / name).write_bytes(data)
    (ctx / "toolchains.list").write_text("".join(f"debian-package {n}\n" for n in packages), encoding="utf-8")
    calls = tmp_path / "apt-get.calls"
    fake = tmp_path / "apt-get"
    fake.write_text(f'#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done > {calls}\nshift 3\nls -- "$@" >/dev/null\n')
    fake.chmod(0o755)
    env = dict(os.environ, CTX=str(ctx), DEBIAN_PACKAGES=str(debs), APT_GET=str(fake))
    result = subprocess.run(
        ["sh", str(ctx / "install-toolchains.sh")], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    args = calls.read_text(encoding="utf-8").split("\n")
    assert args[:3] == ["install", "-y", "--no-install-recommends"]
    assert sorted(Path(a).name for a in args[3:] if a) == sorted(packages)
    assert not debs.exists()
    check = load(ROOT / "roles/forgejo/vars/main.yml")["__forgejo_ci_image_installers"]["debian-package"]
    assert check["expect"] == ["{version}"]
    assert check["command"].startswith("dpkg-query -W ")


def test_identical_smoke_commands_run_once() -> None:
    install = (ROOT / "roles/forgejo/tasks/ci_image/state/install.yml").read_text(encoding="utf-8")
    assert "map(attribute='command') | unique | join(' && ')" in install


def test_debian_packages_install_before_the_other_installers(tmp_path: Path) -> None:
    """A slim base may lack tools the other installers use (xz for the Rust tarball): Debian packages go first."""
    ctx, debs = tmp_path / "ctx", tmp_path / "debs"
    (ctx / "installers").mkdir(parents=True)
    shutil.copy(ROOT / "roles/forgejo/files/ci_image/install-toolchains.sh", ctx)
    shutil.copy(ROOT / "roles/forgejo/files/ci_image/installers/debian-package.sh", ctx / "installers")
    order = tmp_path / "order"
    (ctx / "installers/later.sh").write_text(f'echo later >> {order}\n', encoding="utf-8")
    (ctx / "tool.tar").write_bytes(b"x")
    (ctx / "xz-utils_5.8.1-1_amd64.deb").write_bytes(b"deb")
    # The other toolchain is listed first; it must still run after the Debian packages are installed.
    (ctx / "toolchains.list").write_text("later tool.tar\ndebian-package xz-utils_5.8.1-1_amd64.deb\n", encoding="utf-8")
    fake = tmp_path / "apt-get"
    fake.write_text(f"#!/bin/sh\necho apt-get >> {order}\n", encoding="utf-8")
    fake.chmod(0o755)
    env = dict(os.environ, CTX=str(ctx), DEBIAN_PACKAGES=str(debs), APT_GET=str(fake))
    result = subprocess.run(
        ["sh", str(ctx / "install-toolchains.sh")], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert order.read_text(encoding="utf-8").split() == ["apt-get", "later"]


def test_toolchain_file_names_allow_debian_versions_but_no_paths() -> None:
    """Debian file names carry "~" in versions; a file name still never names a path or a hidden file."""
    tasks = (ROOT / "roles/forgejo/tasks/ci_image.yml").read_text(encoding="utf-8")
    assert 'select("match", __forgejo_ci_image_file_name)' in tasks
    pattern = re.compile(load(ROOT / "roles/forgejo/vars/main.yml")["__forgejo_ci_image_file_name"])
    for good in ("libwine_10.0~repack-6_amd64.deb", "libgd3_2.3.3-14~deb13u1_amd64.deb",
                 "rust-1.100.1-x86_64-unknown-linux-gnu.tar.xz", "libx264-164_0.164.3108+git31e19f9-2+b1_amd64.deb"):
        assert pattern.match(good), good
    for bad in ("~evil.deb", ".hidden", "../up.deb", "dir/file.deb", "two words.deb", "", "-flag.deb"):
        assert not pattern.match(bad), bad
