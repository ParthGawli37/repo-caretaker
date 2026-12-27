"""Urd, "what was": finds the projects that changed and the problems in them. She never changes code."""

import os
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from caretaker import checks, report, scanners
from caretaker.github import GitHub, clone
from caretaker.well import Well

MAX_TRIES = 3
WEEK = timedelta(days=7)


def watched(repositories: list[dict], settings: dict) -> list[dict]:
    left_out = {name.lower() for name in [*settings["ignore"], settings["reports"]]}
    return [
        r for r in repositories if not r["fork"] and not r["archived"] and r["name"].lower() not in left_out
    ]


def needs_check(repository: dict, projects: dict, everything: bool) -> bool:
    if repository["size"] == 0:
        return False  # nothing was pushed yet
    known = projects.get(str(repository["id"]))
    if everything or not known or known["pushed_at"] != repository["pushed_at"]:
        return True
    return bool(known["unfinished"]) and known["tries"] < MAX_TRIES


def serious(project: dict | None) -> set[tuple[str, str, str]]:
    """Return the serious problems, without line numbers, which change with every edit."""
    found = project["findings"] if project else []
    return {(f["kind"], f["where"].split(":")[0], f["title"]) for f in found if f["severity"] == "high"}


def check(repository: dict, github: GitHub, known: dict | None, settings: dict) -> dict:
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary) / "project"
        try:
            clone(repository["clone_url"], github.token, folder)
            found, unfinished = scanners.scan(folder)
            more, also = checks.everything(folder)
            found, unfinished = found + more, unfinished + also
        except subprocess.SubprocessError:
            found, unfinished = [], ["download"]
    left_out = tuple(settings["skip"].get(repository["name"], ()))
    found = [f for f in found if not (left_out and f.where.startswith(left_out))]
    if repository["name"] in settings["leave"]:  # the owner knows, and wants it as it is
        found = [f for f in found if f.kind != "private"]
    same_push = known and known["pushed_at"] == repository["pushed_at"]
    new = {
        "name": repository["name"],
        "full_name": repository["full_name"],
        "clone_url": repository["clone_url"],
        "default_branch": repository["default_branch"],
        "private": repository["private"],
        "pushed_at": repository["pushed_at"],
        "findings": [f.as_dict() for f in found],
        "unfinished": unfinished,
        "tries": (known["tries"] if same_push else 0) + 1 if unfinished else 0,
        "tests": None,
    }
    if "download" not in unfinished:
        new["checked"] = datetime.now(UTC).isoformat()  # new work for Verdandi and Skuld
    return new


def work(github: GitHub, well: Well, everything: bool, only_look: bool) -> None:
    repositories = watched(github.my_repositories(), well.settings)
    # New flaws are found in old libraries. The date is kept here, because GitHub's timer can skip a run.
    last = well.state.get("all_checked", "")
    everything = everything or last < (datetime.now(UTC) - WEEK).isoformat()
    todo = [r for r in repositories if needs_check(r, well.projects, everything)]
    # Asked every time, because tests can fail long after a push.
    tests = {str(r["id"]): github.latest_run(r["full_name"], r["default_branch"]) for r in repositories}
    news = [k for k, project in well.projects.items() if k in tests and project["tests"] != tests[k]]
    gone = well.projects.keys() - {str(r["id"]) for r in repositories}
    print(f"{len(repositories)} projects, {len(todo)} to check")

    if only_look:
        work = len(todo) + len(gone) + len(news)
        quiet = report.needs_heartbeat(well.page(), datetime.now(UTC))
        if quiet and not work:
            well.finish("urd")
        # About once an hour, Skuld also looks whether the owner merged or closed a pull request.
        if quiet and any(r["status"] == "yours" for r in well.fixes):
            well.wake("skuld")
        well.pass_on("urd")
        if output := os.environ.get("GITHUB_OUTPUT"):  # the public log gets only this number
            with open(output, "a") as file:
                file.write(f"urd={work}\n")
        return

    for key in gone:
        del well.projects[key]
    well.fixes = [r for r in well.fixes if r["project"] not in gone]
    for key, project in well.projects.items():
        if key in tests:
            project["tests"] = tests[key]
    for number, repository in enumerate(todo, 1):
        well.now("urd", number - 1, len(todo), repository["name"])
        key = str(repository["id"])
        before = serious(well.projects.get(key))
        new = check(repository, github, well.projects.get(key), well.settings)
        well.projects.setdefault(key, {}).update(new)  # the other fields belong to the others
        now = serious(well.projects[key])
        if new := now - before:
            well.log(repository["name"], f"{report.count(len(new), 'new serious problem')} found")
        if not well.projects[key]["unfinished"] and (solved := before - now):
            well.log(repository["name"], f"{report.count(len(solved), 'serious problem')} solved")
        well.projects[key]["tests"] = tests[key]
        well.save()  # after each project, so the others can start with it
        well.pass_on("urd")
        print(f"Checked {number} of {len(todo)}")
    if everything:
        well.state["all_checked"] = datetime.now(UTC).isoformat()
    if todo:
        well.did("urd", f"checked {report.count(len(todo), 'project')}")
    well.finish("urd")
    well.pass_on("urd")
