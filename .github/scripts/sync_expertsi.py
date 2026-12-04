"""Publish the measured public-project list to the ExpertSI document."""

import os
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from expertbr.publish import update_readme_bytes
from update_expertbr import github, ssh_environment

REMOTE = "ssh://git@ssh.github.com:443/ExpertXDA/ExpertBr.git"
DOC = Path("docs/EXPERTSI.md")


def main():
    key_text = os.environ.pop("EXPERTBR_DOCS_SSH_KEY")
    listing = (Path(os.environ["RUNNER_TEMP"]) / "expertbr-public-projects.md").read_text(encoding="utf-8")
    with TemporaryDirectory(prefix="expertbr-docs-") as directory:
        root = Path(directory)
        key = root / "identity"
        key.touch(mode=0o600)
        key.write_text(key_text, encoding="ascii")
        known_hosts = root / "known_hosts"
        known_hosts.write_text("".join(
            f"[ssh.github.com]:443 {value}\n" for value in github("meta", "")["ssh_keys"]
        ), encoding="ascii")
        env = ssh_environment(key, known_hosts)
        checkout = root / "docs-repo"
        checkout.mkdir()

        def git(*args, check=True):
            return subprocess.run(
                ["git", "-C", str(checkout), *args], env=env, check=check, timeout=60,
            )

        git("init", "--quiet")
        git("config", "user.name", "github-actions[bot]")
        git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
        for attempt in range(3):
            git("fetch", "--quiet", "--depth=1", REMOTE, "refs/heads/main")
            git("checkout", "--quiet", "--detach", "FETCH_HEAD")
            path = checkout / DOC
            original = path.read_bytes()
            updated = update_readme_bytes(original, listing)
            if updated == original:
                print("ExpertSI public-project links are up to date.")
                return
            path.write_bytes(updated)
            git("add", "--", str(DOC))
            git("diff", "--cached", "--check")
            git("commit", "--quiet", "-m", "Sync the ExpertSI public project index")
            if git("push", "--quiet", REMOTE, "HEAD:refs/heads/main", check=False).returncode == 0:
                print("Published the ExpertSI public-project index.")
                return
            time.sleep(attempt + 1)
        raise RuntimeError("Could not publish the ExpertSI project index")


if __name__ == "__main__":
    main()
