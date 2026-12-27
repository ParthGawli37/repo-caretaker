"""Verdandi, "what is becoming": writes small fixes for what Urd found. She never opens a pull request."""

import re
import subprocess
import tempfile
from pathlib import Path

from caretaker import fixes, locks, prove, report
from caretaker.ai import AI, NoModel
from caretaker.fixes import Fix
from caretaker.github import GitHub, clone, git, head
from caretaker.scanners import Finding
from caretaker.well import Well

MAX_FILES = 10
MAX_TRIES = 3


def changed_files(folder: Path, since: str | None) -> list[str]:
    """Files changed after a commit, or all files if that commit is unknown."""
    names = git(folder, "diff", "--name-only", "-z", "--diff-filter=d", since, "HEAD") if since else None
    if names is None:
        names = git(folder, "ls-files", "-z")
    if names is None:  # not a git project, when trying the caretaker on a folder
        return [str(p.relative_to(folder)) for p in sorted(folder.rglob("*")) if p.is_file()]
    return [n for n in names.split("\0") if n]


def write(folder: Path, findings: list[Finding], names: list[str], ai: AI | None) -> tuple[list[Fix], bool]:
    """Return the fixes, and whether the AI answered for every file."""
    written = fixes.library_fixes(folder, findings)
    if fix := locks.lock_fix(folder, findings):
        written.append(fix)
    if not ai:
        return written, True
    kit = prove.tool(folder)
    taken: set[str] = set()

    def test_path(name: str) -> str | None:
        """Give a new test its own file, so an existing test is never changed."""
        if not kit or not kit.new_test:
            return None
        number = 1
        while True:
            path = kit.new_test.format(n=f"{re.sub(r'\W', '_', Path(name).stem)}_{number}")
            if path not in taken and not (folder / path).exists():
                taken.add(path)
                return path
            number += 1

    try:
        for name in fixes.reviewable(folder, names)[:MAX_FILES]:
            written += fixes.code_fixes(folder, name, findings, ai, test_path)
    except NoModel:
        return written, False
    return written, True


def again(folder: Path, fix: Fix, ai: AI | None) -> Fix | None:
    """Make the second try for a fix that Skuld sent back."""
    if fix.other:
        return fix.other
    if ai and fix.failure and fix.question:
        return fixes.second_try(folder, fix, ai)
    return None


def work(github: GitHub, well: Well, ai: AI) -> None:
    keys = {k for k, p in well.projects.items() if p.get("for_verdandi")}
    keys |= {r["project"] for r in well.fixes if r["status"] == "back"}
    count = 0
    for number, key in enumerate(sorted(keys), 1):
        project = well.projects[key]
        well.show(("verdandi", number - 1, len(keys), project["name"]))
        # Code of a private project is never shown to an AI service.
        helper = ai if ai.services and not project["private"] else None
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary) / "project"
            try:
                clone(project["clone_url"], github.token, folder)
            except subprocess.SubprocessError:
                continue  # the next run tries again
            count += second_tries(well, key, folder, helper)
            if project.get("for_verdandi"):
                count += new_fixes(well, key, folder, helper)
        well.save()
        print(f"Worked on {number} of {len(keys)}")
    well.did("verdandi", f"wrote {report.count(count, 'fix')} for {report.count(len(keys), 'project')}")
    well.show()
    well.save()
    well.tell_workflow()


def second_tries(well: Well, key: str, folder: Path, ai: AI | None) -> int:
    count = 0
    for record in [r for r in well.fixes if r["project"] == key and r["status"] == "back"]:
        try:
            better = again(folder, Fix.from_dict(record["fix"]), ai)
        except NoModel:
            better = None
        if better:
            record.update(fix=better.as_dict(), tries=record["tries"] + 1, commit=head(folder))
            well.mark(record, "written")
            count += 1
        else:
            well.mark(record, "thrown", record["reason"])
    return count


def new_fixes(well: Well, key: str, folder: Path, ai: AI | None) -> int:
    project = well.projects[key]
    since, now = project["commit"], head(folder)
    left_out = tuple(well.settings["skip"].get(project["name"], ()))
    names = [n for n in changed_files(folder, since) if not (left_out and n.startswith(left_out))]
    findings = [Finding(**f) for f in project["findings"]]
    written, complete = write(folder, findings, names, ai)
    # Don't write what is already there, or what failed on this same code.
    old = {
        r["fix"]["key"] or r["fix"]["title"]
        for r in well.fixes
        if r["project"] == key and (r["status"] not in ("thrown", "merged", "accepted") or r["commit"] == now)
    }
    new = [fix for fix in written if (fix.key or fix.title) not in old]
    for fix in new:
        well.add(key, fix, now, since)
    if complete:
        project.update(commit=now, for_verdandi=False)
    else:  # no AI service answered: try a few times, then wait for the next change or Monday
        project["ai_tries"] += 1
        project["for_verdandi"] = project["ai_tries"] < MAX_TRIES
    return len(new)
