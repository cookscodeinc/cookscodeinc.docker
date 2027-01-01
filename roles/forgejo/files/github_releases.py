# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pass the releases of Forgejo repositories to GitHub: the same tag at the same commit, the same title, notes
and pre-release mark, and every attached file. Plan by default; --apply changes.

    github_releases.py SETTINGS.json [--apply]

SETTINGS.json: {"repositories": [{"name": "owner/name", "tags": ["v*"]}], "config": ...}. The repository has
the same name on both sides. `tags` holds patterns (*, ?, [abc]); only a Forgejo release whose tag matches one
of them is copied. A draft on Forgejo is left out, and so is a link attached to a release (it is not a file).
`config` is the configuration file of the publisher (entry point github_publish): Forgejo is reached at the
addresses it names and with the token in the token file it names. Forgejo is only read.

One JSON line is printed per release, oldest first, and per attached file:
  "ok" for a release: GitHub has it and its tag is at the same commit. Then, per file, "ok" with "verified":
  "sha256" (the same size and the same SHA-256 as the digest GitHub reports) or "size" (the same size; GitHub
  reports no digest for that file, so no checksum is claimed);
  "create_release": GitHub does not have the release, and has its commit;
  "upload_asset": GitHub's release does not have the file;
  "differs": on GitHub the tag points at another commit (the files are then not compared), the release is a
  draft, or a file of that name has another size or checksum. It is reported, never replaced, and the run fails;
  "unnamed": a release GitHub has that is not one of the Forgejo releases copied here, or a file GitHub has
  that Forgejo's release has not. It is never touched;
  "error": a side could not be read, or GitHub does not have the commit of the tag ("publish the branch
  first"; nothing is created for that release).
The plan changes nothing. --apply creates each "create_release" with the tag at the full commit hash, then
sends each "upload_asset": the file is read from Forgejo into a temporary file in a private directory of this
run, which is removed, its size is held against the one Forgejo lists, it is sent to GitHub, and GitHub's own
record of the file is read back and held against it ("verified" as above).

Nothing is changed at all, and the run fails, when a repository is not named as owner/name, is named twice or
names no tag pattern. A repository that cannot be read is an error; the others go on.
Never done: a release, a tag or a file is never deleted or replaced, a tag is never made at a commit GitHub does
not have, nothing is written to Forgejo, and no other program is run.
The GitHub token comes from GH_TOKEN (the owner's `gh auth token`); neither token is ever printed.
"""

import fnmatch
import hashlib
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

API = "https://api.github.com"
UPLOADS = "https://uploads.github.com"
GITHUB = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
Call = Callable[[str, str, dict[str, Any] | None], tuple[int, Any]]
Fetch = Callable[[dict[str, Any], Path], tuple[int, str]]
Upload = Callable[[str, int, str, Path], tuple[int, Any]]
INSIDE = ("release", "file", "id")  # what a planned step carries for apply and does not print
PIECE = 1024 * 1024


class UnreadableError(Exception):
    """A side did not answer a read."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an error, so a token is sent to the configured address only."""

    def redirect_request(self, *_args: Any, **_more: Any) -> None:
        return None


def http_call(base: str, authorization: str, more: dict[str, str]) -> Call:
    def call(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        request = urllib.request.Request(
            base + path,
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": authorization, "Content-Type": "application/json", **more},
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
                return response.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as error:
            raw = error.read()
            try:
                return error.code, json.loads(raw) if raw else None
            except ValueError:
                return error.code, None
        except OSError:
            return 0, None  # the server was not reached

    return call


def forgejo_fetch(server: str, token: str) -> Fetch:
    """Reads one attached file from Forgejo into `destination`; gives its size and SHA-256."""
    opener = urllib.request.build_opener(NoRedirect)

    def fetch(asset: dict[str, Any], destination: Path) -> tuple[int, str]:
        request = urllib.request.Request(
            f"{server}/attachments/{urllib.parse.quote(str(asset['uuid']), safe='')}",
            headers={"Authorization": f"token {token}"},
        )
        digest, size = hashlib.sha256(), 0
        try:
            with opener.open(request, timeout=300) as response, destination.open("xb") as output:
                while piece := response.read(PIECE):
                    size += len(piece)
                    digest.update(piece)
                    output.write(piece)
        except urllib.error.HTTPError as error:
            raise UnreadableError(f"cannot read the file from Forgejo (HTTP {error.code})") from None
        except OSError as error:
            raise UnreadableError(f"cannot read the file from Forgejo ({type(error).__name__})") from None
        return size, digest.hexdigest()

    return fetch


def github_upload(token: str) -> Upload:
    """Sends one file to GitHub's upload address of a release, as a stream."""

    def upload(repository: str, release: int, name: str, file: Path) -> tuple[int, Any]:
        with file.open("rb") as content:
            request = urllib.request.Request(
                f"{UPLOADS}{path_of(repository)}/releases/{release}/assets?name={urllib.parse.quote(name, safe='')}",
                method="POST",
                data=content,
                headers={"Authorization": f"Bearer {token}", **GITHUB, "Content-Type": "application/octet-stream",
                         "Content-Length": str(file.stat().st_size)},
            )
            try:
                with urllib.request.urlopen(request, timeout=600) as response:
                    raw = response.read()
                    return response.status, json.loads(raw) if raw else None
            except urllib.error.HTTPError as error:
                raw = error.read()
                try:
                    return error.code, json.loads(raw) if raw else None
                except ValueError:
                    return error.code, None
            except OSError as error:
                return 0, {"message": f"GitHub's upload address was not reached ({type(error).__name__})"}

    return upload


def path_of(name: str) -> str:
    owner, _, repository = name.partition("/")
    return f"/repos/{urllib.parse.quote(owner, safe='')}/{urllib.parse.quote(repository, safe='')}"


def refusals(settings: dict[str, Any]) -> list[str]:
    found = []
    names = [str(entry.get("name", "")) for entry in settings.get("repositories") or []]
    found += [f"{name or 'a repository'}: the name must be owner/name" for name in names if name.count("/") != 1
              or not all(name.split("/"))]
    found += [f"{name}: named twice" for name in sorted({name for name in names if names.count(name) > 1})]
    for entry in settings.get("repositories") or []:
        tags = entry.get("tags")
        if not isinstance(tags, list) or not tags or not all(isinstance(tag, str) and tag for tag in tags):
            found.append(f"{entry.get('name')}: names no tag pattern (tags is a list such as [\"v*\"])")
    return found


def forgejo_releases(call: Call, repository: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    page = 1
    while True:
        status, answer = call("GET", f"{path_of(repository)}/releases?limit=50&page={page}", None)
        if status != 200 or not isinstance(answer, list):
            raise UnreadableError(f"cannot read the releases on Forgejo (HTTP {status})")
        if not answer:
            return found
        found += answer
        page += 1


def github_releases(call: Call, repository: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    page = 1
    while True:
        status, answer = call("GET", f"{path_of(repository)}/releases?per_page=100&page={page}", None)
        if status != 200 or not isinstance(answer, list):
            raise UnreadableError(f"cannot read the releases on GitHub (HTTP {status})")
        found += answer
        if len(answer) < 100:
            return found
        page += 1


def github_tag_commit(call: Call, repository: str, tag: str) -> str | None:
    """The commit GitHub's tag points at (a tag with a message is followed to it); None when GitHub has no such
    tag."""
    status, answer = call("GET", f"{path_of(repository)}/git/ref/tags/{urllib.parse.quote(tag)}", None)
    if status in (404, 409):  # no such tag; 409: the repository is empty
        return None
    while status == 200 and isinstance(answer, dict) and (answer.get("object") or {}).get("type") == "tag":
        status, answer = call("GET", f"{path_of(repository)}/git/tags/{answer['object']['sha']}", None)
    if status != 200 or not isinstance(answer, dict) or (answer.get("object") or {}).get("type") != "commit":
        raise UnreadableError(f"cannot read the tag on GitHub (HTTP {status})")
    return str(answer["object"]["sha"])


def file_actions(fetch: Fetch, folder: Path, record: dict[str, Any], files: list[dict[str, Any]],
                 there: dict[str, Any]) -> list[dict[str, Any]]:
    """One line per attached file of a release GitHub has."""
    actions: list[dict[str, Any]] = []
    held = {str(asset["name"]): asset for asset in there.get("assets") or []}
    for asset in files:
        line = {**record, "asset": str(asset["name"])}
        has = held.get(line["asset"])
        if has is None:
            actions.append({"action": "upload_asset", **line, "size": asset["size"], "file": asset, "id": there["id"]})
            continue
        if has.get("size") != asset["size"]:
            actions.append({"action": "differs", **line, "reason": "another size", "forgejo": asset["size"],
                            "github": has.get("size")})
            continue
        digest = str(has.get("digest") or "")
        if not digest.startswith("sha256:"):
            actions.append({"action": "ok", **line, "verified": "size"})
            continue
        try:
            _size, checksum = fetch(asset, folder / "asset")
        except UnreadableError as error:
            actions.append({"action": "error", **line, "reason": str(error)})
            continue
        finally:
            (folder / "asset").unlink(missing_ok=True)
        if digest != f"sha256:{checksum}":
            actions.append({"action": "differs", **line, "reason": "another checksum", "forgejo": checksum,
                            "github": digest[len("sha256:"):]})
        else:
            actions.append({"action": "ok", **line, "verified": "sha256"})
    names = [str(asset["name"]) for asset in files]
    actions += [{"action": "unnamed", **record, "asset": name} for name in held if name not in names]
    return actions


def release_actions(github: Call, forgejo: Call, fetch: Fetch, folder: Path, repository: str,
                    release: dict[str, Any], there: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The lines of one Forgejo release; `there` is GitHub's release of the same tag, if it has one."""
    tag = str(release["tag_name"])
    record = {"repository": repository, "tag": tag}
    files = [asset for asset in release.get("assets") or [] if asset.get("type", "attachment") == "attachment"]
    status, answer = forgejo("GET", f"{path_of(repository)}/tags/{urllib.parse.quote(tag)}", None)
    commit = str((answer.get("commit") or {}).get("sha") or "") if status == 200 and isinstance(answer, dict) else ""
    if not commit:
        return [{"action": "error", **record, "reason": f"cannot read the tag's commit on Forgejo (HTTP {status})"}]
    try:
        on_github = github_tag_commit(github, repository, tag)
    except UnreadableError as error:
        return [{"action": "error", **record, "reason": str(error)}]
    if there is not None and there.get("draft"):
        return [{"action": "differs", **record, "reason": "GitHub holds a draft of this release"}]
    if on_github is not None and on_github != commit:
        return [{"action": "differs", **record, "reason": "the tag points at another commit", "forgejo": commit,
                 "github": on_github}]
    if there is not None:
        return [{"action": "ok", **record}, *file_actions(fetch, folder, record, files, there)]
    if on_github is None:
        status, _answer = github("GET", f"{path_of(repository)}/git/commits/{commit}", None)
        if status in (404, 409, 422):
            return [{"action": "error", **record,
                     "reason": f"GitHub does not have the commit {commit}: publish the branch first"}]
        if status != 200:
            return [{"action": "error", **record, "reason": f"cannot read the commit on GitHub (HTTP {status})"}]
    return [{"action": "create_release", **record, "commit": commit, "release": release},
            *({"action": "upload_asset", **record, "asset": str(asset["name"]), "size": asset["size"], "file": asset}
              for asset in files)]


def plan(github: Call, forgejo: Call, fetch: Fetch, folder: Path, settings: dict[str, Any]) -> list[dict[str, Any]]:
    problems = refusals(settings)
    if problems:
        return [{"action": "refuse", "reason": reason} for reason in problems]
    actions: list[dict[str, Any]] = []
    for entry in settings.get("repositories") or []:
        repository = str(entry["name"])
        try:
            ours = forgejo_releases(forgejo, repository)
            theirs = {str(release.get("tag_name")): release for release in github_releases(github, repository)}
        except UnreadableError as error:
            actions.append({"action": "error", "repository": repository, "reason": str(error)})
            continue
        copied = [release for release in reversed(ours) if not release.get("draft")  # Forgejo lists the newest first
                  and any(fnmatch.fnmatchcase(str(release.get("tag_name")), pattern) for pattern in entry["tags"])]
        for release in copied:
            actions += release_actions(github, forgejo, fetch, folder, repository, release,
                                       theirs.get(str(release["tag_name"])))
        tags = [str(release["tag_name"]) for release in copied]
        actions += [{"action": "unnamed", "repository": repository, "tag": tag} for tag in theirs if tag not in tags]
    return actions


def create(github: Call, action: dict[str, Any]) -> tuple[int, Any]:
    """Makes the release; GitHub makes the tag at that commit when it does not have the tag yet."""
    release = action["release"]
    return github("POST", f"{path_of(action['repository'])}/releases", {
        "tag_name": action["tag"], "target_commitish": action["commit"], "name": release.get("name") or "",
        "body": release.get("body") or "", "draft": False, "prerelease": bool(release.get("prerelease"))})


def send(github: Call, upload: Upload, fetch: Fetch, folder: Path, action: dict[str, Any], release: int,
         record: dict[str, Any]) -> str:
    """Forgejo's file through a private temporary file to GitHub, then GitHub's record of it is read back.
    Gives what went wrong; empty when the file is there and verified (`record` then says by what)."""
    asset, name = action["file"], action["asset"]
    try:
        size, checksum = fetch(asset, folder / "asset")
        if size != asset["size"]:
            return f"Forgejo sent {size} bytes, the release lists {asset['size']}"
        status, answer = upload(action["repository"], release, name, folder / "asset")
    except UnreadableError as error:
        return str(error)
    finally:
        (folder / "asset").unlink(missing_ok=True)
    if status != 201 or not isinstance(answer, dict):
        return str(answer.get("message", "")) if isinstance(answer, dict) else f"HTTP {status}"
    status, held = github("GET", f"{path_of(action['repository'])}/releases/assets/{answer.get('id')}", None)
    if status != 200 or not isinstance(held, dict):
        return f"cannot read the file back from GitHub (HTTP {status})"
    digest = str(held.get("digest") or "")
    if held.get("name") != name:
        return f"GitHub stored it as {held.get('name')}"
    if held.get("size") != size:
        return "GitHub holds another size than Forgejo"
    if digest.startswith("sha256:") and digest != f"sha256:{checksum}":
        return "GitHub holds another checksum than Forgejo"
    record["verified"] = "sha256" if digest.startswith("sha256:") else "size"
    return ""


def run(
    github: Call,
    upload: Upload,
    forgejo: Call,
    fetch: Fetch,
    settings: dict[str, Any],
    do_apply: bool,
    emit: Callable[[dict[str, Any]], None],
) -> int:
    """Plan; with do_apply, make each missing release and send each missing file. Nothing else is written."""
    failures = 0
    made: dict[tuple[str, str], int] = {}  # the releases this run created, for their files
    with tempfile.TemporaryDirectory(prefix="github-releases-") as private:  # mode 0700, removed at the end
        for action in plan(github, forgejo, fetch, Path(private), settings):
            record = {key: value for key, value in action.items() if key not in INSIDE}
            kind = action["action"]
            if kind in ("refuse", "error", "differs"):
                failures += 1
            elif do_apply and kind == "create_release":
                status, answer = create(github, action)
                record["status"] = "created" if status == 201 and isinstance(answer, dict) else "failed"
                if record["status"] == "created":
                    made[action["repository"], action["tag"]] = answer["id"]
                else:
                    failures += 1
                    record["error"] = answer.get("message", "") if isinstance(answer, dict) else f"HTTP {status}"
            elif do_apply and kind == "upload_asset":
                release = action.get("id", made.get((action["repository"], action["tag"])))
                problem = "the release was not created" if release is None else send(
                    github, upload, fetch, Path(private), action, release, record)
                record["status"] = "failed" if problem else "uploaded"
                if problem:
                    failures += 1
                    record["error"] = problem
            emit(record)
    return failures


def main(argv: list[str]) -> int:
    if not argv or argv[0].startswith("-"):
        print(__doc__, file=sys.stderr)
        return 2
    settings = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    token = os.environ.get("GH_TOKEN", "").strip()
    if not token:
        print("GH_TOKEN is empty: run `gh auth login`.", file=sys.stderr)
        return 2
    config_file = Path(settings["config"])
    if not config_file.is_file():
        print(f"{config_file} is missing: run the entry point github_publish first.", file=sys.stderr)
        return 2
    config = json.loads(config_file.read_text(encoding="utf-8"))
    local = Path(os.path.expanduser(config["forgejo_token_file"])).read_text(encoding="utf-8").strip()
    do_apply = "--apply" in argv[1:]
    failures = run(
        http_call(API, f"Bearer {token}", GITHUB),
        github_upload(token),
        http_call(str(config["forgejo_api"]).rstrip("/"), f"token {local}", {"Accept": "application/json"}),
        forgejo_fetch(str(config["forgejo_git"]).rstrip("/"), local),
        settings,
        do_apply,
        lambda r: print(json.dumps(r), flush=True),
    )
    print(json.dumps({"action": "done", "applied": do_apply, "failures": failures}), flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
