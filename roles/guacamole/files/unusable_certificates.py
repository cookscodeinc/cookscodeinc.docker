# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which certificate files that the settings of this role name cannot be used? Reads only, and shows nothing of a file.

One argument, JSON: {"ca": path, "certificate": path, "key": path}; an empty path is a setting that is not used.
Prints a list of sentences, one for each file that cannot be used.
"""

import json
import ssl
import sys


def ca_problem(path):
    """What keeps Java's keytool from reading it: it takes a certificate as text (PEM) and as bytes (DER)."""
    with open(path, "rb") as file:
        content = file.read()
    text = content.decode("ascii", "ignore")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    try:
        context.load_verify_locations(cadata=text if "-----BEGIN" in text else content)
    except (ssl.SSLError, ValueError):
        return f"{path} (guacamole_ldap_ca_certificate_file) holds no certificate."
    return None


def pair_problem(certificate, key):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    asked = []
    try:
        context.load_cert_chain(
            certificate, key, password=lambda: asked.append(True) or ""
        )
    except (ssl.SSLError, ValueError):
        names = f"{certificate} (guacamole_proxy_certificate_file) and {key} (guacamole_proxy_key_file)"
        if asked:
            return f"{key} (guacamole_proxy_key_file) is locked with a password, which nginx cannot give."
        return f"{names} are not a certificate and its key."
    return None


given = json.loads(sys.argv[1])
found = [
    ca_problem(given["ca"]) if given["ca"] else None,
    pair_problem(given["certificate"], given["key"]) if given["certificate"] else None,
]
print(json.dumps([one for one in found if one]))
