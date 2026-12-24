# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The nginx role's one entry point for a self-signed certificate, run with real Ansible and real openssl.

The roles' own task files run in a scratch folder. Only what needs root or Docker is a stand-in: the file, copy,
template and docker_network modules become one recording module (it makes the folders and removes files, without
owners), and `openssl` records its arguments before the real one runs.
"""

import json
import os
import re
import shutil
import ssl as tls
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

ROLES = Path(__file__).resolve().parents[1] / "roles"
RECORDER = """#!/usr/bin/python3
# WANT_JSON
import json, os, shutil, sys
args = {k: v for k, v in json.load(open(sys.argv[1])).items() if not k.startswith("_ansible")}
name = os.environ["RECORDER_NAMES"].split(",")[%d]
with open(os.environ["RECORD"], "a") as record:
    record.write(json.dumps([name, args]) + "\\n")
path, changed = args.get("path") or args.get("dest"), False
if args.get("state") == "directory":
    os.makedirs(path, exist_ok=True)
elif args.get("state") == "absent" and path and os.path.lexists(path):
    shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)
    changed = True
elif name == "copy" and args.get("remote_src"):
    shutil.copyfile(args["src"], path)
print(json.dumps({"changed": changed}))
"""
OPENSSL = """#!%s
import json, os, sys
with open(os.environ["RECORD"], "a") as record:
    record.write(json.dumps(["openssl", sys.argv[1:]]) + "\\n")
os.execv(%r, ["openssl", *sys.argv[1:]])
"""
MODULES = {
    "file": "ansible.builtin.file",
    "copy": "ansible.builtin.copy",
    "template": "ansible.builtin.template",
    "docker_network": "community.docker.docker_network",
    "docker_compose_v2": "community.docker.docker_compose_v2",
}


class Bench:
    """A scratch collection with the real nginx and guacamole roles, and a place where they write."""

    def __init__(self, tmp: Path, nginx: Path = ROLES / "nginx") -> None:
        self.tmp, self.opt = tmp, tmp / "opt"
        self.record = tmp / "record"
        company = tmp / "coll/ansible_collections/cookscodeinc"
        for role, source in (("nginx", nginx), ("guacamole", ROLES / "guacamole")):
            target = company / "docker/roles" / role
            shutil.copytree(source, target, ignore=shutil.ignore_patterns("molecule"))
            for path in (target / "tasks").rglob("*.yml"):
                text = path.read_text(encoding="utf-8")
                for name, module in MODULES.items():
                    text = text.replace(f"{module}:\n", f"ansible.legacy.record_{name}:\n")
                path.write_text(text, encoding="utf-8")
        for role in ("pkgs/roles/docker_ce", "utils/roles/container_engine"):
            tasks = company / role / "tasks/main.yml"
            tasks.parent.mkdir(parents=True)
            tasks.write_text(f'- name: "Stand-in {role.split("/")[-1]} ran"\n  ansible.builtin.debug:\n    msg: "ok"\n')
        for folder in ("bin", "library"):
            (tmp / folder).mkdir()
        for number, name in enumerate(MODULES):
            (tmp / f"library/record_{name}.py").write_text(RECORDER % number)
        openssl = shutil.which("openssl")
        assert openssl, "these tests need the openssl program"
        (tmp / "bin/openssl").write_text(OPENSSL % (sys.executable, openssl))
        (tmp / "bin/openssl").chmod(0o755)

    def run(self, role: str, tasks_from: str, *, fails: bool = False, **variables: Any) -> list[Any]:
        """Run one task file of a role; returns what it did, with the scratch path written as /opt."""
        self.record.write_text("")
        values = {
            "ansible_become": False,
            "ansible_python_interpreter": sys.executable,
            f"{role}_base_dir": f"{self.opt}/{role}",
            **variables,
        }
        include = {"name": f"cookscodeinc.docker.{role}", "tasks_from": tasks_from}
        play = [
            {
                "hosts": "localhost",
                "gather_facts": False,
                "vars": values,
                "tasks": [{"ansible.builtin.include_role": include}],
            }
        ]
        (self.tmp / "play.yml").write_text(yaml.safe_dump(play))
        env = {
            **os.environ,
            "PATH": f"{self.tmp}/bin:{os.environ['PATH']}",
            "ANSIBLE_COLLECTIONS_PATH": str(self.tmp / "coll"),
            "ANSIBLE_LIBRARY": str(self.tmp / "library"),
            "ANSIBLE_LOCALHOST_WARNING": "False",
            "ANSIBLE_NOCOLOR": "1",
            "ANSIBLE_NOCOWS": "1",
            "RECORD": str(self.record),
            "RECORDER_NAMES": ",".join(MODULES),
        }
        playbook = str(Path(sys.executable).parent / "ansible-playbook")
        result = subprocess.run(
            [playbook, "-i", "localhost,", "-c", "local", str(self.tmp / "play.yml")],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        self.output = result.stdout
        assert (result.returncode != 0) is fails, result.stdout + result.stderr
        return [json.loads(line.replace(str(self.opt), "/opt")) for line in self.record.read_text().splitlines()]


@pytest.fixture
def bench(tmp_path: Path) -> Bench:
    return Bench(tmp_path)


def openssl_calls(done: list[Any]) -> list[str]:
    """The openssl sub-commands that ran, in order. "req -noout" only prints, "req" writes a certificate."""
    calls = [args for name, args in done if name == "openssl"]
    return ["req -noout" if args[0] == "req" and "-noout" in args else args[0] for args in calls]


def describe(folder: Path, name: str) -> dict[str, Any]:
    """What matters about a key and its certificate: kind of key, name, extra names, days, and that they match."""

    def openssl(*args: str) -> str:
        return subprocess.run(["openssl", *args], capture_output=True, text=True, check=True).stdout

    cert, key = str(folder / f"{name}.crt"), str(folder / f"{name}.key")
    text = openssl("x509", "-in", cert, "-noout", "-text")
    dates = openssl("x509", "-in", cert, "-noout", "-dates", "-dateopt", "iso_8601").split()
    start, end = (date.fromisoformat(part.split("=")[1]) for part in dates if part.startswith("not"))
    names = re.search(r"Subject Alternative Name:\s*\n\s*(.+)", text)
    return {
        "key": re.search(r"Public-Key: \((\d+) bit\)", text).group(1) + (" EC" if "prime256v1" in text else " RSA"),
        "subject": openssl("x509", "-in", cert, "-noout", "-subject", "-nameopt", "RFC2253").strip(),
        "names": names.group(1).strip() if names else "",
        "days": (end - start).days,
        "match": openssl("x509", "-in", cert, "-noout", "-pubkey") == openssl("pkey", "-in", key, "-pubout"),
    }


def accepts(folder: Path, name: str, host: str) -> bool:
    """Whether a client that trusts this certificate accepts it for a name or an address: a real TLS handshake in
    memory. As a browser does, this client looks at the alternative names only."""
    cert, key = str(folder / f"{name}.crt"), str(folder / f"{name}.key")
    server_side = tls.SSLContext(tls.PROTOCOL_TLS_SERVER)
    server_side.load_cert_chain(cert, key)
    to_server, to_client = tls.MemoryBIO(), tls.MemoryBIO()
    client_side = tls.create_default_context(cafile=cert)
    client_side.hostname_checks_common_name = False
    client = client_side.wrap_bio(to_client, to_server, server_hostname=host)
    server = server_side.wrap_bio(to_server, to_client, server_side=True)
    for _ in range(4):
        for side in (client, server):
            try:
                side.do_handshake()
            except tls.SSLWantReadError:
                pass
            except tls.SSLCertVerificationError as error:
                assert "match" in str(error) or "not valid for" in str(error), error
                return False
    return client.version() is not None


def folder(path: str, mode: str) -> list[Any]:
    return ["file", {"path": path, "state": "directory", "owner": "root", "group": "root", "mode": mode}]


def rest(network: str = "proxy") -> list[Any]:
    """Everything the seed does after the certificate, as it was before the entry point was made."""
    owner = {"owner": "root", "group": "root"}
    return [
        ["file", {"path": "/opt/nginx/certs/server.key", "state": "file", **owner, "mode": "0600"}],
        ["file", {"path": "/opt/nginx/certs/server.crt", "state": "file", **owner, "mode": "0644"}],
        ["docker_network", {"name": network, "driver": "bridge", "state": "present"}],
        ["template", {"src": "nginx.conf.j2", "dest": "/opt/nginx/config/nginx.conf", **owner, "mode": "0644"}],
        ["template", {"src": "compose.yml.j2", "dest": "/opt/nginx/compose.yml", **owner, "mode": "0644"}],
    ]


FOLDERS = [
    folder("/opt/nginx", "0755"),
    folder("/opt/nginx/config", "0755"),
    folder("/opt/nginx/certs", "0700"),
]
KEY = "genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out /opt/nginx/certs/server.key"
CERT = "req -new -x509 -key /opt/nginx/certs/server.key -out /opt/nginx/certs/server.crt -days 365 -subj /CN=localhost"


def test_nginx_bootstrap_pair_is_what_it_always_was(bench: Bench) -> None:
    """The nginx role's own seed: the same folders, openssl calls, modes and files, in the same order, as before its
    certificate steps moved into the entry point. A repeat makes nothing new."""
    assert bench.run("nginx", "configure/01_seed") == [
        *FOLDERS,
        ["openssl", KEY.split()],
        ["openssl", CERT.split()],
        *rest(),
    ]
    certs = bench.opt / "nginx/certs"
    assert describe(certs, "server") == {
        "key": "3072 RSA",
        "subject": "subject=CN=localhost",
        "names": "",
        "days": 365,
        "match": True,
    }
    before = {path.name: path.read_bytes() for path in certs.iterdir()}
    assert bench.run("nginx", "configure/01_seed") == [*FOLDERS, *rest()]
    assert {path.name: path.read_bytes() for path in certs.iterdir()} == before


def test_nginx_bootstrap_settings_reach_openssl(bench: Bench) -> None:
    """The days and extra names of the bootstrap certificate still work; turned off, no openssl runs."""
    done = bench.run(
        "nginx",
        "configure/01_seed",
        nginx_tls_bootstrap_days=90,
        nginx_tls_bootstrap_subject_alt_names=["DNS:app.example.com", "IP:192.0.2.7"],
    )
    call = [*CERT.replace("365", "90").split(), "-addext", "subjectAltName=DNS:app.example.com,IP:192.0.2.7"]
    assert ["openssl", call] in done
    made = describe(bench.opt / "nginx/certs", "server")
    assert made["days"] == 90
    assert made["names"] == "DNS:app.example.com, IP Address:192.0.2.7"
    assert bench.run("nginx", "configure/01_seed", nginx_tls_bootstrap_self_signed=False) == [*FOLDERS, *rest()]


def test_nginx_never_replaces_a_certificate_somebody_put_there(bench: Bench) -> None:
    """A trusted pair in place of the bootstrap one stays, even when it ends soon, has another name, and the site
    sets a renewal for other roles."""
    certs = bench.opt / "nginx/certs"
    certs.mkdir(parents=True)
    (certs / "server.key").write_text("a trusted key")
    (certs / "server.crt").write_text("a trusted certificate")
    done = bench.run("nginx", "configure/01_seed", nginx_self_signed_renew_days=30)
    assert openssl_calls(done) == []
    assert (certs / "server.key").read_text() == "a trusted key"
    assert (certs / "server.crt").read_text() == "a trusted certificate"


def test_entry_point_needs_both_paths(bench: Bench) -> None:
    done = bench.run("nginx", "self_signed_certificate", fails=True, nginx_self_signed_key_file="/tmp/only-a-key")
    assert done == []
    assert "Set nginx_self_signed_key_file and nginx_self_signed_certificate_file" in bench.output


PROXY = {"guacamole_proxy_enabled": True, "guacamole_proxy_server_name": "guacamole.example.com"}
LOOK = ["x509", "x509", "x509", "req -noout"]  # the days, the name, the alternative names and those that are wanted


def test_guacamole_makes_and_renews_its_certificate_through_the_entry_point(bench: Bench) -> None:
    """The bundled proxy of Guacamole: first run, repeat, a new name, and a certificate that is about to end."""
    ssl = bench.opt / "guacamole/ssl"
    done = bench.run("guacamole", "configure/02_options", **PROXY)
    assert openssl_calls(done) == ["genpkey", "req"]
    assert bench.output.count("Stand-in docker_ce ran") == 1  # both roles depend on it
    assert not (bench.opt / "nginx").exists()  # nothing of the nginx role itself is deployed
    assert describe(ssl, "guacamole-self-signed") == {
        "key": "256 EC",
        "subject": "subject=CN=guacamole.example.com",
        "names": "DNS:guacamole.example.com",
        "days": 365,
        "match": True,
    }
    assert accepts(ssl, "guacamole-self-signed", "guacamole.example.com")
    assert not accepts(ssl, "guacamole-self-signed", "desk.example.com")
    key_file = {"path": "/opt/guacamole/ssl/guacamole-self-signed.key", "state": "file"}
    assert ["file", {**key_file, "owner": "root", "group": "root", "mode": "0600"}] in done
    key, certificate = ((ssl / f"guacamole-self-signed.{kind}").read_bytes() for kind in ("key", "crt"))

    assert openssl_calls(bench.run("guacamole", "configure/02_options", **PROXY)) == LOOK
    assert (ssl / "guacamole-self-signed.crt").read_bytes() == certificate

    renamed = {**PROXY, "guacamole_proxy_server_name": "desk.example.com", "guacamole_proxy_self_signed_days": 10}
    assert openssl_calls(bench.run("guacamole", "configure/02_options", **renamed)) == [*LOOK, "req"]
    made = describe(ssl, "guacamole-self-signed")
    assert (made["subject"], made["days"], made["match"]) == ("subject=CN=desk.example.com", 10, True)
    assert made["names"] == "DNS:desk.example.com"

    renamed["guacamole_proxy_self_signed_days"] = 365  # the 10 days left are fewer than the 30 of the setting
    assert openssl_calls(bench.run("guacamole", "configure/02_options", **renamed)) == [*LOOK, "req"]
    assert describe(ssl, "guacamole-self-signed")["days"] == 365
    assert (ssl / "guacamole-self-signed.key").read_bytes() == key


def without_names(ssl: Path, name: str) -> None:
    """The certificate as an earlier version of the role made it: the name is the common name and nothing else."""
    pair = ["-key", f"{ssl}/guacamole-self-signed.key", "-out", f"{ssl}/guacamole-self-signed.crt"]
    make = ["openssl", "req", "-new", "-x509", *pair, "-days", "365", "-subj", f"/CN={name}"]
    subprocess.run(make, check=True, capture_output=True)


def test_an_address_that_openssl_refuses_stops_the_run(bench: Bench) -> None:
    """Otherwise a certificate without alternative names would stay for ever, and nothing would say so."""
    ssl = bench.opt / "guacamole/ssl"
    bench.run("guacamole", "configure/02_options", **PROXY)
    without_names(ssl, "999.0.2.7")
    before = (ssl / "guacamole-self-signed.crt").read_bytes()
    bench.run("guacamole", "configure/02_options", fails=True, **{**PROXY, "guacamole_proxy_server_name": "999.0.2.7"})
    assert "999.0.2.7" in bench.output
    assert (ssl / "guacamole-self-signed.crt").read_bytes() == before


def test_a_certificate_without_alternative_names_is_replaced_once(bench: Bench) -> None:
    """An earlier version of the role wrote the name only as the common name, and no browser accepts that. The next run
    makes the certificate new with the same key; the run after it leaves it alone. With a renewal of 0 it stays."""
    ssl = bench.opt / "guacamole/ssl"
    bench.run("guacamole", "configure/02_options", **PROXY)
    key, certificate = (ssl / f"guacamole-self-signed.{kind}" for kind in ("key", "crt"))
    same_key = key.read_bytes()
    without_names(ssl, "guacamole.example.com")
    assert describe(ssl, "guacamole-self-signed")["names"] == ""
    assert not accepts(ssl, "guacamole-self-signed", "guacamole.example.com")
    old = certificate.read_bytes()

    never = bench.run("guacamole", "configure/02_options", **PROXY, guacamole_proxy_self_signed_renew_days=0)
    assert (openssl_calls(never), certificate.read_bytes()) == ([], old)

    assert openssl_calls(bench.run("guacamole", "configure/02_options", **PROXY)) == [*LOOK, "req"]
    assert accepts(ssl, "guacamole-self-signed", "guacamole.example.com")
    assert key.read_bytes() == same_key
    new = certificate.read_bytes()
    assert openssl_calls(bench.run("guacamole", "configure/02_options", **PROXY)) == LOOK
    assert certificate.read_bytes() == new


def test_the_certificate_is_valid_for_every_name_and_address_of_the_setting(bench: Bench) -> None:
    """guacamole_proxy_server_name goes into nginx's server_name, which takes several names. An address is an address in
    the certificate, not a name. A repeat changes nothing, also for IPv6, which openssl spells in its own way."""
    ssl = bench.opt / "guacamole/ssl"
    names = "guacamole.example.com desk desk 192.0.2.7 [2001:db8::7] *.apps.example.com _ ~^www[.]example"
    several = {**PROXY, "guacamole_proxy_server_name": names}
    bench.run("guacamole", "configure/02_options", **several)
    made = describe(ssl, "guacamole-self-signed")
    assert made["subject"] == "subject=CN=guacamole.example.com"
    assert made["names"] == (
        "IP Address:192.0.2.7, IP Address:2001:DB8:0:0:0:0:0:7, "
        "DNS:guacamole.example.com, DNS:desk, DNS:*.apps.example.com"
    )
    for host in ("guacamole.example.com", "desk", "192.0.2.7", "2001:db8::7", "one.apps.example.com"):
        assert accepts(ssl, "guacamole-self-signed", host), host
    for host in ("other.example.com", "192.0.2.8", "2001:db8::8"):
        assert not accepts(ssl, "guacamole-self-signed", host), host
    assert openssl_calls(bench.run("guacamole", "configure/02_options", **several)) == LOOK

    fewer = {**PROXY, "guacamole_proxy_server_name": "guacamole.example.com 192.0.2.7"}  # the first name is the same
    assert openssl_calls(bench.run("guacamole", "configure/02_options", **fewer)) == [*LOOK, "req"]
    assert not accepts(ssl, "guacamole-self-signed", "desk")

    address = {**PROXY, "guacamole_proxy_server_name": "192.0.2.7"}
    assert openssl_calls(bench.run("guacamole", "configure/02_options", **address)) == [*LOOK, "req"]
    assert describe(ssl, "guacamole-self-signed")["names"] == "IP Address:192.0.2.7"


def test_a_server_name_that_is_no_name_still_gives_a_certificate(bench: Bench) -> None:
    """nginx's "_" answers for every name; there is nothing to write into the certificate, as before."""
    anything = {**PROXY, "guacamole_proxy_server_name": "_"}
    assert openssl_calls(bench.run("guacamole", "configure/02_options", **anything)) == ["genpkey", "req"]
    made = describe(bench.opt / "guacamole/ssl", "guacamole-self-signed")
    assert (made["subject"], made["names"]) == ("subject=CN=_", "")
    assert openssl_calls(bench.run("guacamole", "configure/02_options", **anything)) == ["x509", "x509"]


def test_guacamole_uses_a_supplied_certificate_and_makes_none(bench: Bench) -> None:
    for name in ("own.crt", "own.key"):
        (bench.tmp / name).write_text(name)
    own = {
        "guacamole_proxy_certificate_file": f"{bench.tmp}/own.crt",
        "guacamole_proxy_key_file": f"{bench.tmp}/own.key",
    }
    done = bench.run("guacamole", "configure/02_options", **PROXY, **own)
    assert openssl_calls(done) == []
    assert (bench.opt / "guacamole/ssl/guacamole.crt").read_text() == "own.crt"
    assert (bench.opt / "guacamole/ssl/guacamole.key").read_text() == "own.key"


def test_only_the_entry_point_makes_a_pair() -> None:
    """No second copy of these steps in the roles that use the entry point. (configure/02_public.yml, the placeholder
    of the public listener, still has its own.)"""
    users = [ROLES / "nginx/tasks", ROLES / "guacamole/tasks"]
    found = {str(p.relative_to(ROLES)) for u in users for p in u.rglob("*.yml") if '"genpkey"' in p.read_text("utf-8")}
    assert found == {"nginx/tasks/self_signed_certificate.yml", "nginx/tasks/configure/02_public.yml"}
