# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""nginx: the certificate holds every served name, a renewal and a change need no stop, and every name is opened.

The real role runs with real Ansible, real openssl and real TLS on several stand-in machines, four times in a row. In
place of the container stands a small web server that, like nginx, reads its certificate when it starts and when it is
told to, and at no other time. Docker's command, Compose's look and the shared container engine are stand-ins.
"""

import contextlib
import json
import os
import re
import runpy
import signal
import socket
import ssl as tls
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
import yaml

from nginx_helper import ROOT, failed, lay_out, recap, run_role

NONE = {"own_address_none": "It has no setting for its address."}
SITES: dict[str, dict[str, Any]] = {
    "git": {
        "server_name": "git.example.com",
        "allowed_clients": ["192.0.2.0/24"],
        "client_max_body_size": "2g",
        "own_address_path": "/login",
        "own_address_text": "https://git.example.com/",
    },
    "ai": {"server_name": "ai.example.com 192.0.2.10", **NONE},
    "mcp": {"server_name": "mcp.example.com", **NONE},
    "devices": {
        "server_name": "devices.example.com",
        "upstream_scheme": "https",
        **NONE,
    },
}
SITES = {
    name: {"enabled": True, "upstream_host": name, "upstream_port": 80, **site}
    for name, site in SITES.items()
}
SITES["off"] = {"enabled": False, "server_name": "off.example.com"}
# What was served when the certificate was made: two of today's names are not in it.
OLD_NAMES = (
    "IP:192.0.2.10,DNS:ai.example.com,DNS:mcp.example.com,DNS:old-devices.example.com"
)
RIGHT = {
    "git.example.com": [200, "/login", 'the address is "https://git.example.com/"'],
    "ai.example.com": [200, "/", ""],
    "192.0.2.10": [200, "/", ""],
    "mcp.example.com": [401, "/", "not allowed"],
    "devices.example.com": [302, "/", ""],
}

ENGINE = """
- name: Start the stand-in web server, or stop it
  ansible.builtin.command:
    argv: ["{{ ansible_python_interpreter }}", "{{ machine }}/../bin/nginx.py", "{{ machine }}", "{{ nginx_https_internal_port }}",
           "{{ container_engine_desired_state }}"]
  when: container_engine_trigger_condition | bool
"""
NGINX = """
import http.server, json, os, pathlib, re, shutil, signal, ssl, subprocess, sys, threading
machine, port, state = pathlib.Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
pid = machine / "pid"
if state != "serve":
    if pid.exists():
        os.kill(int(pid.read_text()), signal.SIGKILL)
        pid.unlink()
    if state == "present":
        with (machine / "starts").open("a") as starts:
            starts.write("start\\n")
        shutil.copyfile(machine / "nginx/compose.yml", machine / "started-with")
        child = subprocess.Popen(
            [sys.executable, __file__, str(machine), str(port), "serve"], stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        assert child.stdout.readline() == b"ready\\n"
        pid.write_text(str(child.pid))
    sys.exit()

class Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        answers = json.loads((machine / "answers.json").read_text())
        status, path, body = answers.get(self.headers["Host"], [421, self.path, ""])
        self.send_response(status if path == self.path else 404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body.encode())
    def log_message(self, *args):
        pass

class Server(http.server.ThreadingHTTPServer):
    def get_request(self):
        connection, address = super().get_request()
        return self.tls.wrap_socket(connection, server_side=True, do_handshake_on_connect=False), address
    def handle_error(self, *args):
        pass

def read_files(*_):
    config = (machine / "nginx/config/nginx.conf").read_text()
    pair = machine / "nginx/certs" / re.search(r"ssl_certificate /etc/nginx/tls/(\\S+)[.]crt;", config)[1]
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(f"{pair}.crt", f"{pair}.key")
    server.tls = context
    with (machine / "read").open("a") as read:
        read.write("read\\n")

server = Server(("127.0.0.1", port), Site)
read_files()
signal.signal(signal.SIGHUP, lambda *_: threading.Thread(target=read_files).start())
print("ready", flush=True)
server.serve_forever()
"""
DOCKER = """#!%s
import os, pathlib, re, signal, sys
work, words = pathlib.Path(__file__).resolve().parents[1], sys.argv[1:]
if words[0] == "run":  # the one-time look at a new configuration
    mounts = [words[i + 1] for i, word in enumerate(words) if word == "--volume"]
    folder = {mount.split(":")[1]: mount.split(":")[0] for mount in mounts}
    config = pathlib.Path(folder["/etc/nginx/nginx.conf"]).read_text()
    if "refuse-me" in config or words[-3:] != ["docker.io/library/nginx:1.30.7-alpine3.24", "-t", "-q"]:
        sys.exit("nginx: [emerg] invalid value")
    for path in re.findall(r"ssl_certificate(?:_key)? /etc/nginx/tls/(\\S+);", config):
        assert pathlib.Path(folder["/etc/nginx/tls"], path).exists()
    sys.exit()
container = words[1] if words[0] == "exec" else words[-1]
pid = work / container / "pid"
if words[0] == "inspect":
    print("true " + pid.read_text() if pid.exists() else "false 0")
elif words[2:] == ["nginx", "-t", "-q"]:
    if (work / container / "refuses").exists():
        sys.exit("nginx: [emerg] cannot load certificate")
elif words[2:] == ["nginx", "-s", "reload"]:
    if not (work / container / "deaf").exists():
        os.kill(int(pid.read_text()), signal.SIGHUP)
else:
    sys.exit("unexpected: " + " ".join(words))
"""
NSENTER = '#!/bin/sh\n[ "$1 $3" = "--target --net" ] || exit 9\nshift 3\nexec "$@"\n'


def make_pair(folder: Path, names: str, name: str = "/CN=proxy.example.com") -> None:
    """A key and a certificate as a certificate role leaves them: links into an archive."""
    archive = folder / "archive"
    archive.mkdir(parents=True, exist_ok=True)
    number = len(list(archive.iterdir())) // 2 + 1
    key, certificate = (
        archive / f"privkey{number}.pem",
        archive / f"fullchain{number}.pem",
    )
    make = [
        "openssl",
        "req",
        "-x509",
        "-newkey",
        "ec",
        "-pkeyopt",
        "ec_paramgen_curve:P-256",
        "-nodes",
        "-subj",
        name,
    ]
    extra = ["-addext", f"subjectAltName={names}", "-days", "90"]
    subprocess.run(
        [*make, "-keyout", str(key), "-out", str(certificate), *extra],
        check=True,
        capture_output=True,
    )
    for link, target in (("privkey.pem", key), ("fullchain.pem", certificate)):
        (folder / link).unlink(missing_ok=True)
        (folder / link).symlink_to(target)


def make_leaf(folder: Path, names: str, authority: str = "authority") -> None:
    """The same, signed by an authority whose certificate follows in the file, as a certificate role leaves it."""
    signer = folder.parent / authority
    if not signer.exists():
        make_pair(signer, "DNS:authority.example.com", name=f"/CN={authority}")
    make_pair(folder, names)
    leaf, key = (folder / "fullchain.pem").resolve(), folder / "privkey.pem"
    request = [
        "openssl",
        "req",
        "-new",
        "-key",
        str(key),
        "-subj",
        "/CN=proxy.example.com",
    ]
    csr = subprocess.run(request, check=True, capture_output=True).stdout
    (folder / "names").write_text(f"subjectAltName={names}\n", encoding="utf-8")
    sign = [
        "openssl",
        "x509",
        "-req",
        "-days",
        "90",
        "-extfile",
        str(folder / "names"),
        "-set_serial",
        str(os.urandom(8)[0] + 2),
    ]
    issuer = [
        "-CA",
        str(signer / "fullchain.pem"),
        "-CAkey",
        str(signer / "privkey.pem"),
    ]
    signed = subprocess.run(
        [*sign, *issuer], input=csr, check=True, capture_output=True
    ).stdout
    leaf.write_bytes(signed + (signer / "fullchain.pem").read_bytes())


def first(path: Path) -> bytes:
    """The first certificate of a file: the one a server shows as its own."""
    return re.search(
        rb"-----BEGIN.*?-----END CERTIFICATE-----\n", path.read_bytes(), re.DOTALL
    )[0]


def put_in_place(machine: Path, name: str) -> None:
    """A pair in the role's own folder, as an earlier version of the role or somebody's hand left it."""
    make_pair(machine / "made", OLD_NAMES, name=name)
    certs = machine / "nginx/certs"
    certs.mkdir(parents=True)
    (certs / "server.crt").write_bytes((machine / "made/fullchain.pem").read_bytes())
    (certs / "server.key").write_bytes((machine / "made/privkey.pem").read_bytes())


def site(name: str, **changes: Any) -> dict[str, Any]:
    """The routes with one of them changed; a value of None takes the setting away."""
    changed = {k: v for k, v in {**SITES[name], **changes}.items() if v is not None}
    return {"nginx_proxy_sites": {**SITES, name: changed}}


PUBLIC = {
    "enabled": True,
    "server_name": "pub.example.com",
    "upstream_host": "pub",
    "upstream_port": 80,
}
REFUSED: dict[str, tuple[dict[str, Any], str]] = {
    "no-word-of-its-address": (
        site("ai", own_address_none=None),
        "Route ai (ai.example.com 192.0.2.10) does not say",
    ),
    "both-at-once": (
        site("git", own_address_none="none"),
        "Route git (git.example.com) does not say",
    ),
    "text-without-page": (
        site("git", own_address_path=None),
        "Route git (git.example.com) does not say",
    ),
    "text-names-no-address": (
        site("git", own_address_text="Welcome"),
        "Route git (git.example.com) does not say",
    ),
    "reason-is-no-reason": (
        site("mcp", own_address_none=True),
        "Route mcp (mcp.example.com) does not say",
    ),
    "stored-without-room": (
        site("mcp", proxy_request_buffering=True),
        "proxy_request_buffering needs nginx_temp_dir",
    ),
    "no-size": (
        site("mcp", client_max_body_size="2 GB"),
        "client_max_body_size is a size as nginx writes it",
    ),
    "no-name": (site("mcp", server_name=None), "Route mcp needs a server_name"),
    "public-without-a-word": (
        {
            "nginx_public_enabled": True,
            "nginx_public_sites": {"pub": {**PUBLIC, "exact_paths": ["/key"]}},
        },
        "Route pub (pub.example.com) does not say",
    ),
    "public-path-not-served": (
        {
            "nginx_public_enabled": True,
            "nginx_public_sites": {
                "pub": {
                    **PUBLIC,
                    "exact_paths": ["/key"],
                    "own_address_path": "/",
                    **NONE,
                }
            },
        },
        "own_address_path must be one of its exact_paths",
    ),
    "public-path-holds-a-prefix-later": (
        {
            "nginx_public_enabled": True,
            "nginx_public_sites": {
                "pub": {
                    **PUBLIC,
                    "prefix_paths": ["/key/"],
                    "own_address_path": "/a/key/b",
                    **NONE,
                }
            },
        },
        "own_address_path must be one of its exact_paths",
    ),
    "no-such-folder": ({"nginx_temp_dir": "/no/such"}, "there is no folder /no/such"),
    "one-file-of-two": (
        {"nginx_tls_certificate_file": "/etc/ssl/a.pem"},
        "or leave both empty",
    ),
    "file-not-there": (
        {"nginx_tls_certificate_file": "/no/a.pem", "nginx_tls_key_file": "/no/b.pem"},
        "There is no file /no/a.pem.",
    ),
    "none-and-none-wanted": (
        {"nginx_tls_bootstrap_self_signed": False},
        "There is no file",
    ),
    # The certificate of the day before two names were added, in the three ways it can be given
    "files-of-old-names": (
        {},
        "is not valid for git.example.com, devices.example.com.",
    ),
    "old-names-by-hand": ({}, "is not valid for git.example.com, devices.example.com."),
    "old-names-kept": (
        {"nginx_tls_bootstrap_self_signed": False},
        "is not valid for git.example.com, devices.example.com.",
    ),
    "files-run-out": ({}, "certificate has expired"),
    "files-do-not-match": ({}, "does not belong to the certificate"),
    "unknown-state": ({"nginx_state": "started"}, "nginx_state"),
}


class Bench:
    """The machines, and what they looked like after each run."""

    def __init__(self, work: Path) -> None:
        self.work, self.outputs, self.hosts = work, [], {}
        engine = "#!" + sys.executable
        lay_out(
            work,
            ENGINE,
            {
                "docker": DOCKER % sys.executable,
                "nsenter": NSENTER,
                "nginx.py": engine + NGINX,
            },
        )

    def add(self, name: str, **settings: Any) -> Path:
        machine = self.work / name
        machine.mkdir(exist_ok=True)
        (machine / "hosts").write_text("127.0.0.1 localhost\n", encoding="utf-8")
        (machine / "answers.json").write_text(json.dumps(RIGHT), encoding="utf-8")
        port = self.own_port()
        self.hosts[name] = {
            "machine": str(machine),
            "nginx_base_dir": str(machine / "nginx"),
            "nginx_container_name": name,
            "nginx_https_external_port": 443,
            "nginx_https_internal_port": port,
            "nginx_proxy_sites": SITES,
            "nginx_self_signed_key_algorithm": "EC",
            "nginx_self_signed_key_option": "ec_paramgen_curve:P-256",
            "nginx_own_address_timeout": 20,
            **settings,
        }
        return machine

    def own_port(self) -> int:
        """A free port that no other machine of this bench has: the system may offer a released one again."""
        taken = {host["nginx_https_internal_port"] for host in self.hosts.values()}
        while True:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            if port not in taken:
                return port

    def run(self, *names: str) -> str:
        hosts = {name: self.hosts[name] for name in names}
        self.outputs.append(run_role(self.work, hosts))
        return self.outputs[-1]

    def load(self, name: str, *settings: str) -> subprocess.CompletedProcess[str]:
        """What the hook of a certificate role does after a renewal."""
        env = {**os.environ, "PATH": f"{self.work}/bin:{os.environ['PATH']}"}
        program = [
            sys.executable,
            "-I",
            str(self.work / name / "nginx/served-names"),
            "load",
            *settings,
        ]
        return subprocess.run(
            program, env=env, capture_output=True, text=True, check=False
        )

    def shown(self, name: str) -> bytes:
        """The certificate the running server shows now."""
        port = self.hosts[name]["nginx_https_internal_port"]
        asked = [
            "openssl",
            "s_client",
            "-connect",
            f"127.0.0.1:{port}",
            "-servername",
            "git.example.com",
        ]
        answer = subprocess.run(
            asked, input=b"", capture_output=True, check=False
        ).stdout
        return re.search(
            rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----\n",
            answer,
            re.DOTALL,
        )[0]

    def count(self, name: str, what: str) -> int:
        path = self.work / name / what
        return (
            len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0
        )

    def stop(self) -> None:
        for pid in self.work.glob("*/pid"):
            os.kill(int(pid.read_text(encoding="utf-8")), signal.SIGKILL)


def names_in(certificate: Path) -> str:
    look = [
        "openssl",
        "x509",
        "-in",
        str(certificate),
        "-noout",
        "-ext",
        "subjectAltName",
    ]
    return (
        subprocess.run(look, capture_output=True, text=True, check=True)
        .stdout.splitlines()[1]
        .strip()
    )


@pytest.fixture(scope="module")
def bench(tmp_path_factory: pytest.TempPathFactory) -> Any:
    bench = Bench(tmp_path_factory.mktemp("served"))
    try:
        for name, (settings, _) in REFUSED.items():
            bench.add(name, **settings)
        for name in (
            "files",
            "files-of-old-names",
            "files-run-out",
            "files-do-not-match",
        ):
            machine = bench.work / name
            files = {
                "nginx_tls_certificate_file": f"{machine}/live/fullchain.pem",
                "nginx_tls_key_file": f"{machine}/live/privkey.pem",
            }
            bench.add(name, **files)
        make_leaf(bench.work / "files/live", "DNS:*.example.com,IP:192.0.2.10")
        make_pair(bench.work / "files-of-old-names/live", OLD_NAMES)
        make_pair(bench.work / "files-run-out/live", "DNS:*.example.com,IP:192.0.2.10")
        past = bench.work / "files-run-out/live"
        again = [
            "-in",
            f"{past}/fullchain.pem",
            "-signkey",
            f"{past}/privkey.pem",
            "-out",
            f"{past}/fullchain.pem",
        ]
        subprocess.run(
            ["openssl", "x509", *again, "-days", "-1"], check=True, capture_output=True
        )
        make_pair(
            bench.work / "files-do-not-match/live", "DNS:*.example.com,IP:192.0.2.10"
        )
        first_key = (bench.work / "files-do-not-match/live/privkey.pem").resolve()
        make_pair(
            bench.work / "files-do-not-match/live", "DNS:*.example.com,IP:192.0.2.10"
        )
        (bench.work / "files-do-not-match/live/privkey.pem").unlink()
        (bench.work / "files-do-not-match/live/privkey.pem").symlink_to(first_key)
        put_in_place(bench.work / "old-names-by-hand", "/CN=proxy.example.com")
        put_in_place(bench.work / "old-names-kept", "/CN=localhost")

        put_in_place(bench.add("own"), "/CN=localhost")
        bench.add("new")
        (bench.work / "stored/room").mkdir(parents=True)
        bench.add(
            "stored",
            **site("mcp", proxy_request_buffering=True),
            nginx_temp_dir=f"{bench.work}/stored/room",
        )
        for name, answers in {
            "wrong-address": {
                "git.example.com": [
                    200,
                    "/login",
                    'the address is "http://127.0.0.1:3000/"',
                ]
            },
            "no-application": {"mcp.example.com": [502, "/", ""]},
        }.items():
            bench.add(name, nginx_own_address_timeout=1)
            (bench.work / name / "answers.json").write_text(
                json.dumps({**RIGHT, **answers}), encoding="utf-8"
            )
        bench.add("refused-by-nginx", nginx_proxy_connect_timeout="refuse-me")
        bench.old_certificate = (bench.work / "own/nginx/certs/server.crt").read_bytes()
        bench.old_key = (bench.work / "own/nginx/certs/server.key").read_bytes()
        bench.before = {name: snapshot(bench.work / name) for name in REFUSED}
        # Beside the first run a dry run: from the state of before (the role's own certificate with too few names) and from nothing,
        # with the settings for a certificate from files.
        given = {
            key: bench.hosts["files"][key]
            for key in ("nginx_tls_certificate_file", "nginx_tls_key_file")
        }
        put_in_place(bench.add("dry", **given), "/CN=localhost")
        (bench.work / "dry/nginx/compose.yml").write_text("---\n", encoding="utf-8")
        bench.add("dry-nothing", **given)
        bench.add("dry-nothing-own")
        dry = [name for name in bench.hosts if name.startswith("dry")]
        seen = {name: snapshot(bench.work / name) for name in dry}
        with ThreadPoolExecutor(1) as beside:
            hosts = {name: bench.hosts[name] for name in dry}
            running = beside.submit(
                run_role, bench.work, hosts, "--check", inventory_name="dry.yml"
            )
            bench.run(*(name for name in bench.hosts if name not in dry))
            bench.dry = running.result()
        bench.dry_same = all(snapshot(bench.work / name) == seen[name] for name in dry)
        bench.first_files = (
            bench.shown("files") if (bench.work / "files/pid").exists() else b""
        )
        yield bench
    finally:
        bench.stop()


def snapshot(machine: Path) -> dict[str, bytes]:
    return {
        str(path): path.read_bytes() for path in machine.rglob("*") if path.is_file()
    }


@pytest.mark.parametrize("name", REFUSED)
def test_what_is_wrong_is_refused_before_anything_changes(
    bench: Bench, name: str
) -> None:
    assert REFUSED[name][1] in failed(bench.outputs[0], name)
    assert snapshot(bench.work / name) == bench.before[name]
    assert (
        not (bench.work / name / "nginx/config").exists()
        and not (bench.work / name / "starts").exists()
    )
    assert recap(bench.outputs[0])[name]["changed"] == 0


def test_a_dry_run_before_the_first_real_one_passes_and_changes_nothing(
    bench: Bench,
) -> None:
    for name in ("dry", "dry-nothing", "dry-nothing-own"):
        assert failed(bench.dry, name) == ""
        assert recap(bench.dry)[name]["failed"] == 0
    assert bench.dry_same


def test_the_roles_own_certificate_is_made_again_when_a_served_name_is_missing(
    bench: Bench,
) -> None:
    assert failed(bench.outputs[0], "own") == ""
    certs = bench.work / "own/nginx/certs"
    assert (certs / "server.crt").read_bytes() != bench.old_certificate
    assert (certs / "server.key").read_bytes() == bench.old_key
    for machine in ("own", "new"):
        found = names_in(bench.work / machine / "nginx/certs/server.crt")
        assert found == (
            "IP Address:192.0.2.10, DNS:git.example.com, DNS:ai.example.com, DNS:mcp.example.com, DNS:devices.example.com"
        )
        assert (
            bench.shown(machine)
            == (bench.work / machine / "nginx/certs/server.crt").read_bytes()
        )


def test_a_wrong_answer_ends_red_and_says_which_name_and_why(bench: Bench) -> None:
    said = failed(bench.outputs[0], "wrong-address")
    assert (
        "git.example.com (route git): /login answers 200" in said
        and "is not in it" in said
    )
    assert "ai.example.com" not in said
    assert "mcp.example.com (route mcp): it answers 502 for /" in failed(
        bench.outputs[0], "no-application"
    )


def test_a_configuration_nginx_refuses_never_starts(bench: Bench) -> None:
    assert "invalid value" in failed(bench.outputs[0], "refused-by-nginx")
    assert not (bench.work / "refused-by-nginx/nginx/config/nginx.conf").exists()
    assert bench.count("refused-by-nginx", "starts") == 0


def test_a_renewal_a_repeat_a_change_and_the_way_back(bench: Bench) -> None:
    """The life of a proxy with a certificate from files, in order; the server is started once and never again."""
    files, own = bench.work / "files", bench.work / "own"
    assert failed(bench.outputs[0], "files") == ""
    certificate = files / "nginx/certs/supplied.crt"
    assert (
        bench.first_files == first(certificate) == first(files / "live/fullchain.pem")
    )
    assert (files / "nginx/certs/supplied.key").stat().st_mode & 0o777 == 0o600

    # Nothing to do: no change, no reload, no start.
    second = recap(bench.run("files", "own"))
    assert {
        name: (seen["changed"], seen["failed"]) for name, seen in second.items()
    } == {"files": (0, 0), "own": (0, 0)}
    assert (bench.count("files", "starts"), bench.count("files", "read")) == (1, 1)

    # A renewal: the hook alone, without Ansible.
    make_leaf(files / "live", "DNS:*.example.com,IP:192.0.2.10")
    done = bench.load("files")
    assert (done.returncode, done.stdout) == (
        0,
        "Loaded without a stop.\n",
    ), done.stderr
    assert (
        bench.shown("files") == first(files / "live/fullchain.pem") != bench.first_files
    )
    assert bench.load("files").stdout == "Nothing new to load.\n"
    assert (bench.count("files", "starts"), bench.count("files", "read")) == (1, 2)

    # A renewal that lost a name, and one that nginx itself refuses: the old one stays, on the disk and in use.
    good = certificate.read_bytes()
    make_pair(files / "live", OLD_NAMES)
    done = bench.load("files")
    assert (
        done.returncode == 1
        and "is not valid for git.example.com, devices.example.com." in done.stdout
    )
    make_leaf(files / "live", "DNS:*.example.com,IP:192.0.2.10")
    (files / "refuses").touch()
    done = bench.load("files")
    assert done.returncode == 1 and "Nginx did not take the new files." in done.stdout
    assert (bench.shown("files"), certificate.read_bytes()) == (
        first(certificate),
        good,
    )
    (files / "refuses").unlink()

    # A reload that nginx does not follow is noticed, although the old certificate has the same authority.
    settings = json.loads(
        (files / "nginx/served-names.json").read_text(encoding="utf-8")
    )
    settings["timeout"] = 1
    (files / "deaf").touch()
    done = bench.load("files", json.dumps(settings))
    assert (
        done.returncode == 1
        and "Nginx shows another certificate for it than" in done.stdout
    )
    assert "is in place again" in done.stdout and certificate.read_bytes() == good
    (files / "deaf").unlink()

    # A changed setting is loaded without a stop, and the renewal that waited with it. One that nginx refuses stops
    # the run with the old file in place. A run that broke off before the reload is caught up.
    bench.hosts["files"]["nginx_proxy_send_timeout"] = "99s"
    bench.hosts["own"]["nginx_proxy_connect_timeout"] = "refuse-me"
    config = (own / "nginx/config/nginx.conf").read_bytes()
    (bench.work / "new/nginx/loaded").unlink()
    output = bench.run("files", "own", "new")
    assert failed(output, "files") == failed(output, "new") == ""
    assert "proxy_send_timeout 99s;" in (files / "nginx/config/nginx.conf").read_text(
        encoding="utf-8"
    )
    assert bench.shown("files") == first(files / "live/fullchain.pem")
    assert "invalid value" in failed(output, "own")
    assert (own / "nginx/config/nginx.conf").read_bytes() == config
    assert (bench.count("own", "starts"), bench.count("own", "read")) == (1, 1)
    assert (recap(output)["new"]["changed"], bench.count("new", "read")) == (1, 2)

    # The way back to the self-made certificate is the empty setting.
    del (
        bench.hosts["files"]["nginx_tls_certificate_file"],
        bench.hosts["files"]["nginx_tls_key_file"],
    )
    assert failed(bench.run("files"), "files") == ""
    assert bench.shown("files") == (files / "nginx/certs/server.crt").read_bytes()
    assert not list((files / "nginx/certs").glob("supplied.*"))
    assert bench.count("files", "starts") == 1


def test_big_transfers_are_not_stored_and_each_name_has_its_own_limit(
    bench: Bench,
) -> None:
    config = (bench.work / "new/nginx/config/nginx.conf").read_text(encoding="utf-8")
    assert re.findall(
        r"^    (proxy_request_buffering|proxy_max_temp_file_size) (\S+);$",
        config,
        re.MULTILINE,
    ) == [
        ("proxy_request_buffering", "off"),
        ("proxy_max_temp_file_size", "0"),
    ]
    assert "proxy_request_buffering on;" not in config
    assert re.findall(r"client_max_body_size (\S+);", config) == ["100m", "2g"]
    (git,) = [
        part
        for part in config.split("    server {")
        if "client_max_body_size 2g;" in part
    ]
    assert "server_name git.example.com;" in git
    # Its list lets the role's own look in, from inside the container, and nobody else besides the list.
    assert re.findall(r"^ +(allow|deny) (\S+);", git, re.MULTILINE) == [
        ("allow", "127.0.0.1"),
        ("allow", "192.0.2.0/24"),
        ("deny", "all"),
    ]
    assert config.count("allow 127.0.0.1;") == 1


def test_a_route_that_has_to_be_stored_gets_a_folder_with_room(bench: Bench) -> None:
    assert failed(bench.outputs[0], "stored") == ""
    config = (bench.work / "stored/nginx/config/nginx.conf").read_text(encoding="utf-8")
    assert "client_body_temp_path /nginx-temp/client_temp;" in config
    assert config.count("proxy_request_buffering on;") == 1
    compose = yaml.safe_load(
        (bench.work / "stored/nginx/compose.yml").read_text(encoding="utf-8")
    )
    assert (
        f"{bench.work}/stored/room/cookscodeinc-nginx:/nginx-temp:rw"
        in compose["services"]["nginx"]["volumes"]
    )
    assert (bench.work / "stored/room/cookscodeinc-nginx").is_dir()


PROGRAM = [
    sys.executable,
    "-I",
    str(ROOT / "roles/nginx/files/served_names.py"),
    "certificate",
]


@pytest.mark.parametrize(
    ("names", "asked", "missing"),
    [
        ("DNS:*.example.com", ["a.example.com", "*.example.com"], ""),
        (
            "DNS:*.example.com",
            ["example.com", "a.b.example.com", "a.example.com"],
            "example.com, a.b.example.com",
        ),
        ("DNS:a.example.com", ["*.example.com"], "*.example.com"),
        ("DNS:192.0.2.7", ["192.0.2.7"], "192.0.2.7"),  # an address is no name
        ("IP:192.0.2.7,IP:2001:db8::7", ["192.0.2.7", "[2001:db8::7]"], ""),
        ("DNS:other.example.com", [], ""),
    ],
)
def test_a_name_counts_as_a_browser_counts_it(
    tmp_path: Path, names: str, asked: list[str], missing: str
) -> None:
    make_pair(tmp_path, names, name="/CN=a.example.com")
    given = {
        "certificate": f"{tmp_path}/fullchain.pem",
        "key": f"{tmp_path}/privkey.pem",
        "names": asked,
    }
    done = subprocess.run(
        [*PROGRAM, json.dumps(given)], capture_output=True, text=True, check=False
    )
    assert (done.returncode, done.stderr) == (1 if missing else 0, "")
    assert not missing or f"is not valid for {missing}." in done.stdout


@pytest.mark.parametrize(
    ("shows", "said"),
    [
        ("now", ""),
        (
            "before",
            "Nginx shows another certificate for it than",
        ),  # the same authority, valid, the right names
        ("stranger", "Nginx does not show the certificate"),  # another authority
    ],
)
def test_only_the_certificate_of_the_file_is_the_right_one(
    tmp_path: Path, shows: str, said: str
) -> None:
    """A file of a certificate role holds the authority too, which signed the certificate of last month as well."""
    make_leaf(tmp_path / "before", "DNS:git.example.com")
    make_leaf(tmp_path / "now", "DNS:git.example.com")
    make_leaf(tmp_path / "stranger", "DNS:git.example.com", authority="another")
    context = tls.SSLContext(tls.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(
        tmp_path / shows / "fullchain.pem", tmp_path / shows / "privkey.pem"
    )
    page = {
        "certificate": f"{tmp_path}/now/fullchain.pem",
        "outside_port": 443,
        "route": "git",
        "path": "/",
        "text": "",
    }
    program = runpy.run_path(
        str(ROOT / "roles/nginx/files/served_names.py"), run_name="under_test"
    )
    with socket.create_server(("127.0.0.1", 0)) as server:

        def answer() -> None:
            raw, _ = server.accept()
            with (
                contextlib.suppress(OSError),
                context.wrap_socket(raw, server_side=True) as visitor,
            ):
                visitor.recv(1)

        thread = threading.Thread(target=answer)
        thread.start()
        reason = program["ask"](
            {**page, "port": server.getsockname()[1]}, "git.example.com", True
        )
        thread.join(10)
    assert (said in reason) if said else reason == ""


def test_two_machines_never_get_the_same_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The system offers the first machine's port a second time: the second machine must not take it."""
    offered = iter([40001, 40001, 40002])

    class Probe:
        def __enter__(self) -> "Probe":
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def bind(self, _: tuple[str, int]) -> None:
            return None

        def getsockname(self) -> tuple[str, int]:
            return ("127.0.0.1", next(offered))

    bench = Bench(tmp_path)
    monkeypatch.setattr(socket, "socket", Probe)
    bench.add("one")
    bench.add("two")
    assert [host["nginx_https_internal_port"] for host in bench.hosts.values()] == [
        40001,
        40002,
    ]
