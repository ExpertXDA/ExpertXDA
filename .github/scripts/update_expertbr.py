"""Measure owned repositories and render the public profile card."""

import html
import json
import os
import shlex
import subprocess
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from expertblockbench_contribution import REPOSITORY as EXPERTBLOCKBENCH, scan_contribution

from expertbr.analytics import History, portfolio, scan_project
from expertbr.models import normalize, repository
from expertbr.publish import update_readme_bytes
from expertbr.render import render_card
from expertbr.si import display
from expertbr.sources import SourceError, git_environment

OWNER = "ExpertXDA"
EXCLUDED_PUBLIC_REPOSITORIES = {OWNER.casefold(), "expertbridge-3"}
EXPERTSI_URL = "https://github.com/ExpertXDA/ExpertBr/blob/main/docs/EXPERTSI.md"
CARD_WIDTH = 640
PROJECT_LIMIT = 20
PROJECT_HEIGHT = 35
BRIDGE_NOTE = "Br (Bridge) is based on ExpertBridge 3.0.0’s estimated 90,000 lines."
PRIVATE_NAMES = {"ExpertMagic", "ExpertChat", "ExpertTowns", "flash-speedrun", "Outsafe"}


def github(path, token):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "ExpertBr profile"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(f"https://api.github.com/{path}", headers=headers)
    with urlopen(request, timeout=20) as response:
        return json.load(response)


def github_pages(path, token):
    page = 1
    separator = "&" if "?" in path else "?"
    while True:
        rows = github(f"{path}{separator}per_page=100&page={page}", token)
        yield from rows
        if len(rows) < 100:
            return
        page += 1


def public_sources(token):
    for row in github_pages(f"users/{OWNER}/repos?type=owner", token):
        name = row["name"]
        if row["private"] or row["owner"]["login"] != OWNER or name.casefold() in EXCLUDED_PUBLIC_REPOSITORIES:
            continue
        yield row["full_name"], name


def latest_public_release(repo, token):
    published = (
        row for row in github_pages(f"repos/{repository(repo)}/releases", token)
        if not row["draft"] and row["published_at"] and row["tag_name"]
    )
    return max(
        published, key=lambda row: (datetime.fromisoformat(row["published_at"]), row["id"]), default=None
    )


def card_name(project):
    release = project.get("release")
    if not release:
        return project["name"]
    return f"{project['name']} · {release}"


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


def card_layout(svg, view):
    canvas = ET.fromstring(svg)
    height = int(canvas.attrib["height"])
    content = canvas.find(".//{*}g[@font-family]")
    text = content.findall("{*}text")
    subtitle = int(text[1].attrib["y"])
    tracks = content.findall("{*}rect")[::2]
    starts = [int(track.attrib["y"]) - 18 for track in tracks]
    projects = view["projects"][:PROJECT_LIMIT]
    if len(starts) != len(projects) or any(b - a != PROJECT_HEIGHT for a, b in zip(starts, starts[1:])):
        raise RuntimeError("The ExpertBr renderer changed the project row layout")

    totals = view["summary"]
    parts = [
        ("title", 0, subtitle - 15, "ExpertXDA · Codebase", None),
        ("bridge", subtitle - 15, subtitle + 12, BRIDGE_NOTE, f"{EXPERTSI_URL}#where-br-comes-from"),
        ("totals", subtitle + 12, starts[0] if starts else height,
         f"{display(totals['lines'])}, {totals['lines']:,} lines, {totals['projects']} projects", None),
    ]
    for rank, (project, start) in enumerate(zip(projects, starts), 1):
        parts.append((f"project-{rank:02d}", start, start + PROJECT_HEIGHT,
                      f"{project['name']} · {display(project['lines'])}", project.get("link")))
    if starts:
        parts.append(("footer", starts[-1] + PROJECT_HEIGHT, height, "Physical lines · ExpertSI/1", None))
    return parts


def slice_card(svg, start, end):
    canvas = ET.fromstring(svg)
    width = canvas.attrib["width"]
    height = end - start
    canvas.set("height", str(height))
    canvas.set("viewBox", f"0 {start} {width} {height}")
    canvas.set("preserveAspectRatio", "none")
    content = canvas.find(".//{*}g[@font-family]")
    for item in list(content):
        position = item.get("y")
        if position is None:
            position = item.attrib["d"].split()[2]
        if not start <= float(position) < end:
            content.remove(item)
    return ET.tostring(canvas, encoding="unicode") + "\n"


def picture(name, height, label, link):
    alt = html.escape(label, quote=True)
    dark = f"expertbr/parts/{name}-dark.svg"
    light = f"expertbr/parts/{name}-light.svg"
    image = (
        f'<picture><source media="(prefers-color-scheme: dark)" srcset="{dark}">'
        f'<img src="{light}" width="{CARD_WIDTH}" height="{height}" align="top" alt="{alt}"></picture>'
    )
    return f'<a href="{html.escape(link, quote=True)}">{image}</a>' if link else image


def render_profile_assets(view):
    ET.register_namespace("", "http://www.w3.org/2000/svg")
    directory = Path("expertbr/parts")
    directory.mkdir(parents=True, exist_ok=True)
    current = set()
    parts = None
    for theme in ("light", "dark"):
        svg = render_card(view, "overview", {
            "theme": f"github-{theme}", "title": "ExpertXDA · Codebase", "subtitle": BRIDGE_NOTE,
            "width": CARD_WIDTH, "padding": 24, "gap": 8, "limit": PROJECT_LIMIT,
            "sections": ["hero", "metrics", "projects"], "metrics": ["lines", "projects"],
        })
        Path(f"expertbr/overview-{theme}.svg").write_text(svg, encoding="utf-8", newline="\n")
        layout = card_layout(svg, view)
        if parts is not None and layout != parts:
            raise RuntimeError("Light and dark cards have different geometry")
        parts = layout
        for name, start, end, _, _ in parts:
            file = directory / f"{name}-{theme}.svg"
            file.write_text(slice_card(svg, start, end), encoding="utf-8", newline="\n")
            current.add(file)

    for path in directory.glob("*.svg"):
        if path not in current:
            path.unlink()
    for path in Path("expertbr/bars").glob("project-*.svg"):
        if path.stem.removeprefix("project-").isdigit():
            path.unlink()
    return parts


def profile_block(view):
    card_view = {**view, "projects": [{**project, "name": card_name(project)} for project in view["projects"]]}
    parts = render_profile_assets(card_view)
    rows = [f"<div>{picture(name, end - start, label, link)}</div>"
            for name, start, end, label, link in parts]
    remaining = view["projects"][PROJECT_LIMIT:]
    if remaining:
        rows.append("")
        for project in remaining:
            release = project.get("release")
            version = f" · <code>{html.escape(release)}</code>" if release else ""
            rows.append(f"- {project_label(project)}{version} · {display(project['lines'])}")
    return "\n".join(rows)


def main():
    private = json.loads(os.environ.pop("EXPERTBR_PRIVATE_SOURCES", "[]"))
    outsafe = json.loads(os.environ.pop("EXPERTBR_OUTSAFE_SOURCE", "null"))
    if not isinstance(outsafe, dict) or outsafe.get("name") != "Outsafe":
        raise ValueError("The approved Outsafe source must be configured")
    private.append(outsafe)
    token = os.environ.pop("EXPERTBR_API_TOKEN", "")
    if len(private) != len(PRIVATE_NAMES) or {item["name"] for item in private} != PRIVATE_NAMES:
        raise ValueError("The five approved private sources must be configured")
    public = dict(public_sources(token))
    public_paths = {repo.casefold() for repo in public}
    releases = {}
    sources = []
    for repo, name in sorted(public.items()):
        source = {"kind": "github", "location": repo, "private": False}
        release = latest_public_release(repo, token)
        if release:
            tag = release["tag_name"]
            source["ref"] = f"refs/tags/{tag}"
            releases[f"https://github.com/{repo}"] = tag
            print(f"{name}: measuring public release {tag}")
        sources.append({"name": name, "source": source})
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
                if project["source"]["location"].casefold() == EXPERTBLOCKBENCH.casefold():
                    scan_contribution(project, history)
                else:
                    scan_project(project, history)
            except (SourceError, OSError):
                raise RuntimeError(f"Measurement failed for {project['name']}") from None
        view = portfolio(config, history.records())

    if len(view["projects"]) != len(sources):
        raise RuntimeError("The profile card requires a complete measurement")
    view["projects"].sort(key=lambda row: (-row["lines"], row["name"].casefold()))
    for project in view["projects"]:
        release = releases.get(project.get("link"))
        if release:
            project["release"] = release
        print(f"{card_name(project)}: {project['lines']:,} physical lines")
    print(f"Total: {view['summary']['lines']:,} physical lines across {view['summary']['projects']} projects")

    verified_links = {row["link"] for row in view["projects"] if "link" in row}
    if verified_links != {f"https://github.com/{repo}" for repo in public}:
        raise RuntimeError("Could not confirm every public repository link")

    index = Path(os.environ["RUNNER_TEMP"]) / "expertbr-public-projects.md"
    index.write_text(public_index(view["projects"]), encoding="utf-8", newline="\n")
    readme = Path("README.md")
    readme.write_bytes(update_readme_bytes(readme.read_bytes(), profile_block(view)))


if __name__ == "__main__":
    main()
