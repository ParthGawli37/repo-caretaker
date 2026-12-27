"""The Well: what the three Norns share. It lives in the private reports repository.

`state.json` holds the projects and what each Norn did last. `fixes.json` holds every fix and how far it is:

written     Verdandi wrote it, Skuld must test it
back        Skuld rejected it, Verdandi may try once more
proven      it passed, but too many pull requests are open
waiting     a pull request that Skuld merges when the checks on GitHub pass
yours       a pull request that waits for the owner
merged      Skuld merged it
accepted    the owner merged it
closed      the owner closed it
thrown      it failed for good
"""

import json
import os
from datetime import UTC, datetime

from caretaker import report
from caretaker.fixes import Fix
from caretaker.github import GitHub

DONE = {"merged", "accepted", "closed", "thrown"}
FOR_SKULD = {"written", "proven", "waiting"}
KEPT = 200  # finished fixes to remember


def ready(project: dict) -> bool:
    """Say whether Verdandi can work on a project now. When every AI service was full, she waits a while."""
    return bool(project.get("for_verdandi")) and project.get("ai_after", "") < datetime.now(UTC).isoformat()


class Well:
    def __init__(self, github: GitHub, settings: dict):
        self.github, self.settings = github, settings
        self.place = f"{os.environ['GITHUB_REPOSITORY_OWNER']}/{settings['reports']}"
        if not github.get(f"/repos/{self.place}")["private"]:
            raise PermissionError("The reports repository is public. Make it private first.")
        text, _ = github.read_file(self.place, "state.json")
        self.state = json.loads(text) if text else {"projects": {}}
        self.state.setdefault("norns", {})
        text, _ = github.read_file(self.place, "fixes.json")
        self.fixes: list[dict] = json.loads(text) if text else []

    @property
    def projects(self) -> dict[str, dict]:
        return self.state["projects"]

    def add(self, project: str, fix: Fix, commit: str | None) -> None:
        self.fixes.append(
            {
                "project": project,
                "status": "written",
                "reason": "",
                "tries": 0,
                "commit": commit,
                "url": None,
                "fix": fix.as_dict(),
            }
        )

    def mark(self, record: dict, status: str, reason: str = "") -> None:
        record.update(status=status, reason=reason, when=datetime.now(UTC).isoformat())
        if status in DONE or status == "yours":  # the content is in the pull request, or no longer needed
            record["fix"].update(files={}, test=None, other=None, question="")

    def for_verdandi(self) -> int:
        waiting = sum(ready(p) for p in self.projects.values())
        return waiting + sum(r["status"] == "back" for r in self.fixes)

    def for_skuld(self) -> int:
        return sum(r["status"] in FOR_SKULD for r in self.fixes)

    def tell_workflow(self, **more: int) -> None:
        """Say which Norns have work. The public log gets only these numbers."""
        values = {"verdandi": self.for_verdandi(), "skuld": self.for_skuld(), **more}
        if output := os.environ.get("GITHUB_OUTPUT"):
            with open(output, "a") as file:
                file.writelines(f"{name}={value}\n" for name, value in values.items())

    def did(self, norn: str, what: str) -> None:
        self.state["norns"][norn] = {"when": datetime.now(UTC).isoformat(), "did": what}

    def page(self) -> str | None:
        return self.github.read_file(self.place, "README.md")[0]

    def show(self, progress: tuple[str, int, int, str] | None = None) -> None:
        runs = f"https://github.com/{os.environ.get('GITHUB_REPOSITORY', '')}/actions/workflows/watch.yml"
        text = report.page(
            self.state,
            self.fixes,
            datetime.now(UTC),
            self.github.token_expires,
            self.settings["time_zone"],
            runs,
            progress,
        )
        self.github.write_file(self.place, "README.md", text, "Update the project status")

    def save(self) -> None:
        done = [r for r in self.fixes if r["status"] in DONE]
        forgotten = {id(r) for r in done[:-KEPT]}
        self.fixes = [r for r in self.fixes if id(r) not in forgotten]
        for name, data in (("fixes.json", self.fixes), ("state.json", self.state)):
            text = json.dumps(data, indent=1, sort_keys=True) + "\n"
            self.github.write_file(self.place, name, text, f"Save {name}")
