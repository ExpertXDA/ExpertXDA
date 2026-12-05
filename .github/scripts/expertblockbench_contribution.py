"""Measure ExpertBlockbench's changes against its documented upstream base."""

import subprocess
from pathlib import Path

from expertbr.core import GENERATED, MAX_FILE_BYTES, TEXT_CONTROLS, Analyzer, decode
from expertbr.sources import (
    SourceError,
    blob_reader,
    commit_date,
    git,
    git_command,
    git_environment,
    github_objects,
    public_github,
    resolve,
    tree_entries,
)

REPOSITORY = "ExpertXDA/ExpertBlockbench"
UPSTREAM = "https://github.com/jasonjgardner/blockbench-mcp-plugin.git"
UPSTREAM_BASE = "97a8a80d3a37bf95c5e136d93d2c7da399fff753"


def changed_paths(root, base, version):
    output = git(root, "diff", "--no-ext-diff", "--no-textconv", "--find-renames",
                 "--find-copies-harder", "--name-status", "-z", "--diff-filter=ACMRT", base, version)
    fields = iter(output.split(b"\0")[:-1])
    changes = {}
    for status in fields:
        old = next(fields).decode("utf-8", "surrogateescape")
        path = next(fields).decode("utf-8", "surrogateescape") if status[:1] in (b"C", b"R") else old
        changes[path] = None if status == b"A" else old
    return changes


def replacement_lines(root, previous, current):
    current_text = decode(current)
    if current_text is None or TEXT_CONTROLS.search(current_text) or GENERATED.search(current_text[:2048]):
        return None
    previous_text = decode(previous)
    if previous_text is None or TEXT_CONTROLS.search(previous_text):
        return current

    before, after = root / "expertbr-before.txt", root / "expertbr-after.txt"
    for path, text in ((before, previous_text), (after, current_text)):
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        if normalized and not normalized.endswith("\n"):
            normalized += "\n"
        path.write_text(normalized, encoding="utf-8", newline="\n")
    result = subprocess.run(
        git_command(root, "diff", "--no-index", "--text", "--no-color", "--no-ext-diff",
                    "--no-textconv", "--unified=0", "--", str(before), str(after)),
        env=git_environment(), capture_output=True, timeout=60,
    )
    if result.returncode not in (0, 1):
        raise SourceError("Could not compare the fork with its upstream source")

    added = []
    in_hunk = False
    for line in result.stdout.split(b"\n"):
        if line.startswith(b"@@ "):
            in_hunk = True
        elif in_hunk and line.startswith(b"+"):
            added.append(line[1:] + b"\n")
    return b"".join(added)


def scan_contribution(project, history):
    source = project["source"]
    with github_objects(source["location"], source["ref"], None) as (root, version):
        root = Path(root)
        git(root, "fetch", "--quiet", "--depth=1", "--no-tags",
            UPSTREAM, f"{UPSTREAM_BASE}:refs/expertbr/upstream")
        base = resolve(root, "refs/expertbr/upstream")
        changes = changed_paths(root, base, version)
        upstream = {name: (oid, size) for name, oid, size in tree_entries(root, base, "")}
        analyzer = Analyzer(cache_path=history.path.with_name("cache.sqlite3"))

        with blob_reader(root) as read:
            def contribution_entries():
                for path, oid, size in tree_entries(root, version, ""):
                    if path not in changes:
                        continue
                    previous = upstream.get(changes[path])
                    if previous is None:
                        yield path, f"git:{oid}", size, lambda oid=oid, size=size: read(oid, size)
                        continue
                    old_oid, old_size = previous
                    if old_oid != oid and max(size, old_size) <= MAX_FILE_BYTES:
                        yield path, None, None, lambda old_oid=old_oid, old_size=old_size, oid=oid, size=size: (
                            replacement_lines(root, read(old_oid, old_size), read(oid, size))
                        )

            report = analyzer._aggregate(contribution_entries(), project["include"], project["exclude"], None)

        report.update(commit=version, committed_at=commit_date(root, version),
                      public_repository=public_github(source["location"]))
        history.append(project, report)
        return report
