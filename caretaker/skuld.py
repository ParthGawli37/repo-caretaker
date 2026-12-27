"""Skuld, "what shall be": tests each fix, throws bad ones out and opens the pull requests.

She has no AI: only tests and fixed rules decide. She is the only one who merges, and only small, fully
tested fixes.
"""

import difflib
import re
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from caretaker import prove, report, starts
from caretaker.fixes import Fix, version_key
from caretaker.github import GitHub, clone, git, head
from caretaker.prove import Proof
from caretaker.well import Well

MAX_OPEN = 3
MOST_MERGES = 3  # per project in 7 days, so a chain of fixes can't run on without the owner
MOST_LINES = 5
LONGEST = timedelta(minutes=100)  # after that, the next run goes on
CHECKS_START = timedelta(minutes=5)  # GitHub needs a moment before its checks show up
SENSITIVE = re.compile(
    r"auth|login|passw|secret|token|credential|api.?key|private.?key|session|cookie|crypt|hash|jwt|permission|"
    r"role|payment|workflow|deploy",
    re.IGNORECASE,
)


def big_step(old: str, new: str) -> bool:
    """Say whether a library moves to a new main version, which may work differently. So does 0.4 to 0.5."""
    before, after = version_key(old), version_key(new)
    size = 2 if before[:1] == (0,) else 1
    return not before or before[:size] != after[:size]


def why_ask(folder: Path, fix: Fix, proof: Proof) -> str | None:
    """Return why the owner must decide about this fix, or None if it is small and fully tested."""
    if fix.kind == "private":
        return "only you know what is really private"
    if not proof.full:
        return "it is not fully tested"
    if fix.kind == "library":
        if not fix.steps:
            return "I can't tell how big the update is"
        big = [name for name, old, new in fix.steps if big_step(old, new)]
        return f"it moves to a new main version of {', '.join(big)}" if big else None
    if len(fix.files) != 1 or not fix.test or (folder / fix.test[0]).exists():
        return "it changes more than one file"
    [(name, new)] = fix.files.items()
    old = (folder / name).read_text(errors="replace")
    lines = [
        line
        for line in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0)
        if line[:1] in "+-" and not line.startswith(("+++", "---"))
    ]
    if max(sum(line[0] == sign for line in lines) for sign in "+-") > MOST_LINES:
        return f"it changes more than {MOST_LINES} lines"
    if SENSITIVE.search(name) or any(SENSITIVE.search(line) for line in lines):
        return "it touches code for logins, keys or permissions"
    if not proof.crash:
        return "it changes what the code answers, and only you know which answer is right"
    return None


def plain(text: str) -> str:
    """Take out mentions and links: the text can come from a model that read a stranger's code."""
    return re.sub(r"[<>\[\]`]", "", text.replace("@", "@\u200b")).replace("://", ":\u200b//")


def description(fix: Fix, proof: Proof, ask: str | None) -> str:
    if ask:
        end = f"**This waits for you**, because {ask}. If you close it, you won't get this fix again."
    else:
        end = "Small and fully tested: Skuld merges it when the checks on GitHub pass. Close it to stop her."
    parts = [
        f"**What was wrong:** {plain(fix.why)}",
        f"**What changed:** {', '.join(f'`{name}`' for name in fix.files)}",
        f"**What was tested:** {proof.reason}",
        end,
        f"Found by {fix.found_by}.",
    ]
    return "\n\n".join(parts)


def branch(fix: Fix) -> str:
    return "caretaker/" + re.sub(r"[^a-z0-9]+", "-", (fix.key or fix.title).lower()).strip("-")[:60]


def open_pull(github: GitHub, project: dict, fix: Fix, body: str, commit: str) -> dict:
    name, ref = project["full_name"], branch(fix)
    github.post(f"/repos/{name}/git/refs", {"ref": f"refs/heads/{ref}", "sha": commit}, exists_ok=True)
    for path, text in (fix.files | ({fix.test[0]: fix.test[1]} if fix.test else {})).items():
        if text is None:
            github.delete_file(name, path, plain(fix.title), ref)
        else:
            github.write_file(name, path, text, plain(fix.title), ref)
    data = {"title": plain(fix.title), "head": ref, "base": project["default_branch"], "body": body}
    return github.post(f"/repos/{name}/pulls", data)


def merges_this_week(well: Well, key: str) -> int:
    start = (datetime.now(UTC) - timedelta(days=7)).isoformat()
    return sum(r["project"] == key and r["status"] == "merged" and r["when"] > start for r in well.fixes)


def judge(github: GitHub, well: Well, key: str, record: dict, folder: Path) -> None:
    project, fix, now = well.projects[key], Fix.from_dict(record["fix"]), head(folder)
    if record["commit"] != now:
        changed = git(folder, "diff", "--name-only", "-z", record["commit"], "HEAD")
        if changed is None or set(changed.split("\0")) & set(fix.files):
            if record["url"]:
                well.mark(record, "yours", "the same file changed in the project")
                return
            # Written for old code. Urd sees the change too, so Verdandi reads these files again.
            well.mark(record, "thrown", "the project changed in the meantime")
            return
    owner = project["full_name"].split("/")[0]
    if not record["url"]:
        earlier = github.get(
            f"/repos/{project['full_name']}/pulls", state="all", head=f"{owner}:{branch(fix)}"
        )
        if earlier:
            record["url"] = earlier[0]["html_url"]
            well.mark(record, "yours" if earlier[0]["state"] == "open" else "closed", "suggested before")
            return

    if record["status"] != "proven" or record["commit"] != now:
        proof = prove.prove(folder, fix)
        record["commit"], record["proof"] = now, [proof.good, proof.reason, proof.full, proof.crash]
        if not proof.good:
            record["fix"]["failure"] = fix.failure
            if record["url"]:
                well.mark(record, "yours", f"after a change in the project, {proof.reason}")
            elif record["tries"] == 0 and (fix.other or (fix.question and fix.failure)):
                well.mark(record, "back", proof.reason)
            else:
                well.mark(record, "thrown", proof.reason)
            return
    proof = Proof(*record["proof"])

    settings = well.settings
    ask = why_ask(folder, fix, proof)
    if not settings["auto_merge"] or project["name"] in settings["never_merge"]:
        ask = ask or "merging without you is switched off for this project"
    elif merges_this_week(well, key) >= MOST_MERGES:
        ask = ask or f"{MOST_MERGES} fixes were already merged without you this week"
    if not record["url"]:
        waiting = github.get(f"/repos/{project['full_name']}/pulls", state="open", per_page=100)
        if sum(p["head"]["ref"].startswith("caretaker/") for p in waiting) >= MAX_OPEN:
            well.mark(record, "proven", f"{MAX_OPEN} pull requests are already open")
            return
        record["url"] = open_pull(github, project, fix, description(fix, proof, ask), now)["html_url"]
    well.mark(record, "yours" if ask else "waiting", ask or "the checks on GitHub must pass first")


def follow(github: GitHub, well: Well, record: dict) -> None:
    """See what happened to an open pull request, and merge it if everything is right."""
    project = well.projects[record["project"]]
    name = project["full_name"]
    pull = github.get(f"/repos/{name}/pulls/{record['url'].rsplit('/', 1)[1]}")
    if pull["merged"] or pull["state"] == "closed":
        well.mark(record, "accepted" if pull["merged"] else "closed")
        return
    if record["status"] != "waiting":
        return
    # Only what Skuld tested may go in: the same change, on the same code.
    files = {f["filename"] for f in github.get(f"/repos/{name}/pulls/{pull['number']}/files", per_page=100)}
    fix = Fix.from_dict(record["fix"])
    expected = set(fix.files) | ({fix.test[0]} if fix.test else set())
    if files != expected or any(
        github.read_file(name, path, pull["head"]["sha"])[0] != text
        for path, text in (fix.files | ({fix.test[0]: fix.test[1]} if fix.test else {})).items()
    ):
        well.mark(record, "yours", "the pull request was changed")
        return
    base = github.get(f"/repos/{name}/git/ref/heads/{project['default_branch']}")["object"]["sha"]
    if base != record["commit"]:
        well.mark(record, "written", "the project changed, so it is tested again")
        return
    runs = github.get(f"/repos/{name}/actions/runs", head_sha=pull["head"]["sha"], per_page=100)[
        "workflow_runs"
    ]
    age = datetime.now(UTC) - datetime.fromisoformat(pull["created_at"])
    if any(r["status"] != "completed" for r in runs) or (not runs and age < CHECKS_START):
        return
    if any(r["conclusion"] not in ("success", "skipped", "neutral") for r in runs):
        well.mark(record, "yours", "a check on GitHub failed")
        return
    try:
        body = {"sha": pull["head"]["sha"], "merge_method": "squash"}
        github.put(f"/repos/{name}/pulls/{pull['number']}/merge", body)
    except httpx.HTTPStatusError:
        well.mark(record, "yours", "GitHub refused to merge it")
        return
    well.mark(record, "merged")


def queue(well: Well) -> dict[str, set[tuple]]:
    """Return what waits for her, for each project. Fixes come before projects to build."""
    items: dict[str, set[tuple]] = {}
    for r in well.fixes:
        if r["status"] in ("written", "proven") and r["project"] in well.projects:
            items.setdefault(r["project"], set()).add((r["id"], r["tries"]))
    for key, project in well.projects.items():
        if well.to_build(project):
            items.setdefault(key, set()).add(("build", project["checked"]))
    return items


def work(github: GitHub, well: Well) -> None:
    """Take one project after the other from the queue, also what comes in meanwhile, but nothing twice."""
    for record in [
        r for r in well.fixes if r["status"] in ("waiting", "yours") and r["project"] in well.projects
    ]:
        follow(github, well, record)
    start, seen, done, tested, built = datetime.now(UTC), set(), set(), 0, 0
    while datetime.now(UTC) - start < LONGEST:
        waiting = {key: items for key, items in queue(well).items() if items - seen}
        if not waiting:
            break
        key = next(iter(waiting))
        project = well.projects[key]
        well.now("skuld", len(done), len(done | waiting.keys()), project["name"])
        seen |= waiting[key]
        done.add(key)
        if key not in well.projects:
            continue
        checked = project["checked"] if well.to_build(project) else None
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary) / "project"
            try:
                clone(project["clone_url"], github.token, folder)
            except subprocess.SubprocessError:
                continue  # the next run tries again
            for record in [r for r in well.fixes if r["project"] == key]:
                if record["status"] in ("written", "proven"):
                    seen.add((record["id"], record["tries"]))
                    tested += record["status"] == "written"
                    judge(github, well, key, record, folder)
                    well.save()
                    well.pass_on("skuld")
            if checked:
                for name in well.settings["skip"].get(project["name"], ()):
                    shutil.rmtree(folder / name, ignore_errors=True)
                project["start"] = [f.as_dict() for f in starts.check(folder)]
                project["built_for"] = checked
                built += 1
                well.save()
        print(f"Worked on {report.count(len(done), 'project')}")
    did = [f"tested {report.count(tested, 'fix')}"] if tested else []
    did += [f"tried to build {report.count(built, 'project')}"] if built else []
    if did:
        well.did("skuld", " and ".join(did))
    well.finish("skuld")
    well.pass_on("skuld")
