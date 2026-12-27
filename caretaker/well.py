"""The Well: what the three Norns share. It lives in the private reports repository.

README.md is the short front page. projects/ has a page for each project, and history/ a file for each month.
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

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote

from caretaker import report
from caretaker.fixes import Fix
from caretaker.github import GitHub

DONE = {"merged", "accepted", "closed", "thrown"}
FOR_SKULD = {"written", "proven", "waiting"}
KEPT = 200  # finished fixes to remember
RECENT = timedelta(days=7)  # what the front page shows. Older entries move to the file of their month
MOST_RECENT = 20
NEWS = {
    "yours": "waits for you",
    "merged": "Skuld merged it",
    "accepted": "you merged it",
    "closed": "you closed it",
    "thrown": "tried and thrown away",
}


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

    def log(self, project: str, text: str, **more) -> None:
        item = {"when": datetime.now(UTC).isoformat(), "project": project, "text": text}
        self.state.setdefault("log", []).append(item | more)

    def mark(self, record: dict, status: str, reason: str = "") -> None:
        if status in NEWS and status != record["status"]:
            title = report.cell(record["fix"]["title"])
            title = f"[{title}]({record['url']})" if record["url"] else title
            because = f", because {report.cell(reason)}" if reason and status in ("yours", "thrown") else ""
            name = self.projects[record["project"]]["name"]
            self.log(name, f"{title}: {NEWS[status]}{because}", merged=status == "merged")
        record.update(status=status, reason=reason, when=datetime.now(UTC).isoformat())
        if status in DONE or status == "yours":  # the content is in the pull request, or no longer needed
            record["fix"].update(files={}, test=None, other=None, question="")

    def for_verdandi(self) -> int:
        waiting = sum(ready(p) for p in self.projects.values())
        return waiting + sum(r["status"] == "back" for r in self.fixes)

    def for_skuld(self) -> int:
        to_build = sum(bool(p.get("try_start")) for p in self.projects.values())
        return to_build + sum(r["status"] in FOR_SKULD for r in self.fixes)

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

    def move_old_entries(self) -> None:
        log, zone = self.state.get("log", []), self.settings["time_zone"]
        start = (datetime.now(UTC) - RECENT).isoformat()
        recent = [item for item in log if item["when"] > start][-MOST_RECENT:]
        old = log[: len(log) - len(recent)]
        for key in sorted({report.month(item, zone) for item in old}):
            path = f"history/{key}.md"
            text, _ = self.github.read_file(self.place, path)
            text = text or f"# {report.month_name(key)}\n\n[Back to the front page](../README.md)\n\n"
            for item in old:
                line = report.entry(item, zone) + "\n"
                if report.month(item, zone) == key and line not in text:  # a run that was cut off comes twice
                    text += line
            self.github.write_file(self.place, path, text, f"Add to {path}")
            self.state["months"] = sorted({*self.state.get("months", []), key})
        self.state["log"] = recent

    def write_pages(self) -> None:
        """Write the page of each project that changed, and take away the pages of projects that are gone."""
        known = self.state.setdefault("pages", {})
        for key, project in self.projects.items():
            text = report.project_page(project, self.fixes, key)
            page = [report.address(project["name"]), hashlib.sha256(text.encode()).hexdigest()]
            if known.get(key) != page:
                self.github.write_file(self.place, f"projects/{project['name']}.md", text, "Update a project")
                if key in known and known[key][0] != page[0]:
                    self.github.delete_file(self.place, unquote(known[key][0]), "Remove an old page")
                known[key] = page
        for key in known.keys() - self.projects.keys():
            self.github.delete_file(self.place, unquote(known.pop(key)[0]), "Remove an old page")

    def finish(self) -> None:
        """Bring all pages up to date at the end of a Norn's work."""
        self.move_old_entries()
        self.write_pages()
        self.show()
        self.save()

    def save(self) -> None:
        done = [r for r in self.fixes if r["status"] in DONE]
        forgotten = {id(r) for r in done[:-KEPT]}
        self.fixes = [r for r in self.fixes if id(r) not in forgotten]
        for name, data in (("fixes.json", self.fixes), ("state.json", self.state)):
            text = json.dumps(data, indent=1, sort_keys=True) + "\n"
            self.github.write_file(self.place, name, text, f"Save {name}")
