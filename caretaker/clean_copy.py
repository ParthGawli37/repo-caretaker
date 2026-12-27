"""Puts a clean copy of a project, without its old commits, into an empty repository of the same owner.

The owner starts it by hand on GitHub. It never changes the project itself, and it stops when the new
repository is not empty or when the copy still holds a key or private data. Databases and recordings are never
copied. What the copy shows in their place comes from examples/<project>, which a person has read.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx

from caretaker import checks, clean, scanners
from caretaker.github import GitHub, clone, with_token

EXAMPLES = Path(__file__).parent.parent / "examples"


class Stopped(Exception):
    """The message is shown in the public log, so it never holds a name or a finding."""


def is_empty(github: GitHub, full_name: str) -> bool:
    response = github.request("GET", f"/repos/{full_name}/commits", params={"per_page": 1})
    if response.status_code == 409:  # GitHub's answer for a repository without any commit
        return True
    if response.status_code == 404:
        raise Stopped("The new repository was not found. Create it first, and leave it empty.")
    response.raise_for_status()
    return False


def prepare(folder: Path, project: str, who: dict) -> int:
    """Clean a downloaded project and give it one new commit. Return how many files changed."""
    shutil.rmtree(folder / ".git")
    subprocess.run(["git", "init", "-q", "-b", "main", str(folder)], check=True)  # noqa: S603, S607
    subprocess.run(["git", "-C", str(folder), "add", "-Af"], check=True)  # noqa: S603, S607
    new = clean.changes(folder, for_others=True)
    for name, content in new.items():
        path = folder / name
        if content is None:
            path.unlink()
        else:
            path.write_text(content, newline="")
    examples = EXAMPLES / project
    if examples.is_dir():
        shutil.copytree(examples, folder, dirs_exist_ok=True)
    # The token may not write workflows, and a copy to show needs none.
    shutil.rmtree(folder / ".github" / "workflows", ignore_errors=True)
    subprocess.run(["git", "-C", str(folder), "add", "-Af"], check=True)  # noqa: S603, S607
    if checks.private_data(folder, tests=True):
        raise Stopped("The copy still holds what looks like private data, so nothing was sent.")
    if scanners.keys(folder):
        raise Stopped("The copy still holds what looks like a key, so nothing was sent.")
    # The address that GitHub made for the owner, not their own.
    email = f"{who['id']}+{who['login']}@users.noreply.github.com"
    settings = ["-c", f"user.name={who['login']}", "-c", f"user.email={email}", "-c", "commit.gpgsign=false"]
    command = ["git", "-C", str(folder), *settings, "commit", "-q", "-m", "A clean copy without old history"]
    subprocess.run(command, check=True)  # noqa: S603
    return len(new)


def make(github: GitHub, owner: str, project: str, target: str) -> int:
    if not project or not target or project.lower() == target.lower():
        raise Stopped("Give the name of a project and the name of another, empty repository.")
    for name in (project, target):
        if not name.replace("-", "").replace("_", "").replace(".", "").isalnum():
            raise Stopped("Give only the names, without a link or an owner.")
    if not is_empty(github, f"{owner}/{target}"):
        raise Stopped("The new repository is not empty, so I did not touch it.")
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary) / "project"
        clone(f"https://github.com/{owner}/{project}.git", github.token, folder)
        changed = prepare(folder, project, github.get(f"/users/{owner}"))
        address = f"https://github.com/{owner}/{target}.git"
        command = ["git", "-C", str(folder), "push", "--quiet", address, "main"]  # never with --force
        subprocess.run(command, env=with_token(github.token), check=True, capture_output=True)  # noqa: S603
    return changed


def main() -> int:
    # Read from the file of the event, because the log is public and shows what is passed on in other ways.
    inputs = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())["inputs"]
    github = GitHub(os.environ.pop("CARETAKER_TOKEN"))
    try:
        owner = os.environ["GITHUB_REPOSITORY_OWNER"]
        changed = make(github, owner, inputs["project"].strip(), inputs["new_repository"].strip())
    except Stopped as reason:
        print(f"::error::{reason}")
        return 1
    except (httpx.HTTPError, subprocess.SubprocessError, scanners.ScanFailed) as error:
        print(f"::error::Stopped by {type(error).__name__}. Nothing was changed in the project.")
        return 1
    print(f"::notice::Done. {changed} files cleaned or left out. Read the copy before you share it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
