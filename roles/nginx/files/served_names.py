#!/usr/bin/python3 -I
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The names this Nginx serves: is the certificate valid for them, is the newest one loaded, does each one answer?

served-names certificate [SETTINGS]   check the key and certificate against every name; changes nothing
served-names load [SETTINGS]          take a renewed certificate, test the configuration, load it without a stop
served-names open [SETTINGS]          open every name through Nginx and look for the application's own address

SETTINGS is a JSON file, or the JSON itself; without it, served-names.json beside this program. Exit code 0: all is
well. 1: something is wrong, and the lines on standard output say what.
"""

import hashlib
import http.client
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import time

PARTIAL_CHAIN = (
    0x80000  # ssl.VERIFY_X509_PARTIAL_CHAIN, which Python has a name for since 3.10
)
LARGEST_PAGE = 8 * 1024 * 1024


class NamesError(Exception):
    """Something the caller has to be told; the text is the whole message."""


def plain(name):
    """A name to connect with: an IPv6 address without its brackets, and any name in place of a wildcard."""
    name = name.strip("[]")
    return "any-name" + name[1:] if name.startswith("*.") else name


def first_certificate(path):
    """The certificate itself, as bytes: the first one of a file that goes on with those of its authority."""
    with open(path, encoding="utf-8") as file:
        found = re.search(
            "-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----",
            file.read(),
            re.DOTALL,
        )
    return ssl.PEM_cert_to_DER_cert(found.group()) if found else b""


def client(certificate):
    """A TLS client that trusts what is in this file and, like a browser, looks at the alternative names only."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.hostname_checks_common_name = False
    context.verify_flags |= PARTIAL_CHAIN
    context.load_verify_locations(cafile=certificate)
    return context


def holds(server_side, client_side, name):
    """Whether the certificate is valid for a name: a real TLS handshake, in memory."""
    to_server, to_client = ssl.MemoryBIO(), ssl.MemoryBIO()
    visitor = client_side.wrap_bio(to_client, to_server, server_hostname=plain(name))
    server = server_side.wrap_bio(to_server, to_client, server_side=True)
    for _ in range(6):
        for side in (visitor, server):
            try:
                side.do_handshake()
            except ssl.SSLWantReadError:
                pass
            except ssl.SSLCertVerificationError as error:
                if error.verify_code in (62, 64):  # another host name, another address
                    return False
                raise NamesError(error.verify_message) from error
    return True


def check_certificate(certificate, key, names):
    """Raise NamesError unless the key belongs to the certificate, and it is valid today and for every name."""
    for path in (certificate, key):
        if not os.path.isfile(path):
            raise NamesError(f"There is no file {path}.")
    server_side = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    try:
        server_side.load_cert_chain(certificate, key, password=lambda: "")
        client_side = client(certificate)
    except (OSError, ValueError) as error:
        if "KEY_VALUES_MISMATCH" in str(error):
            raise NamesError(
                f"The key {key} does not belong to the certificate {certificate}."
            ) from error
        raise NamesError(
            f"{certificate} and {key} are not a certificate and its key without a password."
        ) from error
    try:
        missing = [
            name
            for name in names or ["localhost"]
            if not holds(server_side, client_side, name)
        ]
    except NamesError as error:
        raise NamesError(
            f"The certificate {certificate} cannot be used: {error}."
        ) from error
    if names and missing:
        raise NamesError(
            f"The certificate {certificate} is not valid for {', '.join(missing)}."
        )


def run(*command):
    """What a program says; raise NamesError with its own words when it fails."""
    done = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    if done.returncode:
        raise NamesError(done.stdout.strip())
    return done.stdout.strip()


def read(path):
    try:
        with open(path, "rb") as file:
            return file.read()
    except FileNotFoundError:
        return None


def write(path, content, mode):
    """Put a file in place in one step; no content takes it away."""
    if content is None:
        if os.path.lexists(path):
            os.remove(path)
        return
    descriptor, new = tempfile.mkstemp(dir=os.path.dirname(path))
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(content)
            os.fchmod(file.fileno(), mode)
            os.fsync(file.fileno())
        os.replace(new, path)
    except BaseException:
        os.remove(new)
        raise


def fingerprint(settings):
    """One line that stands for everything a reload of Nginx reads."""
    whole = hashlib.sha256()
    for path in settings["loads"]:
        whole.update(hashlib.sha256(read(path) or b"").digest())
    return (whole.hexdigest() + "\n").encode()


def running(settings):
    """The process number of the running container's first process; None when there is none."""
    look = [
        "docker",
        "inspect",
        "--type",
        "container",
        "--format",
        "{{.State.Running}} {{.State.Pid}}",
    ]
    done = subprocess.run(
        [*look, settings["container"]],
        capture_output=True,
        check=False,
    )
    state = done.stdout.decode().split()
    return state[1] if done.returncode == 0 and state[0] == "true" else None


def load(settings, started=False):
    """Bring the running Nginx to what is on the disk. started: it was made new a moment ago and has read it."""
    source, certificate, key = (
        settings["source"],
        settings["certificate"],
        settings["key"],
    )
    before = {}
    if source:
        check_certificate(source["certificate"], source["key"], settings["names"])
        for path, origin, mode in (
            (certificate, source["certificate"], 0o644),
            (key, source["key"], 0o600),
        ):
            new, old = read(origin), read(path)
            if new != old:
                before[path] = (old, mode)
                write(path, new, mode)
    if not running(settings):
        return "Nginx does not run. It reads its files when it starts."
    now = fingerprint(settings)
    if started:
        write(settings["loaded"], now, 0o600)
        return "Nginx has just started with these files."
    if read(settings["loaded"]) == now:
        return "Nothing new to load."
    reload = ("docker", "exec", settings["container"], "nginx", "-s", "reload")
    asked = False
    try:
        run("docker", "exec", settings["container"], "nginx", "-t", "-q")
        asked = True
        run(*reload)
        # The old workers may answer for a moment longer.
        patience = min(settings["timeout"], 15)
        open_names({**settings, "timeout": patience}, certificate_only=True)
    except NamesError as error:
        for path, (old, mode) in before.items():
            write(path, old, mode)
        if asked and before:
            run(*reload)
        kept = "The certificate of before is in place again. " if before else ""
        raise NamesError(f"Nginx did not take the new files. {kept}{error}") from error
    write(settings["loaded"], now, 0o600)
    return "Loaded without a stop."


def look_for(page, answer, end):
    """The reason when neither the page nor its Location header has the text, if one has to be there."""
    wanted = page["text"].encode()
    seen = (answer.getheader("Location") or "").encode() + b"\n"
    while wanted not in seen:
        part = answer.read1(65536)
        if not part or len(seen) > LARGEST_PAGE or time.monotonic() > end:
            return f"{page['path']} answers {answer.status}, but \"{page['text']}\" is not in it"
        seen += part
    return ""


def ask(page, name, certificate_only):
    """Open one name through Nginx, from inside its container's network; the reason when the answer is wrong."""
    if page["certificate"]:
        context = client(page["certificate"])
    else:  # a public name, whose certificate is another role's
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    host = name if page["outside_port"] == 443 else f"{name}:{page['outside_port']}"
    end = time.monotonic() + 20
    try:
        with socket.create_connection(("127.0.0.1", page["port"]), 10) as raw:
            with context.wrap_socket(raw, server_hostname=plain(name)) as secure:
                shown = secure.getpeercert(binary_form=True)
                if page["certificate"] and shown != first_certificate(
                    page["certificate"]
                ):
                    return f"Nginx shows another certificate for it than {page['certificate']}"
                if certificate_only:
                    return ""
                connection = http.client.HTTPConnection(name)
                connection.sock = secure
                connection.request(
                    "GET",
                    page["path"],
                    headers={"Host": host, "Accept-Encoding": "identity"},
                )
                answer = connection.getresponse()
                if answer.status >= (400 if page["text"] else 500):
                    return f"it answers {answer.status} for {page['path']}"
                return look_for(page, answer, end)
    except ssl.SSLCertVerificationError as error:
        return f"Nginx does not show the certificate {page['certificate']} for it ({error.verify_message})"
    except (OSError, http.client.HTTPException) as error:
        return f"no answer ({type(error).__name__}: {error})"


def open_here(settings, certificate_only):
    """Open every name until all answers are right or the time is over; the wrong ones, a line each."""
    left = [(page, name) for page in settings["pages"] for name in page["names"]]
    if certificate_only:
        left = [(page, name) for page, name in left if page["certificate"]]
    end = time.monotonic() + settings["timeout"]
    while True:
        wrong = [(page, name, ask(page, name, certificate_only)) for page, name in left]
        left = [(page, name) for page, name, reason in wrong if reason]
        if not left or time.monotonic() >= end:
            return [
                f"{name} (route {page['route']}): {reason}"
                for page, name, reason in wrong
                if reason
            ]
        time.sleep(1)


def open_names(settings, certificate_only=False):
    """Go into the container's network, where only Nginx itself is 127.0.0.1, and open every name there."""
    process = running(settings)
    if not process:
        raise NamesError(f"The container {settings['container']} does not run.")
    command = "certificate-here" if certificate_only else "open-here"
    inside = [
        "nsenter",
        "--target",
        process,
        "--net",
        sys.executable,
        "-I",
        os.path.abspath(__file__),
    ]
    return run(*inside, command, json.dumps(settings))


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    given = (
        sys.argv[2]
        if len(sys.argv) > 2
        else os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "served-names.json"
        )
    )
    if not re.match(r"\s*{", given):
        given = (read(given) or b"").decode()
    if (
        command
        not in (
            "certificate",
            "load",
            "started",
            "open",
            "open-here",
            "certificate-here",
        )
        or not given
    ):
        sys.exit(__doc__)
    settings = json.loads(given)
    try:
        if command == "certificate":
            check_certificate(
                settings["certificate"], settings["key"], settings["names"]
            )
            print("The certificate is valid for every name.")
        elif command in ("load", "started"):
            print(load(settings, started=command == "started"))
        elif command == "open":
            print(open_names(settings))
        else:
            wrong = open_here(settings, certificate_only=command == "certificate-here")
            if wrong:
                raise NamesError("\n".join(wrong))
            print("Every name gives its right answer.")
    except NamesError as error:
        print(error)
        sys.exit(1)


if __name__ == "__main__":
    main()
