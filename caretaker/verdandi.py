"""Verdandi, "what is becoming": writes small fixes for what Urd found. She never opens a pull request."""

import re
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from caretaker import clean, fixes, locks, prove, report
from caretaker.ai import AI, NoAnswer, NoModel
from caretaker.fixes import Fix
from caretaker.github import GitHub, clone, git, head
from caretaker.scanners import Finding
from caretaker.well import Well

MAX_FILES = 15  # on each run, so one big project doesn't use up the free AI limit of a day
LONGEST = timedelta(minutes=60)  # after that, the next run goes on
PAUSE = timedelta(hours=6)  # when every AI service is full


def changed_files(folder: Path, since: str | None) -> list[str]:
    """Files changed after a commit, or all files if that commit is unknown."""
    names = git(folder, "diff", "--name-only", "-z", "--diff-filter=d", since, "HEAD") if since else None
    if names is None:
        names = git(folder, "ls-files", "-z")
    if names is None:  # not a git project, when trying the caretaker on a folder
        return [str(p.relative_to(folder)) for p in sorted(folder.rglob("*")) if p.is_file()]
    return [n for n in names.split("\0") if n]


def write(
    folder: Path, findings: list[Finding], names: list[str], ai: AI | None
) -> tuple[list[Fix], list[str], bool]:
    """Return the fixes, the files that are still to be read, and whether an AI service answered."""
    written = fixes.library_fixes(folder, findings)
    written += locks.lock_fixes(folder, findings)
    if not ai:
        return written, [], True
    taken: set[str] = set()

    def test_path(name: str) -> str | None:
        """Give a new test its own file, so an existing test is never changed."""
        kit = prove.tool_for(folder, name)
        if not kit or not kit.new_test:
            return None
        number = 1
        while True:
            path = kit.new_test.format(n=f"{re.sub(r'\W', '_', Path(name).stem)}_{number}")
            if path not in taken and not (folder / path).exists():
                taken.add(path)
                return path
            number += 1

    unread, later = fixes.reviewable(folder, names, findings), []
    for name in unread[:MAX_FILES]:
        try:
            kit = prove.tool_for(folder, name)
            place = kit.place if kit else ""
            written += fixes.code_fixes(folder, name, findings, ai, test_path, place)
        except NoAnswer as error:
            if error.later:
                later.append(name)
        except NoModel:
            return written, later + unread, False
        unread = unread[1:]
    return written, later + unread, not later


def again(folder: Path, fix: Fix, ai: AI | None) -> Fix | None:
    """Make the second try for a fix that Skuld sent back."""
    if fix.other:
        return fix.other
    if ai and fix.failure and fix.question:
        return fixes.second_try(folder, fix, ai)
    return None


def queue(well: Well) -> dict[str, set[tuple]]:
    """Return what waits for her, for each project."""
    items = {key: {("read", p["checked"])} for key, p in well.projects.items() if well.ready(p)}
    for r in well.fixes:
        if r["status"] == "back" and r["project"] in well.projects:
            items.setdefault(r["project"], set()).add((r["id"], r["tries"]))
    return items


def work(github: GitHub, well: Well, ai: AI) -> None:
    """Take one project after the other from the queue, also what comes in meanwhile, but nothing twice."""
    start, seen, done, count = datetime.now(UTC), set(), set(), 0
    while datetime.now(UTC) - start < LONGEST:
        waiting = {key: items for key, items in queue(well).items() if items - seen}
        if not waiting:
            break
        key = next(iter(waiting))
        project = well.projects[key]
        well.now("verdandi", len(done), len(done | waiting.keys()), project["name"])
        items = queue(well).get(key, set())  # it may have changed when she saved
        seen |= items | waiting[key]
        done.add(key)
        if key not in well.projects:
            continue
        # Code of a private project is never shown to an AI service.
        helper = None if project["private"] else ai
        checked = project.get("checked")
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary) / "project"
            try:
                clone(project["clone_url"], github.token, folder)
            except subprocess.SubprocessError:
                continue  # the next run tries again
            count += second_tries(well, key, folder, helper)
            if well.ready(project):
                count += new_fixes(well, key, folder, helper, checked)
        well.save()
        well.pass_on("verdandi")
        print(f"Worked on {report.count(len(done), 'project')}")
    if done:
        well.did("verdandi", f"wrote {report.count(count, 'fix')} for {report.count(len(done), 'project')}")
    well.finish("verdandi")
    well.pass_on("verdandi")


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


def stale(record: dict, folder: Path) -> bool:
    """Say whether a fix that waits for Skuld is for older code. She throws it out, so it is written again."""
    if record["status"] != "written":
        return False
    changed = git(folder, "diff", "--name-only", "-z", record["commit"], "HEAD")
    return changed is None or bool(set(changed.split("\0")) & set(record["fix"]["files"]))


def new_fixes(well: Well, key: str, folder: Path, ai: AI | None, checked: str | None) -> int:
    project = well.projects[key]
    now = head(folder)
    # A project from before there was a list of unread files is read from the start.
    since = project.get("commit") if "unread" in project else None
    left_out = tuple(well.settings["skip"].get(project["name"], ()))
    names = [
        n
        for n in dict.fromkeys(changed_files(folder, since) + project.get("unread", []))
        if not (left_out and n.startswith(left_out))
    ]
    findings = [Finding(**f) for f in project["findings"]]
    written, unread, answered = [], [], True
    if project["name"] in well.settings["fix"]:
        written, unread, answered = write(folder, findings, names, ai)
    if project["name"] in well.settings["clean"] and (cleaned := clean.fix(folder)):
        written.append(cleaned)
    # Don't write what is already there, or what failed on this same code.
    old = {
        r["fix"]["key"] or r["fix"]["title"]
        for r in well.fixes
        if r["project"] == key
        and (
            r["commit"] == now
            or (r["status"] not in ("thrown", "merged", "accepted") and not stale(r, folder))
            or (r["status"] == "merged" and r["fix"]["kind"] == "code")  # also when the owner undid it
        )
    }
    new = [fix for fix in written if (fix.key or fix.title) not in old]
    for fix in new:
        well.add(key, fix, now)
    project.update(commit=now, unread=unread, written_for=checked)
    if not answered:
        project["ai_after"] = (datetime.now(UTC) + PAUSE).isoformat()
    return len(new)
