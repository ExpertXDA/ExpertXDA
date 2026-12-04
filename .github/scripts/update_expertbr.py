"""Measure owned repositories and render the public profile card."""

import json
import os
import shlex
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen

from expertbr.analytics import History, portfolio, scan_project
from expertbr.models import normalize, repository
from expertbr.render import render_card
from expertbr.sources import SourceError, git_environment

OWNER = "ExpertXDA"
PRIVATE_NAMES = {"ExpertMagic", "ExpertChat", "ExpertTowns", "flash-speedrun"}


def github(path, token):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "ExpertBr profile"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(f"https://api.github.com/{path}", headers=headers)
    with urlopen(request, timeout=20) as response:
        return json.load(response)


def public_sources(token):
    page = 1
    while True:
        rows = github(f"users/{OWNER}/repos?type=owner&per_page=100&page={page}", token)
        for row in rows:
            name = row["name"]
            if row["private"] or row["owner"]["login"] != OWNER or name.casefold() == OWNER.casefold():
                continue
            yield row["full_name"], name
        if len(rows) < 100:
            return
        page += 1


def private_tree(root, index, item, known_hosts):
    name = item["name"]
    repo = repository(item["repository"])
    if not repo.startswith(f"{OWNER}/"):
        raise ValueError(f"Unexpected repository owner for {name}")
    key = root / f"key-{index}"
    key.touch(mode=0o600, exist_ok=False)
    key.write_text(item["identity"], encoding="ascii")
    clone = root / f"private-{index}"
    ssh = shlex.join([
        "ssh", "-F", "/dev/null", "-p", "443", "-i", str(key),
        "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
        "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={known_hosts}",
        "-o", "ConnectTimeout=15",
    ])
    url = f"ssh://git@ssh.github.com:443/{repo}.git"
    try:
        process = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.ext.allow=never",
             "clone", "--quiet", "--depth=1", "--no-tags", "--no-checkout", "--", url, str(clone)],
            env={**git_environment(), "GIT_SSH_COMMAND": ssh},
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=160,
        )
        if process.returncode:
            raise RuntimeError(f"Could not read the selected repository for {name}")
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"Timed out reading the selected repository for {name}") from None
    finally:
        key.unlink()
    return clone


def main():
    private = json.loads(os.environ.pop("EXPERTBR_PRIVATE_SOURCES", "[]"))
    token = os.environ.pop("EXPERTBR_API_TOKEN", "")
    if len(private) != len(PRIVATE_NAMES) or {item["name"] for item in private} != PRIVATE_NAMES:
        raise ValueError("The four approved private sources must be configured")
    public = dict(public_sources(token))
    overlap = {item["repository"].casefold() for item in private} & {repo.casefold() for repo in public}
    sources = [{"name": name, "source": {"kind": "github", "location": repo, "private": False}}
               for repo, name in sorted(public.items()) if repo.casefold() not in overlap]
    with TemporaryDirectory(prefix="expertbr-profile-") as directory:
        root = Path(directory)
        known_hosts = root / "known_hosts"
        keys = github("meta", token)["ssh_keys"]
        known_hosts.write_text("".join(f"[ssh.github.com]:443 {key}\n" for key in keys), encoding="ascii")
        for index, item in enumerate(private):
            clone = private_tree(root, index, item, known_hosts)
            sources.append({"name": item["name"], "source": {"kind": "local", "location": str(clone)}})
        config = normalize({"method": "physical", "projects": [
            {"id": f"project-{index}", **source, "publication": {"mode": "named"}}
            for index, source in enumerate(sources)
        ]})
        history = History(root / "history.sqlite3")
        for project in config["projects"]:
            try:
                scan_project(project, history)
            except (SourceError, OSError):
                raise RuntimeError(f"Measurement failed for {project['name']}") from None
        view = portfolio(config, history.records())

    if len(view["projects"]) != len(sources):
        raise RuntimeError("The profile card requires a complete measurement")
    view["projects"].sort(key=lambda row: (-row["lines"], row["name"].casefold()))
    for project in view["projects"]:
        print(f"{project['name']}: {project['lines']:,} physical lines")
    print(f"Total: {view['summary']['lines']:,} physical lines across {view['summary']['projects']} projects")

    for theme in ("light", "dark"):
        svg = render_card(view, "overview", {
            "theme": f"github-{theme}", "title": "ExpertXDA · Codebase",
            "subtitle": "Br (Bridge) is based on ExpertBridge 3.0.0’s estimated 90,000 lines.", "width": 640, "padding": 24, "gap": 8,
            "sections": ["hero", "metrics", "projects"], "metrics": ["lines", "projects"], "limit": 20,
        })
        Path(f"expertbr/overview-{theme}.svg").write_text(svg, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
