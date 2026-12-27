"""Finds problems in one project, writes fixes and keeps only the ones that are proven."""

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from caretaker import fixes, locks, prove
from caretaker.ai import AI, NoModel
from caretaker.fixes import Fix
from caretaker.github import GitHub
from caretaker.scanners import Finding

MAX_FILES = 10
MAX_OPEN = 3


@dataclass
class Outcome:
    proven: list[tuple[Fix, str]] = field(default_factory=list)
    dropped: list[tuple[Fix, str]] = field(default_factory=list)
    ai_unavailable: bool = False


def changed_files(folder: Path, since: str | None) -> list[str]:
    """Files changed after a commit, or all files if that commit is unknown."""

    def git(*arguments: str) -> list[str] | None:
        done = subprocess.run(["git", "-C", str(folder), *arguments], capture_output=True, text=True)  # noqa: S603, S607
        return [n for n in done.stdout.split("\0") if n] if done.returncode == 0 else None

    names = git("diff", "--name-only", "-z", "--diff-filter=d", since, "HEAD") if since else None
    if names is None:
        names = git("ls-files", "-z")
    if names is None:  # not a git project, when trying the caretaker on a folder
        names = [str(p.relative_to(folder)) for p in sorted(folder.rglob("*")) if p.is_file()]
    return names


def improve(folder: Path, findings: list[Finding], names: list[str], ai: AI | None) -> Outcome:
    outcome = Outcome()
    proposals = fixes.library_fixes(folder, findings)
    if fix := locks.lock_fix(folder, findings):
        proposals.append(fix)
    if ai:
        kit = prove.tool(folder)

        def test_path(name: str, number: int) -> str | None:
            if not kit or not kit.new_test:
                return None
            return kit.new_test.format(n=f"{re.sub(r'\W', '_', Path(name).stem)}_{number + 1}")

        try:
            for name in fixes.reviewable(folder, names)[:MAX_FILES]:
                proposals += fixes.code_fixes(folder, [name], findings, ai, test_path)
        except NoModel:
            outcome.ai_unavailable = True
    for fix in proposals:
        while fix:
            good, reason = prove.prove(folder, fix)
            (outcome.proven if good else outcome.dropped).append((fix, reason))
            fix = None if good else next_try(folder, fix, ai, outcome)
    return outcome


def next_try(folder: Path, fix: Fix, ai: AI | None, outcome: Outcome) -> Fix | None:
    if fix.other or not (ai and fix.failure and fix.question):
        return fix.other
    try:
        return fixes.second_try(folder, fix, ai)
    except NoModel:
        outcome.ai_unavailable = True
        return None


def plain(text: str) -> str:
    """Take out mentions and links: the text can come from a model that read a stranger's code."""
    return re.sub(r"[<>\[\]`]", "", text.replace("@", "@\u200b")).replace("://", ":\u200b//")


def description(fix: Fix, proof: str) -> str:
    return "\n".join(
        [
            f"**What was wrong:** {plain(fix.why)}",
            "",
            f"**What changed:** {', '.join(f'`{name}`' for name in fix.files)}",
            "",
            f"**What was tested:** {proof}",
            "",
            f"Found by {fix.found_by}. Nothing is merged until you merge it. If you close this pull request, "
            "the caretaker won't suggest this fix again.",
        ]
    )


def branch(fix: Fix) -> str:
    return "caretaker/" + re.sub(r"[^a-z0-9]+", "-", (fix.key or fix.title).lower()).strip("-")[:60]


def send(github: GitHub, repository: dict, outcome: Outcome) -> int:
    """Open pull requests, but never more than MAX_OPEN at a time, and never the same one twice."""
    name, base = repository["full_name"], repository["default_branch"]
    owner = name.split("/")[0]
    waiting = github.get(f"/repos/{name}/pulls", state="open", per_page=100)
    room = MAX_OPEN - sum(p["head"]["ref"].startswith("caretaker/") for p in waiting)
    sent = 0
    for fix, proof in outcome.proven:
        if sent >= room:
            break
        ref = branch(fix)
        if github.get(f"/repos/{name}/pulls", state="all", head=f"{owner}:{ref}"):
            continue
        start = github.get(f"/repos/{name}/git/ref/heads/{base}")["object"]["sha"]
        github.post(f"/repos/{name}/git/refs", {"ref": f"refs/heads/{ref}", "sha": start}, exists_ok=True)
        files = fix.files | ({fix.test[0]: fix.test[1]} if fix.test else {})
        for path, text in files.items():
            github.write_file(name, path, text, plain(fix.title), ref)
        body = {"title": plain(fix.title), "head": ref, "base": base, "body": description(fix, proof)}
        github.post(f"/repos/{name}/pulls", body)
        sent += 1
    return sent
