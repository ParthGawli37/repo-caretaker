"""Turns the saved state into the status page."""

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

NAMES = {"library": "Library", "key": "Leaked key", "code": "Risky code"}
ORDER = {"high": 0, "medium": 1, "low": 2}


HEARTBEAT = timedelta(minutes=50)  # with a run every 10 minutes, the page is never older than about an hour


def needs_heartbeat(page: str | None, now: datetime) -> bool:
    seen = re.search(r"<!-- seen (\S+) -->", page or "")
    return not seen or now - datetime.fromisoformat(seen[1]) > HEARTBEAT


def status(project: dict) -> str:
    if project["tests"] == "failure":
        return "❌ Tests fail"
    if any(f["severity"] == "high" for f in project["findings"]):
        return "⚠️ Needs you"
    if project["unfinished"]:
        return "❔ Not fully checked"
    return "✅ OK"


def cell(text: str) -> str:
    return text.replace("|", "\\|").replace("<", "&lt;").replace("@", "@\u200b")


def details(project: dict) -> str:
    lines = [f"## {project['name']}", ""]
    if project["unfinished"]:
        lines += [
            f"Could not finish checking: {', '.join(project['unfinished'])}. It tries again by itself.",
            "",
        ]
    if project["findings"]:
        lines += ["| Level | Type | Where | Problem | What to do |", "| --- | --- | --- | --- | --- |"]
        for f in sorted(project["findings"], key=lambda f: (ORDER[f["severity"]], f["kind"], f["where"])):
            row = (f["severity"].capitalize(), NAMES[f["kind"]], f["where"], f["title"], f["advice"])
            lines.append(f"| {' | '.join(cell(part) for part in row)} |")
        lines.append("")
    return "\n".join(lines)


def page(
    state: dict,
    now: datetime,
    token_expires: datetime | None,
    zone: str = "UTC",
    runs: str = "",
    progress: tuple[int, int, str] | None = None,
) -> str:
    """`progress` is (projects done, projects to check, the one being checked) while a scan is running."""
    projects = sorted(state["projects"].values(), key=lambda p: p["name"].lower())
    time = f"{now.astimezone(ZoneInfo(zone)):%d %B, %H:%M}"
    lines = [f"<!-- seen {now.isoformat()} -->", "# Project status", ""]
    if progress:
        done, total, name = progress
        bar = "█" * (20 * done // total) + "░" * (20 - 20 * done // total)
        lines += [f"## 🔵 Scanning now: {done} of {total} done", "", f"`{bar}` Now checking **{name}**.", ""]
        lines += [f"Updated {time}. Writing and testing fixes for one project can take up to an hour."]
    else:
        lines += ["## 🟢 Online, no scan running", "", f"Last sign of life: {time}."]
        lines += ["It looks for changes about every 10 minutes and updates this time about once an hour."]
    lines += [
        f"If this time is more than 3 hours old, the agent has stopped: see [its runs]({runs}).",
        "",
    ]
    if token_expires and token_expires - now < timedelta(days=14):
        lines += [
            f"> ⚠️ The caretaker's GitHub token ends on {token_expires:%d %B %Y}. Make a new one before then.",
            "",
        ]
    lines += [
        f"{len(projects)} projects checked so far.",
        "",
        "| Project | Status | High | Medium | Low | Tests on GitHub |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    results = {"success": "Pass", "failure": "Fail", None: "None"}
    for p in projects:
        count = [sum(f["severity"] == s for f in p["findings"]) for s in ORDER]
        tests = results.get(p["tests"], "Did not finish")
        lines.append(f"| {p['name']} | {status(p)} | {count[0]} | {count[1]} | {count[2]} | {tests} |")
    lines.append("")
    lines += [details(p) for p in projects if p["findings"] or p["unfinished"]]
    return "\n".join(lines).rstrip() + "\n"
