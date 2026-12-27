"""Finds the projects that changed, scans them and updates the private status page.

The run log is public, so it shows only counts: no project names and no findings.
"""

import json
import os
import subprocess
import sys
import tempfile
import tomllib
from datetime import UTC, datetime
from pathlib import Path

from caretaker import report, scanners, work
from caretaker.ai import AI
from caretaker.github import GitHub

MAX_TRIES = 3


def load_state(github: GitHub, reports: str) -> dict:
    text, _ = github.read_file(reports, "state.json")
    return json.loads(text) if text else {"projects": {}}


def watched(repositories: list[dict], settings: dict) -> list[dict]:
    left_out = {name.lower() for name in [*settings["ignore"], settings["reports"]]}
    return [
        r for r in repositories if not r["fork"] and not r["archived"] and r["name"].lower() not in left_out
    ]


def needs_check(repository: dict, state: dict, everything: bool) -> bool:
    if repository["size"] == 0:
        return False  # nothing was pushed yet
    known = state["projects"].get(str(repository["id"]))
    if everything or not known or known["pushed_at"] != repository["pushed_at"]:
        return True
    return bool(known["unfinished"]) and known["tries"] < MAX_TRIES


def clone(repository: dict, token: str, folder: Path) -> None:
    # The token goes in through the environment, so it is not saved in the copy or shown in a process list.
    environment = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "url.https://x-access-token:" + token + "@github.com/.insteadOf",
        "GIT_CONFIG_VALUE_0": "https://github.com/",
    }
    command = [
        "git",
        "clone",
        "--quiet",
        "--single-branch",
        "--no-tags",
        repository["clone_url"],
        str(folder),
    ]
    subprocess.run(command, env=environment, capture_output=True, check=True, timeout=600)  # noqa: S603


def head(folder: Path) -> str | None:
    command = ["git", "-C", str(folder), "rev-parse", "HEAD"]
    done = subprocess.run(command, capture_output=True, text=True)  # noqa: S603
    return done.stdout.strip() if done.returncode == 0 else None


def check(repository: dict, github: GitHub, known: dict | None, ai: AI, settings: dict) -> dict:
    commit, sent = (known or {}).get("commit"), 0
    dropped = (known or {}).get("dropped", [])
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary) / "project"
        try:
            clone(repository, github.token, folder)
            found, unfinished = scanners.scan(folder)
            left_out = tuple(settings["skip"].get(repository["name"], ()))
            found = [f for f in found if not (left_out and f.where.startswith(left_out))]
            if repository["name"] in settings["fix"]:
                names = [
                    n for n in work.changed_files(folder, commit) if not (left_out and n.startswith(left_out))
                ]
                # Code of a private project is never shown to an AI service.
                helper = ai if ai.services and not repository["private"] else None
                outcome = work.improve(folder, found, names, helper)
                sent = work.send(github, repository, outcome)
                dropped = [
                    {"title": f.title, "why": f.why, "reason": reason, "output": f.failure[-1500:]}
                    for f, reason in outcome.dropped
                ]
                if outcome.ai_unavailable:
                    unfinished.append("AI review")
            if "AI review" not in unfinished:
                commit = head(folder)
        except subprocess.SubprocessError:
            found, unfinished = [], ["download"]
    same_push = known and known["pushed_at"] == repository["pushed_at"]
    return {
        "name": repository["name"],
        "pushed_at": repository["pushed_at"],
        "commit": commit,
        "sent": sent,
        "dropped": dropped,
        "findings": [f.as_dict() for f in found],
        "unfinished": unfinished,
        "tries": (known["tries"] if same_push else 0) + 1 if unfinished else 0,
        "tests": None,
    }


def main(arguments: list[str]) -> int:
    command = arguments[0] if arguments else ""
    if command not in ("changed", "scan"):
        print("Use: python -m caretaker changed|scan [--all]")
        return 2
    everything = "--all" in arguments
    settings = tomllib.loads(Path("settings.toml").read_text())
    # Taken out of the environment, so the scanners never see it.
    ai = AI()
    github = GitHub(os.environ.pop("CARETAKER_TOKEN"))
    reports = f"{os.environ['GITHUB_REPOSITORY_OWNER']}/{settings['reports']}"

    if not github.get(f"/repos/{reports}")["private"]:
        print("The reports repository is public. Make it private first, because findings are written there.")
        return 1

    state = load_state(github, reports)
    projects = watched(github.my_repositories(), settings)
    todo = [p for p in projects if needs_check(p, state, everything)]
    # Asked every time, because tests can fail long after a push.
    tests = {str(p["id"]): github.latest_run(p["full_name"], p["default_branch"]) for p in projects}
    news = [k for k, project in state["projects"].items() if k in tests and project["tests"] != tests[k]]
    gone = state["projects"].keys() - {str(p["id"]) for p in projects}
    print(f"{len(projects)} projects, {len(todo)} to check")

    def show(progress: tuple[int, int, str] | None = None) -> None:
        runs = f"https://github.com/{os.environ.get('GITHUB_REPOSITORY', '')}/actions/workflows/watch.yml"
        now = datetime.now(UTC)
        text = report.page(state, now, github.token_expires, settings["time_zone"], runs, progress)
        github.write_file(reports, "README.md", text, "Update the project status")

    def save() -> None:
        text = json.dumps(state, indent=1, sort_keys=True) + "\n"
        github.write_file(reports, "state.json", text, "Save the state")

    if command == "changed":
        if not (todo or gone or news) and report.needs_heartbeat(
            github.read_file(reports, "README.md")[0], datetime.now(UTC)
        ):
            show()
        if output := os.environ.get("GITHUB_OUTPUT"):
            with open(output, "a") as file:
                file.write(f"count={len(todo) + len(gone) + len(news)}\n")
        return 0

    for key in gone:
        del state["projects"][key]
    for key, project in state["projects"].items():
        project["tests"] = tests[key]
    todo.sort(key=lambda p: p["name"] in settings["fix"])  # fixing takes long, so the quick scans come first
    for number, project in enumerate(todo, 1):
        show((number - 1, len(todo), project["name"]))
        key = str(project["id"])
        state["projects"][key] = check(project, github, state["projects"].get(key), ai, settings)
        state["projects"][key]["tests"] = tests[key]
        save()  # after each project, so a run that is cut off loses little
        print(f"Checked {number} of {len(todo)}")

    show()
    save()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as error:  # noqa: BLE001 - the message could name a private project
        print(f"Stopped by {type(error).__name__}")
        if status := getattr(getattr(error, "response", None), "status_code", None):
            print(f"GitHub answered {status}")
        sys.exit(1)
