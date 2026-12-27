"""The Well: what the three Norns share. It lives in the private reports repository.

README.md is the short front page. private.toml holds the choices about private data. projects/ has a
page for each project, and history/ a file for each month.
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

The Norns work at the same time. Each save first takes in what the others saved, field by field, so every
field of a project has one Norn who writes it. A fix belongs to the Norn that its status names. "checked" is
the time of Urd's last scan. Verdandi and Skuld note in "written_for" and "built_for" which scan they
have worked on.
"""

import copy
import hashlib
import json
import os
import tomllib
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote

import httpx

from caretaker import report
from caretaker.fixes import Fix
from caretaker.github import GitHub

DONE = {"merged", "accepted", "closed", "thrown"}
FOR_SKULD = {"written", "proven", "waiting"}
KEPT = 200  # finished fixes to remember
RECENT = timedelta(days=7)  # what the front page shows. Older entries move to the file of their month
MOST_RECENT = 20
STARTING = timedelta(minutes=2)  # GitHub needs a moment to start a Norn
NEWS = {
    "yours": "waits for you",
    "merged": "Skuld merged it",
    "accepted": "you merged it",
    "closed": "you closed it",
    "thrown": "tried and thrown away",
}


def same_place(mine: dict, other: dict) -> None:
    """Change a dictionary without making a new one, because a Norn may be working with it."""
    new = copy.deepcopy(other)  # first, because it can be the same dictionary
    mine.clear()
    mine.update(new)


def merge(base: dict, mine: dict, theirs: dict, depth: int) -> dict:
    """Return their version with my changes since `base`. Below `depth`, a value is taken as a whole."""
    new = {}
    for key in [*theirs, *(k for k in mine if k not in theirs)]:
        old, my, their = base.get(key), mine.get(key), theirs.get(key)
        if key not in theirs and key in base:
            continue  # they took it away
        if key in theirs and key in base and key not in mine:
            continue  # I took it away
        if depth > 1 and isinstance(my, dict) and isinstance(their, dict):
            new[key] = merge(old if isinstance(old, dict) else {}, my, their, depth - 1)
        else:
            new[key] = their if key in theirs and (key not in mine or my == old) else my
    return new


def take(mine: dict, new: dict, depth: int) -> None:
    """Put the merged version into the dictionaries that the Norn holds."""
    for key in mine.keys() - new.keys():
        del mine[key]
    for key, value in new.items():
        if isinstance(mine.get(key), dict) and isinstance(value, dict):
            if depth > 1:
                take(mine[key], value, depth - 1)
            else:
                same_place(mine[key], value)
        else:
            mine[key] = copy.deepcopy(value)


def by_id(fixes: list[dict]) -> dict[str, dict]:
    return {r["id"]: r for r in fixes}


def read_fixes(text: str | None) -> list[dict]:
    fixes = json.loads(text) if text else []
    for number, record in enumerate(fixes):  # from before each fix had its own id
        record.setdefault("id", hashlib.sha256(f"{number}{record['fix']['title']}".encode()).hexdigest()[:12])
    return fixes


def read_state(text: str | None) -> dict:
    return {"projects": {}, "norns": {}, "log": [], "pages": {}} | (json.loads(text) if text else {})


def dump(data: object) -> str:
    return json.dumps(data, indent=1, sort_keys=True) + "\n"


class Well:
    def __init__(self, github: GitHub, settings: dict):
        self.github = github
        self.place = f"{os.environ['GITHUB_REPOSITORY_OWNER']}/{settings['reports']}"
        if not github.get(f"/repos/{self.place}")["private"]:
            raise PermissionError("The reports repository is public. Make it private first.")
        # Which projects hold private data is not for this public repository, so that choice is kept there.
        text, _ = github.read_file(self.place, "private.toml")
        self.settings = {"clean": [], "leave": []} | settings | (tomllib.loads(text) if text else {})
        text, _ = github.read_file(self.place, "state.json")
        self.state = read_state(text)
        text, _ = github.read_file(self.place, "fixes.json")
        self.fixes = read_fixes(text)
        self.base = copy.deepcopy((self.state, self.fixes))  # as they were when I last read or saved them
        self.woken: dict[str, datetime] = {}
        # GitHub's own short-lived key for this repository, which can only start the other Norns.
        self.wake_token = os.environ.pop("WAKE_TOKEN", "")

    @property
    def projects(self) -> dict[str, dict]:
        return self.state["projects"]

    def add(self, project: str, fix: Fix, commit: str | None) -> None:
        self.fixes.append(
            {
                "id": uuid.uuid4().hex[:12],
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
            name = self.projects.get(record["project"], {}).get("name", "A deleted project")
            self.log(name, f"{title}: {NEWS[status]}{because}", merged=status == "merged")
        record.update(status=status, reason=reason, when=datetime.now(UTC).isoformat())
        if status in DONE or status == "yours":  # the content is in the pull request, or no longer needed
            record["fix"].update(files={}, test=None, other=None, question="")

    def ready(self, project: dict) -> bool:
        """Say whether Verdandi can work on a project now. When every AI service is full, she waits."""
        if (
            project["name"] not in [*self.settings["fix"], *self.settings["clean"]]
            or "checked" not in project
        ):
            return False
        work = project.get("written_for") != project["checked"] or project.get("unread")
        return bool(work) and project.get("ai_after", "") < datetime.now(UTC).isoformat()

    def to_build(self, project: dict) -> bool:
        return "checked" in project and project.get("built_for") != project["checked"]

    def for_verdandi(self) -> int:
        waiting = sum(self.ready(p) for p in self.projects.values())
        return waiting + sum(r["status"] == "back" for r in self.fixes)

    def for_skuld(self) -> int:
        to_build = sum(self.to_build(p) for p in self.projects.values())
        return to_build + sum(r["status"] in FOR_SKULD for r in self.fixes)

    def wake(self, *norns: str) -> None:
        """Start other Norns. If one is already at work, GitHub starts her again when she is done."""
        place = os.environ.get("GITHUB_REPOSITORY", "")
        for norn in norns:
            self.woken[norn] = datetime.now(UTC)
            if not self.wake_token:
                continue
            answer = httpx.post(
                f"https://api.github.com/repos/{place}/actions/workflows/{norn}.yml/dispatches",
                headers={
                    "Authorization": f"Bearer {self.wake_token}",
                    "Accept": "application/vnd.github+json",
                },
                json={"ref": "main"},
                timeout=30,
            )
            print(f"Woke {norn}" if answer.is_success else f"Could not wake {norn}: {answer.status_code}")

    def pass_on(self, me: str) -> None:
        """Wake the others when there is work for them and they don't work already."""
        work = {"verdandi": self.for_verdandi(), "skuld": self.for_skuld()}
        for norn in work.keys() - {me}:
            lately = self.woken.get(norn, datetime.min.replace(tzinfo=UTC)) > datetime.now(UTC) - STARTING
            if work[norn] and not lately and not report.working(self.state, norn, datetime.now(UTC)):
                self.wake(norn)

    def did(self, norn: str, what: str) -> None:
        self.state["norns"].setdefault(norn, {}).update(when=datetime.now(UTC).isoformat(), did=what)

    def page(self) -> str | None:
        return self.github.read_file(self.place, "README.md")[0]

    def now(self, norn: str, done: int, total: int, name: str) -> None:
        """Show what a Norn is doing. This also saves, so she sees the newest work."""
        now = {"done": done, "total": total, "name": name, "since": datetime.now(UTC).isoformat()}
        self.state["norns"].setdefault(norn, {})["now"] = now
        self.save()
        self.show()

    def show(self) -> None:
        runs = f"https://github.com/{os.environ.get('GITHUB_REPOSITORY', '')}/actions"
        queue = {"verdandi": self.for_verdandi(), "skuld": self.for_skuld()}
        zone, expires = self.settings["time_zone"], self.github.token_expires
        text = report.page(self.state, self.fixes, datetime.now(UTC), expires, zone, runs, queue)
        self.github.write_file(self.place, "README.md", text, "Update the project status")

    def move_old_entries(self) -> None:
        log, zone = self.state.get("log", []), self.settings["time_zone"]
        start = (datetime.now(UTC) - RECENT).isoformat()
        recent = [item for item in log if item["when"] > start][-MOST_RECENT:]
        old = log[: len(log) - len(recent)]
        for key in sorted({report.month(item, zone) for item in old}):
            lines = [report.entry(item, zone) + "\n" for item in old if report.month(item, zone) == key]
            title = f"# {report.month_name(key)}\n\n[Back to the front page](../README.md)\n\n"

            def add(text: str | None, lines=lines, title=title) -> str:
                text = text or title
                return text + "".join(line for line in lines if line not in text)  # never twice

            self.github.write_file(self.place, f"history/{key}.md", add, "Add to the history")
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

    def finish(self, norn: str) -> None:
        """Bring all pages up to date at the end of a Norn's work."""
        self.state["norns"].setdefault(norn, {})["now"] = None
        self.save()
        self.move_old_entries()
        self.write_pages()
        self.save()
        self.show()

    def save(self) -> None:
        """Save my changes and take in those of the others."""
        done = [r for r in self.fixes if r["status"] in DONE]
        forgotten = {id(r) for r in done[:-KEPT]}
        self.fixes = [r for r in self.fixes if id(r) not in forgotten]
        merged = {}

        def with_fixes(text: str | None) -> str:
            merged["fixes"] = merge(by_id(self.base[1]), by_id(self.fixes), by_id(read_fixes(text)), 1)
            return dump(list(merged["fixes"].values()))

        def with_state(text: str | None) -> str:
            theirs = read_state(text)
            new = merge(self.base[0], self.state, theirs, 3)
            mine = [item for item in self.state["log"] if item not in self.base[0]["log"]]
            gone = [item for item in self.base[0]["log"] if item not in self.state["log"]]
            log = [item for item in theirs["log"] if item not in gone and item not in mine] + mine
            new["log"] = sorted(log, key=lambda item: item["when"])
            new["months"] = sorted({*self.state.get("months", []), *theirs.get("months", [])})
            merged["state"] = new
            return dump(new)

        # The fixes go first: a project is only marked as done when its fixes are safe.
        self.github.write_file(self.place, "fixes.json", with_fixes, "Save fixes.json")
        self.github.write_file(self.place, "state.json", with_state, "Save state.json")
        mine = by_id(self.fixes)
        take(mine, merged["fixes"], 1)
        self.fixes = [mine[key] for key in merged["fixes"]]
        take(self.state, merged["state"], 3)
        self.base = copy.deepcopy((self.state, self.fixes))
