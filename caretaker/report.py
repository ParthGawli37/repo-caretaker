"""Turns the saved state into the status page."""

import re
from datetime import datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

NORNS = {
    "urd": ("Urd", "Finds problems", "is scanning"),
    "verdandi": ("Verdandi", "Writes fixes", "is writing fixes"),
    "skuld": ("Skuld", "Tests, rejects and merges fixes", "is testing fixes"),
}
NAMES = {
    "library": "Library",
    "key": "Leaked key",
    "code": "Risky code",
    "start": "Does not start",
    "private": "Private data",
    "workflow": "Workflow",
    "old": "Out of date",
    "basics": "Missing basics",
    "readme": "README",
    "link": "Broken link",
    "messy": "Messy code",
}
ORDER = {"high": 0, "medium": 1, "low": 2}


HEARTBEAT = timedelta(minutes=50)  # with a run every 10 minutes, the page is never older than about an hour


def count(number: int, word: str) -> str:
    return f"{number} {word}" if number == 1 else f"{number} {word.replace('fix', 'fixe')}s"


def needs_heartbeat(page: str | None, now: datetime) -> bool:
    seen = re.search(r"<!-- seen (\S+) -->", page or "")
    return not seen or now - datetime.fromisoformat(seen[1]) > HEARTBEAT


def problems(project: dict) -> list[dict]:
    """Return what Urd found, and what Skuld found when she built the project."""
    return project["findings"] + project.get("start", [])


def status(project: dict) -> str:
    if project["tests"] == "failure":
        return "❌ Tests fail"
    if any(f["severity"] == "high" for f in problems(project)):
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
    lines = []
    if project["unfinished"]:
        lines += [
            f"Could not finish checking: {', '.join(project['unfinished'])}. It tries again by itself.",
            "",
        ]
    rows = grouped(problems(project))
    serious = [f for f in rows if f["severity"] != "low"]
    if serious:
        lines += ["## Problems", ""]
        lines += ["| Level | Type | Where | Problem | What to do |", "| --- | --- | --- | --- | --- |"]
        for f in serious:
            row = (f["severity"].capitalize(), NAMES[f["kind"]], f["where"], f["title"], f["advice"])
            lines.append(f"| {' | '.join(cell(part) for part in row)} |")
        lines.append("")
    if small := [f for f in rows if f["severity"] == "low"]:
        lines += [f"<details><summary>{count(len(small), 'small thing')}</summary>", ""]
        lines += [
            f"- **{NAMES[f['kind']]}**, {cell(f['where'])}: {cell(f['title'])}. {cell(f['advice'])}"
            for f in small
        ]
        lines += ["", "</details>", ""]
    return "\n".join(lines)


def open_fixes(fixes: list[dict], names: dict[str, str]) -> list[str]:
    """List the fixes that are not finished: first those that wait for the owner."""
    groups = (
        ("yours", "Waiting for you"),
        ("waiting", "Skuld merges these when the checks on GitHub pass"),
    )
    lines = []
    for status, heading in groups:
        chosen = [r for r in fixes if r["status"] == status and r["project"] in names]
        if chosen:
            lines += [f"## {heading}", ""]
        for r in reversed(chosen):
            title = f"[{cell(r['fix']['title'])}]({r['url']})"
            reason = f": {cell(r['reason'])}" if r["reason"] else ""
            lines.append(f"- **{names[r['project']]}**, {title}{reason}")
        if chosen:
            lines.append("")
    return lines


def address(name: str) -> str:
    return f"projects/{quote(name)}.md"


def project_page(project: dict, fixes: list[dict], key: str) -> str:
    """Everything about one project. It has no time in it, so it only changes when the project does."""
    lines = [f"# {project['name']}", "", f"{status(project)}. [All projects](../README.md)", ""]
    lines += open_fixes(fixes, {key: project["name"]})
    lines.append(details(project) or "No problems found.")
    return "\n".join(lines).rstrip() + "\n"


def entry(item: dict, zone: str) -> str:
    moment = datetime.fromisoformat(item["when"]).astimezone(ZoneInfo(zone))
    return f"- {moment:%d %B, %H:%M}: **{cell(item['project'])}**, {item['text']}"


def month(item: dict, zone: str) -> str:
    return f"{datetime.fromisoformat(item['when']).astimezone(ZoneInfo(zone)):%Y-%m}"


def month_name(key: str) -> str:
    return f"{datetime.strptime(key, '%Y-%m'):%B %Y}"  # noqa: DTZ007 - a month has no time zone


def page(
    state: dict,
    fixes: list[dict],
    now: datetime,
    token_expires: datetime | None,
    zone: str = "UTC",
    runs: str = "",
    progress: tuple[str, int, int, str] | None = None,
) -> str:
    """`progress` is (Norn, projects done, projects to do, the project now) while one of them works."""

    def local(moment: datetime) -> str:
        return f"{moment.astimezone(ZoneInfo(zone)):%d %B, %H:%M}"

    projects = sorted(state["projects"].values(), key=lambda p: p["name"].lower())
    lines = [f"<!-- seen {now.isoformat()} -->", "# Project status", ""]
    if progress:
        norn, done, total, name = progress
        bar = "█" * (20 * done // total) + "░" * (20 - 20 * done // total)
        lines += [f"## 🔵 {NORNS[norn][0]} {NORNS[norn][2]}: {done} of {total} projects done", ""]
        lines += [f"`{bar}` Now working on **{name}**.", ""]
        lines += [f"Updated {local(now)}. Testing the fixes for one project can take up to an hour."]
    else:
        lines += ["## 🟢 Online, nothing running", "", f"Last sign of life: {local(now)}."]
        lines += ["Urd looks for changes about every 10 minutes and updates this time about once an hour."]
    lines += [
        f"If this time is more than 3 hours old, the agent has stopped: see [its runs]({runs}).",
        "",
        "| Norn | Job | Last work |",
        "| --- | --- | --- |",
    ]
    unread = sum(len(p.get("unread", [])) for p in projects)
    for key, (name, job, _) in NORNS.items():
        last = state.get("norns", {}).get(key)
        did = f"{local(datetime.fromisoformat(last['when']))}: {last['did']}" if last else "Nothing yet"
        if key == "verdandi" and unread:
            did += f". {count(unread, 'file')} still to read"
        lines.append(f"| {'🔵 ' if progress and progress[0] == key else ''}{name} | {job} | {did} |")
    lines.append("")
    if token_expires and token_expires - now < timedelta(days=14):
        lines += [
            f"> ⚠️ The caretaker's GitHub token ends on {token_expires:%d %B %Y}. Make a new one before then.",
            "",
        ]
    lines += open_fixes(fixes, {key: p["name"] for key, p in state["projects"].items()})
    recent, months = state.get("log", []), state.get("months", [])
    if recent or months:
        lines += ["## Last 7 days", ""]
        lines += [entry(item, zone) for item in reversed(recent)] or ["Nothing happened."]
        lines.append("")
        if any(item.get("merged") for item in recent):
            lines += ["To undo a merge, open it and press **Revert**.", ""]
        if months:
            links = [f"[{month_name(m)}](history/{m}.md)" for m in sorted(months, reverse=True)]
            lines += [f"Older: {', '.join(links)}.", ""]
    lines += [
        "## Projects",
        "",
        f"{len(projects)} projects checked so far. Press a name to see its problems.",
        "",
        "| Project | Status | High | Medium | Low | Tests on GitHub |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    results = {"success": "Pass", "failure": "Fail", None: "None"}
    for p in projects:
        rows = grouped(problems(p))
        levels = [sum(f["severity"] == s for f in rows) for s in ORDER]
        tests = results.get(p["tests"], "Did not finish")
        name = f"[{p['name']}]({address(p['name'])})"
        lines.append(f"| {name} | {status(p)} | {' | '.join(map(str, levels))} | {tests} |")
    return "\n".join(lines).rstrip() + "\n"
