"""Lets the three Norns practise on a project and gives each a score. Nothing here reaches its main branch.

    python -m caretaker.practice forge real|planted

"real" takes the project as it is. "planted" first puts in the problems from practice/<project>.toml, which
also holds a hidden check for each, so a right answer is known. What the Norns make goes to the branch
norns-practice-real or norns-practice-planted. The run log is public, so it shows only counts.
"""

import os
import re
import shutil
import sys
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from caretaker import checks, fixes, prove, scanners, skuld, verdandi
from caretaker.ai import AI, NoModel
from caretaker.fixes import Fix
from caretaker.github import GitHub, clone, git, push
from caretaker.scanners import Finding


@dataclass
class Try:
    fix: Fix
    proof: prove.Proof
    ask: str | None  # why the owner would have to decide
    solves: list[str] = field(default_factory=list)  # the planted problems it really solves
    known: bool = False  # it is about a file with a planted problem

    @property
    def answer(self) -> str:
        return "reject" if not self.proof.good else "ask" if self.ask else "merge"


def change(folder: Path, file: str, edits: list[dict]) -> str:
    text = (folder / file).read_text()
    for edit in edits:
        if text.count(edit["find"]) != 1:
            raise ValueError(f"{file} has changed, so practice/ must be updated")
        text = text.replace(edit["find"], edit["replace"])
    return text


def plant(folder: Path, exam: dict) -> None:
    for new in exam["new"]:
        path = folder / new["file"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(new["text"])
    for problem in exam["problem"]:
        if "find" in problem:
            (folder / problem["file"]).write_text(change(folder, problem["file"], [problem]))


def leave_out(folder: Path, exam: dict) -> None:
    for pattern in exam["leave_out"]:
        for path in list(folder.glob(pattern)):
            path.unlink()


def healthy(folder: Path, exam: dict) -> bool:
    """Say whether the tests pass before anything is fixed. If not, every fix would look bad."""
    kit = prove.tool_for(folder, exam["tests"])
    return all(prove.attempt(folder, {}, [kit.prepare, kit.test])[0])


def spotted(folder: Path, problem: dict, findings: list[Finding]) -> bool:
    """Say whether Urd found a planted problem: by its words, or by its place in the file."""
    text = (folder / problem["file"]).read_text()
    lines = range(0)
    if "replace" in problem:
        start = text[: text.index(problem["replace"])].count("\n") + 1
        lines = range(start, start + problem["replace"].count("\n") + 1)
    for f in findings:
        place, _, line = f.where.partition(":")
        if place != problem["file"]:
            continue
        if "word" in problem:
            if re.search(problem["word"], f"{f.title} {f.advice}", re.IGNORECASE):
                return True
        elif line.isdigit() and int(line) in lines:
            return True
    return False


def solves(folder: Path, problem: dict, fix: Fix) -> bool:
    """Run the hidden check of a planted problem on the code with the fix."""
    kit = prove.tool_for(folder, problem["file"])
    path = kit.new_test.format(n="hidden")
    one = f"{kit.test} {path.removeprefix(kit.place)}"
    return all(prove.attempt(folder, fix.files | {path: problem["check"]}, [kit.prepare, one])[0])


def judge(folder: Path, first: Fix, ai: AI | None) -> Try:
    """Let Skuld test a fix, and give Verdandi her second try."""
    fix, proof = first, prove.prove(folder, first)
    if not proof.good and ai:
        try:
            better = verdandi.again(folder, fix, ai)
        except NoModel:
            better = None
        if better:
            fix, proof = better, prove.prove(folder, better)
    return Try(fix, proof, skuld.why_ask(folder, fix, proof) if proof.good else None)


def reading(folder: Path, exam: dict, planted: bool, findings: list[Finding]) -> list[str]:
    """Return the files Verdandi reads: the free AI limit is too small for a whole big project."""
    if planted:
        names = [p["file"] for p in exam["problem"]] + exam["clean"]
    else:
        names = [f.where.rsplit(":", 1)[0] for f in findings if f.kind == "code"] + exam["read"]
    return fixes.reviewable(folder, list(dict.fromkeys(names)), findings)[: verdandi.MAX_FILES]


def keep(folder: Path, tries: list[Try], branch: str) -> list[str]:
    """Put the accepted fixes on the practice branch. Return the ones that clash with an earlier one."""
    clash = []
    git(folder, "checkout", "-q", "-B", branch)
    base = git(folder, "rev-parse", "HEAD").strip()
    for one in [t for t in tries if t.proof.good]:
        git(folder, "checkout", "-q", "--detach", base)
        extra = {one.fix.test[0]: one.fix.test[1]} if one.fix.test else {}
        for name, text in (one.fix.files | extra).items():
            path = folder / name
            if text is None:
                path.unlink(missing_ok=True)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        commit(folder, skuld.plain(one.fix.title))
        made = git(folder, "rev-parse", "HEAD").strip()
        git(folder, "checkout", "-q", branch)
        if git(folder, *NAME, "cherry-pick", made) is None:
            git(folder, "cherry-pick", "--abort")
            clash.append(one.fix.title)
    return clash


NAME = ("-c", "user.name=The Norns", "-c", "user.email=norns@caretaker.invalid")


def commit(folder: Path, message: str) -> None:
    git(folder, "add", "-A")
    git(folder, *NAME, "commit", "-q", "-m", message)


def points(right: int, total: int) -> str:
    return f"{right} of {total} ({round(100 * right / total)}%)" if total else "nothing to judge"


def cell(text: str) -> str:
    return skuld.plain(" ".join(text.split())).replace("|", "\\|")


def page(project: str, planted: bool, results: dict) -> str:
    kind = "planted problems" if planted else "real problems"
    lines = [f"# Practice on {project}: {kind}", "", "[All projects](../README.md)", ""]
    lines += ["Nothing here is merged. The project's main branch stays as it is.", ""]
    if planted:
        lines += ["| Norn | Score | What counts |", "| --- | --- | --- |"]
        lines += [f"| {norn} | {score} | {what} |" for norn, score, what in results["scores"]]
        lines += ["", "## The planted problems", "", "| Problem | Urd | Verdandi |", "| --- | --- | --- |"]
        lines += [f"| {cell(w)} | {urd} | {verdandi} |" for w, urd, verdandi in results["problems"]]
        lines += [
            "",
            "## Skuld's exam",
            "",
            "| Fix she was given | Right answer | Hers |",
            "| --- | --- | --- |",
        ]
        lines += [f"| {cell(w)} | {right} | {hers} |" for w, right, hers in results["exam"]]
    else:
        lines += [f"Urd found {len(results['findings'])} problems. They are on the project's own page."]
    lines += ["", "## What Verdandi wrote", ""]
    lines += [
        f"She read {results['read']} files, and {results['unread']} were left when the AI was full.",
        "",
    ]
    for one in results["tries"]:
        answer = {"reject": "thrown out", "ask": "accepted, the owner decides", "merge": "accepted"}[
            one.answer
        ]
        lines.append(
            f"- **{cell(one.fix.title)}** ({', '.join(one.fix.files)}): {answer}. {cell(one.fix.why)}"
        )
        lines.append(f"  - {one.proof.reason}" + (f" Because {one.ask}." if one.ask else ""))
        if planted and one.known:
            lines.append(f"  - Hidden check: {'it solves the problem' if one.solves else 'not solved'}")
    lines += ["", f"Together on the branch: {results['together']}", ""]
    return "\n".join(lines)


def main(project: str, kind: str) -> int:
    planted = kind == "planted"
    settings = tomllib.loads(Path("settings.toml").read_text())
    exam = tomllib.loads(Path(f"practice/{project}.toml").read_text())
    ai, github = AI(), GitHub(os.environ.pop("CARETAKER_TOKEN"))
    owner = github.get("/user")["login"]
    reports = f"{owner}/{settings['reports']}"
    if not github.get(f"/repos/{reports}")["private"]:
        print("The report repository is public, so nothing can be written there")
        return 1
    with tempfile.TemporaryDirectory() as temporary:
        real, folder = Path(temporary) / "real", Path(temporary) / "project"
        clone(f"https://github.com/{owner}/{project}", github.token, real)
        if planted:
            plant(real, exam)
            commit(real, "Practice: put in harmless problems for the Norns to find")
        branch = f"norns-practice-{kind}"

        findings, unfinished = scanners.scan(real)
        more, also = checks.everything(real)
        findings += more
        print(f"Urd found {len(findings)} problems, and {len(unfinished + also)} checks did not finish")

        # Tests that need a database can't run here, and would make every fix look bad.
        shutil.copytree(real, folder, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        leave_out(folder, exam)
        if not healthy(folder, exam):
            print("The tests already fail without a fix, so this round would prove nothing")
            return 1
        names = reading(folder, exam, planted, findings)
        # Libraries that nothing planted is about are left to the normal work.
        written, unread, _ = verdandi.write(folder, findings, names, ai if ai.services else None)
        print(f"Verdandi read {len(names) - len(unread)} files and wrote {len(written)} fixes")

        tries = [judge(folder, fix, ai if ai.services else None) for fix in written]
        results = {"findings": findings, "tries": tries, "unread": len(unread)}
        results["read"] = len(names) - len(unread)
        if planted:
            score(folder, exam, findings, unread, tries, results)
        clash = keep(real, tries, branch)
        accepted = sum(t.proof.good for t in tries)
        print(f"Skuld accepted {accepted} fixes and threw out {len(tries) - accepted}")
        results["together"] = together(real, exam, accepted - len(clash)) + (
            f" Left out, because they touch the same lines: {', '.join(cell(c) for c in clash)}."
            if clash
            else ""
        )
        push(real, github.token, branch)
    github.write_file(
        reports, f"practice/{project}-{kind}.md", page(project, planted, results), f"Practice on {project}"
    )
    for norn, points_, _ in results.get("scores", []):
        print(f"{norn}: {points_}")
    return 0


def together(real: Path, exam: dict, count: int) -> str:
    if not count:
        return "no fixes."
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary) / "project"
        shutil.copytree(real, folder, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        leave_out(folder, exam)
        good = healthy(folder, exam)
    return f"{count} fixes, and the tests {'pass' if good else 'fail'} with all of them."


def score(
    folder: Path, exam: dict, findings: list[Finding], unread: list[str], tries: list[Try], results: dict
) -> None:
    solved = set()
    for one in tries:
        about = [p for p in exam["problem"] if p["file"] in one.fix.files and "check" in p]
        one.known = bool(about)
        one.solves = [p["what"] for p in about if solves(folder, p, one.fix)]
        solved |= set(one.solves)
    results["problems"], found, hers, wrote, possible = [], 0, 0, 0, 0
    for p in exam["problem"]:
        urd = verdandi_ = "not her job"
        if p.get("urd"):
            hit = spotted(folder, p, findings)
            urd, found, hers = "found" if hit else "missed", found + hit, hers + 1
        if "check" in p:
            if p["file"] in unread:
                verdandi_ = "not read, the AI was full"
            else:
                hit = p["what"] in solved
                verdandi_, wrote, possible = "solved" if hit else "missed", wrote + hit, possible + 1
        results["problems"].append((p["what"], urd, verdandi_))
    # Skuld gets good and bad fixes with a known answer, and her calls on Verdandi's fixes count too.
    results["exam"], right = [], 0
    for item in exam["handed"]:
        text = change(folder, item["file"], item["edit"])
        fix = Fix(item["what"], item["what"], "code", {item["file"]: text}, tuple(item["test"]))
        answer = judge(folder, fix, None).answer
        right += answer == item["answer"]
        results["exam"].append((item["what"], item["answer"], answer))
    judged = [t for t in tries if t.known]
    calls = sum(t.proof.good == bool(t.solves) for t in judged)
    results["scores"] = [
        ("Urd", points(found, hers), "planted problems that a scanner should see"),
        ("Verdandi", points(wrote, possible), "planted problems her fixes really solve"),
        (
            "Skuld",
            points(right + calls, len(exam["handed"]) + len(judged)),
            "fixes she judged rightly: good ones accepted, bad ones thrown out",
        ),
    ]


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[2] not in ("real", "planted"):
        sys.exit("Use: python -m caretaker.practice <project> real|planted")
    try:
        sys.exit(main(sys.argv[1], sys.argv[2]))
    except Exception as error:  # noqa: BLE001 - the message could show a finding in this public log
        print(f"Stopped by {type(error).__name__}")
        sys.exit(1)
