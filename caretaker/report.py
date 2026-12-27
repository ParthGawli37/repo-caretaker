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


def grouped(findings: list[dict]) -> list[dict]:
    """Make one row for each library, and one for the same problem in one file."""
    groups: dict[tuple, list[dict]] = {}
    for f in findings:
        place, what = f["where"], f["title"]
        if f["kind"] == "library":
            what = what.split(" has a known flaw")[0]
        elif f["kind"] == "code":
            place = place.rsplit(":", 1)[0]
        groups.setdefault((f["kind"], place, what), []).append(f)
    rows = []
    for (kind, place, what), same in groups.items():
        row = min(same, key=lambda f: ORDER[f["severity"]]).copy()
        if kind == "library" and len(same) > 1:
            row["title"] = f"{what} has {len(same)} known flaws"
            unfixed = sum(not f["advice"].startswith("Fixed in ") for f in same)
            row["advice"] = "Update to the newest version" + (
                f" ({unfixed} not fixed yet)" if unfixed else ""
            )
        elif kind == "code" and len(same) > 1:
            lines = sorted({int(f["where"].rsplit(":", 1)[1]) for f in same})
            row["where"] = f"{place}, lines {', '.join(map(str, lines))}"
        rows.append(row)
    return sorted(rows, key=lambda f: (ORDER[f["severity"]], f["kind"], f["where"]))


def details(project: dict) -> str:
    lines = [f"## {project['name']}", ""]
    if project["unfinished"]:
        lines += [
            f"Could not finish checking: {', '.join(project['unfinished'])}. It tries again by itself.",
            "",
        ]
    if project["findings"]:
        lines += ["| Level | Type | Where | Problem | What to do |", "| --- | --- | --- | --- | --- |"]
        for f in grouped(project["findings"]):
            row = (f["severity"].capitalize(), NAMES[f["kind"]], f["where"], f["title"], f["advice"])
            lines.append(f"| {' | '.join(cell(part) for part in row)} |")
        lines.append("")
    if project.get("dropped"):
        lines += ["Fixes I tried and threw away:", ""]
        lines += [f"- **{cell(d['title'])}:** {cell(d['reason'])}" for d in project["dropped"]]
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
        rows = grouped(p["findings"])
        count = [sum(f["severity"] == s for f in rows) for s in ORDER]
        tests = results.get(p["tests"], "Did not finish")
        lines.append(f"| {p['name']} | {status(p)} | {count[0]} | {count[1]} | {count[2]} | {tests} |")
    lines.append("")
    lines += [details(p) for p in projects if p["findings"] or p["unfinished"] or p.get("dropped")]
    return "\n".join(lines).rstrip() + "\n"
