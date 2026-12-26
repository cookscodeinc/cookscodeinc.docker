# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Forgejo's two addresses: the one for people (ROOT_URL) and the one for programs on the host.

address_helper.py runs the real role. The stand-in for Forgejo reads the Compose files the role and the site left, as
the container does, and answers as Forgejo 15.0.12 and 17.0.4 did when they were asked on 25 December 2026.
"""

import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar

import jinja2
import pytest
import yaml

from address_helper import ROOT, Answer, Machine, Run, Scenario, together

ROLE = ROOT / "roles/forgejo"
NAME = "https://forgejo.example.com/"
HEADER = "/var/lib/gitea/custom/templates/custom/header.tmpl"


class Forgejo(Machine):
    refuses_additions = False

    replaced: ClassVar[dict[str, Any]] = {
        "__forgejo_run_user": {"uid": str(os.getuid()), "gid": str(os.getgid())},
        "__forgejo_stage_service": "{{ machine }}/stage.service",
        "__forgejo_publisher_folders": [
            "{{ machine }}/previews",
            "{{ machine }}/mirror",
        ],
    }

    def __init__(self, top: Path) -> None:
        super().__init__(top)
        self.base = top / "opt/forgejo"
        self.local = f"http://127.0.0.1:{self.port}/"

    def compose(self) -> tuple[dict[str, str], list[str]]:
        """Environment and mounts as Docker Compose merges them."""
        environment, volumes = {}, []
        for name in ("compose.yml", "compose.override.yml"):
            if (self.base / name).exists():
                web = yaml.safe_load((self.base / name).read_text())["services"]["web"]
                environment.update(web.get("environment", {}))
                volumes += web.get("volumes", [])
        return environment, volumes

    def answer(self, method: str, path: str, body: bytes) -> Answer:
        environment, volumes = self.compose()
        if path == "/.well-known/openid-configuration":
            return (
                200,
                {},
                json.dumps(
                    {"issuer": environment["FORGEJO__server__ROOT_URL"].rstrip("/")}
                ),
            )
        if path == "/user/login":
            mark = (
                "; Secure"
                if environment["FORGEJO__session__COOKIE_SECURE"] == "true"
                else ""
            )
            mounts = [v.split(":")[0] for v in volumes if v.endswith(f":{HEADER}:ro")]
            addition = Path(mounts[0]).read_text() if mounts else ""
            page = f"<html><head>{addition}</head><body>Sign in</body></html>\n"
            if (
                self.refuses_additions and addition
            ):  # as Forgejo does: the page ends where the template fails
                page = "<html><head>" + addition.split("{{")[0]
            headers = {
                "Set-Cookie": f"persistent=; Path=/{mark}; SameSite=Lax",
                "Content-Type": "text/html",
            }
            return 200, headers, page
        return 200, {}, "{}"

    def run(self, *words: str, **variables: Any) -> Run:
        given = {
            "forgejo_base_dir": str(self.base),
            "forgejo_http_port": self.port,
        }
        return Run(self, words, given | variables)


def there_by_name_again_and_back(forgejo: Forgejo) -> Scenario:
    code, said = yield forgejo.run()
    assert code == 0 and f"its address is {forgejo.local}" in said, said
    before, mounts = forgejo.compose()
    assert before["FORGEJO__server__ROOT_URL"] == forgejo.local
    assert (
        before["FORGEJO__server__DOMAIN"]
        == before["FORGEJO__server__SSH_DOMAIN"]
        == "127.0.0.1"
    )
    assert before["FORGEJO__service__NO_REPLY_ADDRESS"] == "noreply.127.0.0.1"
    assert before["FORGEJO__session__COOKIE_SECURE"] == "false" and mounts == [
        "data:/var/lib/gitea"
    ]

    code, said = yield forgejo.run(
        forgejo_external_url=NAME, forgejo_noreply_address="noreply.127.0.0.1"
    )
    assert code == 0 and f"its address is {NAME}" in said, said
    named, _ = forgejo.compose()
    changed = {key: value for key, value in named.items() if before[key] != value}
    assert changed == {
        "FORGEJO__server__ROOT_URL": NAME,
        "FORGEJO__server__DOMAIN": "forgejo.example.com",
        "FORGEJO__session__COOKIE_SECURE": "true",
    }
    written = (forgejo.base / "compose.yml").read_bytes()
    assert (
        yield forgejo.run(
            forgejo_external_url=NAME, forgejo_noreply_address="noreply.127.0.0.1"
        )
    )[0] == 0
    assert (forgejo.base / "compose.yml").read_bytes() == written

    # The way back is the same run with the one old value.
    assert (
        yield forgejo.run(
            forgejo_external_url=forgejo.local,
            forgejo_noreply_address="noreply.127.0.0.1",
        )
    )[0] == 0
    assert forgejo.compose()[0] == before


def a_hand_made_compose_file_cannot_hide_the_old_address(forgejo: Forgejo) -> Scenario:
    override = forgejo.base / "compose.override.yml"
    code, said = yield forgejo.run()
    assert code == 0, said
    # One that only moves Forgejo to a socket, beside the role's own setting for it, does no harm.
    override.write_text(
        'services: {web: {environment: {FORGEJO__server__PROTOCOL: "http+unix"}}}\n'
    )
    code, said = yield forgejo.run(forgejo_external_url=NAME)
    assert code == 0, said
    override.write_text(
        json.dumps(
            {
                "services": {
                    "web": {"environment": {"FORGEJO__server__ROOT_URL": forgejo.local}}
                }
            }
        )
    )
    code, said = yield forgejo.run(forgejo_external_url=NAME)
    assert code != 0 and "Forgejo runs, but not as wanted" in said
    assert (
        f"should be {NAME}" in said and "compose.override.yml exists and wins" in said
    )


def the_cookie_is_a_setting_and_is_checked(forgejo: Forgejo) -> Scenario:
    code, said = yield forgejo.run(
        forgejo_external_url=NAME, forgejo_cookie_secure=False
    )
    assert (
        code == 0 and forgejo.compose()[0]["FORGEJO__session__COOKIE_SECURE"] == "false"
    ), said
    override = {
        "services": {
            "web": {"environment": {"FORGEJO__session__COOKIE_SECURE": "false"}}
        }
    }
    (forgejo.base / "compose.override.yml").write_text(json.dumps(override))
    code, said = yield forgejo.run(forgejo_external_url=NAME)
    assert code != 0 and "Its cookies are not marked Secure and should be" in said


WRONG: list[dict[str, Any]] = [
    {
        "forgejo_external_url": "http://forgejo.example.com/"
    },  # a sign-in without encryption
    {"forgejo_external_url": "https://forgejo.example.com"},
    {
        "forgejo_external_url": "https://forgejo.example.com:443/"
    },  # Forgejo leaves the port out
    {"forgejo_external_url": "https://forgejo.example.com/git/"},
    {"forgejo_external_url": "https://Forgejo.example.com/"},
    {"forgejo_external_url": "https://user:word@forgejo.example.com/"},
    {"forgejo_external_url": NAME, "forgejo_hostname": "other.example.com"},
    {"forgejo_cookie_secure": True},
    {"forgejo_bind_ip": "0.0.0.0"},
]


def an_address_that_cannot_be_right_stops_before_anything_is_written(
    forgejo: Forgejo,
) -> Scenario:
    # First a local address that answers: without the rule for it that run ends at once. The others would be waited for.
    code, said = yield forgejo.run(
        forgejo_local_url=f"http://localhost:{forgejo.port}/"
    )
    assert code != 0 and "forgejo_local_url must be http://127.0.0.1:" in said, said
    away = [{"forgejo_local_url": url} for url in ("http://192.0.2.7:3300/", NAME)]
    cases = [
        *away,
        *WRONG,
    ]  # with the first one the role's password would leave the host
    ends = yield [forgejo.run(**case) for case in cases]
    assert [
        case for case, (code, _) in zip(cases, ends, strict=True) if code == 0
    ] == []
    assert forgejo.docker() == [] and not forgejo.base.exists()


def addition(local: str) -> str:
    """The addition to Forgejo's pages, rendered as Ansible does."""
    ansible = jinja2.Environment(keep_trailing_newline=True, trim_blocks=True)
    ansible.filters["to_json"] = json.dumps
    template = (ROLE / "templates/send-browsers-on.tmpl.j2").read_text("utf-8")
    return ansible.from_string(template).render(
        forgejo_external_url=NAME, forgejo_local_url=local
    )


def browsers_are_sent_on_only_when_asked(forgejo: Forgejo) -> Scenario:
    file = forgejo.base / "send-browsers-on.tmpl"
    assert (yield forgejo.run(forgejo_external_url=NAME))[0] == 0 and not file.exists()
    code, said = yield forgejo.run(
        forgejo_external_url=NAME, forgejo_send_browsers_on=True
    )
    assert code == 0 and f"{file}:{HEADER}:ro" in forgejo.compose()[1], said
    assert file.read_text() == addition(
        forgejo.local
    )  # what test_where_a_browser_goes tries
    # On the way back both addresses are the same: nothing to send on, and nothing is left.
    place = forgejo.top / "volume/custom/templates/custom/header.tmpl"
    place.parent.mkdir(parents=True)
    place.touch()  # what Docker makes to mount the addition on
    code, said = yield forgejo.run(forgejo_send_browsers_on=True)
    assert (
        code == 0
        and forgejo.compose()[1] == ["data:/var/lib/gitea"]
        and not file.exists()
    ), said
    assert list((forgejo.top / "volume/custom").iterdir()) == []


def a_link_in_place_of_custom_is_not_followed(forgejo: Forgejo) -> Scenario:
    code, said = yield forgejo.run(
        forgejo_external_url=NAME, forgejo_send_browsers_on=True
    )
    assert code == 0, said
    # Forgejo's own user replaces the folder by a link to somewhere else.
    elsewhere = forgejo.top / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    (forgejo.top / "volume/custom").rmdir()
    (forgejo.top / "volume/custom").symlink_to(elsewhere)
    code, said = yield forgejo.run(
        forgejo_external_url=NAME, forgejo_send_browsers_on=True
    )
    assert code != 0 and "is not a plain folder" in said, said
    assert elsewhere.stat().st_mode & 0o777 == 0o700
    assert (forgejo.top / "volume/custom").is_symlink()


def a_first_installation_with_the_addition_starts(forgejo: Forgejo) -> Scenario:
    custom = forgejo.top / "volume/custom"
    code, said = yield forgejo.run(
        forgejo_external_url=NAME, forgejo_send_browsers_on=True
    )
    assert code == 0 and custom.is_dir(), said
    assert forgejo.docker() == ["compose create web", "present"]
    # The volume is there now: Compose is not asked again, and the folder stays as it is.
    before = custom.stat()
    code, said = yield forgejo.run(
        forgejo_external_url=NAME, forgejo_send_browsers_on=True
    )
    assert code == 0 and forgejo.docker() == ["present"], said
    assert (custom.stat().st_mtime_ns, custom.stat().st_mode) == (
        before.st_mtime_ns,
        before.st_mode,
    )


def an_addition_that_forgejo_refuses_is_taken_away_again(forgejo: Forgejo) -> Scenario:
    forgejo.refuses_additions = True
    code, said = yield forgejo.run(
        forgejo_external_url=NAME, forgejo_send_browsers_on=True
    )
    assert code != 0 and "only the sending-on is missing" in said
    assert forgejo.docker() == ["compose create web", "present", "compose restart web"]
    assert forgejo.answer("GET", "/user/login", b"")[2].endswith("</html>\n")


def an_old_program_stops_an_https_address_before_anything_changes(
    forgejo: Forgejo,
) -> Scenario:
    """The three places on this host where a program of this collection that signs in to Forgejo's pages is installed."""
    programs = [
        forgejo.top / name
        for name in (
            "previews/pages_publish.py",
            "mirror/pages_publish.py",
            "staging/stage_host.py",
        )
    ]
    for program in programs:
        program.parent.mkdir(exist_ok=True)
        program.write_text("import http\njar = CookieJar(LocalCookies(base))\n")
    template = (
        ROOT
        / "roles/application_preview/templates/app_preview/cookscodeinc-app-preview-stage.service.j2"
    )
    service = template.read_text().replace(
        "{{ app_preview_opt }}", str(programs[2].parent)
    )
    (forgejo.top / "stage.service").write_text(service)
    code, said = yield forgejo.run()
    assert code == 0, said
    before = (forgejo.base / "compose.yml").read_bytes()
    forgejo.docker()

    for program in programs[1:]:
        program.write_text("import http\njar = CookieJar()\n")
    code, said = yield forgejo.run(forgejo_external_url=NAME)
    named = said.partition("https address yet: ")[2].partition(
        ". Bring them up to date"
    )[0]
    # In any order: Ansible's difference of two lists keeps none.
    assert code != 0 and sorted(named.split(", ")) == sorted(
        map(str, programs[1:])
    ), said
    assert (
        forgejo.docker() == [] and (forgejo.base / "compose.yml").read_bytes() == before
    )
    # The local address needs nothing of them.
    code, said = yield forgejo.run()
    assert code == 0, said

    for program in programs[1:]:
        program.write_text("jar = CookieJar(LocalCookies(base))\n")
    code, said = yield forgejo.run(forgejo_external_url=NAME)
    assert code == 0, said


def role_vars() -> dict[str, Any]:
    return dict(yaml.safe_load((ROLE / "vars/main.yml").read_text("utf-8")))


def test_every_program_that_signs_in_keeps_a_secure_cookie() -> None:
    """A new program that signs in to Forgejo's pages has to know LocalCookies, and when a role installs it, the check
    (tasks/state/publishers_ready.yml) has to know its name."""
    files = (ROOT / "roles").glob("*/files/**/*.py")
    texts = {path.name: path.read_text("utf-8") for path in files}
    found = {name for name, text in texts.items() if "/user/login" in text}
    assert all("LocalCookies" in texts[name] for name in found)
    # extra_artifact.py is never installed: live_site runs the one of this collection.
    assert found == {*role_vars()["__forgejo_program_names"], "extra_artifact.py"}


def test_the_check_looks_where_the_programs_are_installed() -> None:
    """The scenarios replace these paths; a slip in one would switch its part of the check off without a word."""
    given = role_vars()
    for entry, folder in zip(
        ("pages", "flatpak_repo"), given["__forgejo_publisher_folders"], strict=True
    ):
        assert f'dest: "{folder}/{{{{' in (ROLE / f"tasks/{entry}.yml").read_text(
            "utf-8"
        )
    preview = ROOT / "roles/application_preview/tasks/vm/host_services.yml"
    units = {
        task["ansible.builtin.template"]["dest"].replace("{{ app_preview_unit }}", unit)
        for task in yaml.safe_load(preview.read_text("utf-8"))
        if "ansible.builtin.template" in task
        for unit in task["loop"]
    }
    assert given["__forgejo_stage_service"] in units


def an_addition_of_the_sites_own_is_never_hidden(forgejo: Forgejo) -> Scenario:
    assert (yield forgejo.run())[0] == 0 and forgejo.docker() == ["present"]
    own = forgejo.top / "volume/custom/templates/custom/header.tmpl"
    own.parent.mkdir(parents=True)
    own.write_text("<link href=own.css>")
    code, said = yield forgejo.run(
        forgejo_external_url=NAME, forgejo_send_browsers_on=True
    )
    assert code != 0 and "would hide it" in said and forgejo.docker() == []
    own.write_text("")  # what Docker leaves there
    assert (
        yield forgejo.run(forgejo_external_url=NAME, forgejo_send_browsers_on=True)
    )[0] == 0


NODE = """
const [script, page, answers] = JSON.parse(require("fs").readFileSync(0, "utf8"));
const at = new URL(page);
let gone = null;
global.window = {location: {origin: at.origin, pathname: at.pathname, search: at.search, hash: at.hash,
                            replace: (to) => { gone = to; }}};
global.fetch = () => answers ? Promise.resolve({}) : Promise.reject(new Error("no answer"));
new Function(script)();
setTimeout(() => console.log(JSON.stringify(gone)), 5);
"""


PLACES: list[tuple[str, str, bool, str | None]] = [
    ("/owner/one/pulls/7?a=b#c", "", True, "owner/one/pulls/7?a=b#c"),
    ("/user/login", "/owner/one/pulls/7", True, "owner/one/pulls/7"),
    ("/user/login", "", True, "user/login"),
    ("/owner", "/other", True, "owner"),
    (
        "/owner",
        "",
        False,
        None,
    ),  # the proxy in front is down: the old address stays usable
    ("/user/login", "//elsewhere.example.net/x", True, None),
    ("https://forgejo.example.com/owner", "", True, None),
    ("http://192.0.2.7:13300/owner", "", True, None),  # a guest network's relay
]


@pytest.mark.skipif(shutil.which("node") is None, reason="node runs the page's script")
def test_where_a_browser_goes() -> None:
    local = "http://127.0.0.1:3300/"
    text = addition(local)
    expression = '{{$.Context.GetSiteCookie "redirect_to"}}'
    assert text.count("{{") == 1 and expression in text
    for page, asked, answers, goes in PLACES:
        script = (
            text.replace(expression, json.dumps(asked))
            .split(">", 1)[1]
            .removesuffix("</script>\n")
        )
        address = local.rstrip("/") + page if page.startswith("/") else page
        given = json.dumps([script, address, answers])
        done = subprocess.run(
            ["node", "-e", NODE],
            input=given,
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(done.stdout) == (goes if goes is None else NAME + goes), page


def test_the_data_belongs_to_the_user_forgejo_runs_as() -> None:
    owner = role_vars()["__forgejo_run_user"]
    compose = (ROLE / "templates/compose.yml.j2").read_text("utf-8")
    assert f'user: "{owner["uid"]}:{owner["gid"]}"' in compose


def test_programs_on_the_host_never_get_the_address_for_people() -> None:
    allowed = {"tasks/server.yml", "tasks/own_address.yml", "templates/compose.yml.j2", "vars/main.yml",
               "templates/send-browsers-on.tmpl.j2"}  # fmt: skip
    files = [
        *(ROLE / "tasks").rglob("*.yml"),
        *(ROLE / "templates").rglob("*.j2"),
        ROLE / "vars/main.yml",
    ]
    found = {
        str(path.relative_to(ROLE))
        for path in files
        if "forgejo_external_url" in path.read_text("utf-8")
    }
    assert found == allowed


def a_dry_run_asks_nothing(forgejo: Forgejo) -> Scenario:
    assert (yield forgejo.run())[0] == 0
    newer = "codeberg.org/forgejo/forgejo:17.0.4-rootless"
    code, said = yield forgejo.run(
        "--check", forgejo_external_url=NAME, forgejo_image=newer
    )
    assert (
        code == 0 and forgejo.compose()[0]["FORGEJO__server__ROOT_URL"] == forgejo.local
    ), said
    assert (
        "THIS RUN CHANGES FORGEJO'S VERSION: 15.0.12 is deployed and forgejo_image names 17.0.4"
        in said
    )


SCENARIOS: list[Callable[[Forgejo], Scenario]] = [
    there_by_name_again_and_back,
    a_hand_made_compose_file_cannot_hide_the_old_address,
    the_cookie_is_a_setting_and_is_checked,
    an_address_that_cannot_be_right_stops_before_anything_is_written,
    browsers_are_sent_on_only_when_asked,
    a_link_in_place_of_custom_is_not_followed,
    a_first_installation_with_the_addition_starts,
    an_addition_that_forgejo_refuses_is_taken_away_again,
    an_old_program_stops_an_https_address_before_anything_changes,
    an_addition_of_the_sites_own_is_never_hidden,
    a_dry_run_asks_nothing,
]


@pytest.fixture(scope="module")
def ended(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Exception | None]:
    top = tmp_path_factory.mktemp("machines")
    return together(
        top,
        "forgejo",
        "server",
        [(scenario, Forgejo(top / scenario.__name__)) for scenario in SCENARIOS],
    )


@pytest.mark.parametrize("scenario", [scenario.__name__ for scenario in SCENARIOS])
def test_the_role(ended: dict[str, Exception | None], scenario: str) -> None:
    if problem := ended[scenario]:
        raise problem
