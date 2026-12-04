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
from expertbr.publish import update_readme_bytes
from expertbr.render import render_card
from expertbr.si import display
from expertbr.sources import SourceError, git_environment

OWNER = "ExpertXDA"
EXPERTSI_URL = "https://github.com/ExpertXDA/ExpertBr/blob/main/docs/EXPERTSI.md"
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
    url = f"ssh://git@ssh.github.com:443/{repo}.git"
    try:
        process = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.ext.allow=never",
             "clone", "--quiet", "--depth=1", "--no-tags", "--no-checkout", "--", url, str(clone)],
            env=ssh_environment(key, known_hosts),
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=160,
        )
        if process.returncode:
            raise RuntimeError(f"Could not read the selected repository for {name}")
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"Timed out reading the selected repository for {name}") from None
    finally:
        key.unlink()
    return clone


def ssh_environment(key, known_hosts):
    ssh = shlex.join([
        "ssh", "-F", "/dev/null", "-p", "443", "-i", str(key),
        "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
        "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={known_hosts}",
        "-o", "ConnectTimeout=15",
    ])
    return {**git_environment(), "GIT_SSH_COMMAND": ssh}


def project_label(project):
    name = project["name"].replace("_", "\\_")
    url = project.get("link")
    return f"[{name}]({url})" if url else name


def public_index(projects):
    return "\n".join(f"- {project_label(project)}" for project in projects if "link" in project) + "\n"


def profile_block(projects):
    picture = (
        '<picture>\n'
        '  <source media="(prefers-color-scheme: dark)" srcset="expertbr/overview-dark.svg">\n'
        '  <img alt="ExpertXDA project totals measured by ExpertBr" src="expertbr/overview-light.svg">\n'
        '</picture>'
    )
    explanation = (
        "[**Br (Bridge)** comes from the original estimate of ExpertBridge 3.0.0 at 90,000 lines.]"
        f"({EXPERTSI_URL}#where-br-comes-from)"
    )
    rows = ["| Project | Size | Lines |", "| --- | ---: | ---: |"]
    for project in projects:
        count = project["lines"]
        rows.append(f"| {project_label(project)} | {display(count)} | {count:,} |")
    return "\n\n".join((picture, explanation, "\n".join(rows)))


def main():
    private = json.loads(os.environ.pop("EXPERTBR_PRIVATE_SOURCES", "[]"))
    token = os.environ.pop("EXPERTBR_API_TOKEN", "")
    if len(private) != len(PRIVATE_NAMES) or {item["name"] for item in private} != PRIVATE_NAMES:
        raise ValueError("The four approved private sources must be configured")
    public = dict(public_sources(token))
    public_paths = {repo.casefold() for repo in public}
    sources = [{"name": name, "source": {"kind": "github", "location": repo, "private": False}}
               for repo, name in sorted(public.items())]
    with TemporaryDirectory(prefix="expertbr-profile-") as directory:
        root = Path(directory)
        known_hosts = root / "known_hosts"
        keys = github("meta", token)["ssh_keys"]
        known_hosts.write_text("".join(f"[ssh.github.com]:443 {key}\n" for key in keys), encoding="ascii")
        for index, item in enumerate(private):
            if item["repository"].casefold() in public_paths:
                continue
            clone = private_tree(root, index, item, known_hosts)
            sources.append({"name": item["name"], "source": {"kind": "local", "location": str(clone)}})
        config = normalize({"method": "physical", "projects": [
            {"id": f"project-{index}", **source,
             "publication": {"mode": "full" if source["source"]["kind"] == "github" else "named"}}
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

    verified_links = {row["link"] for row in view["projects"] if "link" in row}
    if verified_links != {f"https://github.com/{repo}" for repo in public}:
        raise RuntimeError("Could not confirm every public repository link")

    index = Path(os.environ["RUNNER_TEMP"]) / "expertbr-public-projects.md"
    index.write_text(public_index(view["projects"]), encoding="utf-8", newline="\n")
    readme = Path("README.md")
    readme.write_bytes(update_readme_bytes(readme.read_bytes(), profile_block(view["projects"])))

    for theme in ("light", "dark"):
        svg = render_card(view, "overview", {
            "theme": f"github-{theme}", "title": "ExpertXDA · Codebase",
            "width": 640, "padding": 24, "gap": 8,
            "sections": ["hero", "metrics"], "metrics": ["lines", "projects"],
        })
        Path(f"expertbr/overview-{theme}.svg").write_text(svg, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
