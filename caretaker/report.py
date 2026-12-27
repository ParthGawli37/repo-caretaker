"""Turns the saved state into the status page."""

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

NORNS = {
    "urd": ("Urd", "Finds problems", "is scanning"),
    "verdandi": ("Verdandi", "Writes fixes", "is writing fixes"),
    "skuld": ("Skuld", "Tests, rejects and merges fixes", "is testing fixes"),
}
NAMES = {"library": "Library", "key": "Leaked key", "code": "Risky code"}
ORDER = {"high": 0, "medium": 1, "low": 2}


HEARTBEAT = timedelta(minutes=50)  # with a run every 10 minutes, the page is never older than about an hour


def count(number: int, word: str) -> str:
    return f"{number} {word}" if number == 1 else f"{number} {word.replace('fix', 'fixe')}s"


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
    return "\n".join(lines)


def fix_lists(fixes: list[dict], names: dict[str, str]) -> list[str]:
    """List what waits for the owner first, then what happened without them."""
    groups = (
        ("yours", "Waiting for you", 50),
        ("waiting", "Skuld merges these when the checks on GitHub pass", 50),
        ("merged", "Merged without you", 20),
        ("thrown", "Tried and thrown away", 10),
    )
    lines = []
    for status, heading, most in groups:
        chosen = [r for r in fixes if r["status"] == status and r["project"] in names][-most:]
        if chosen:
            lines += [f"### {heading}", ""]
        for r in reversed(chosen):
            title = cell(r["fix"]["title"])
            title = f"[{title}]({r['url']})" if r["url"] else title
            reason = f": {cell(r['reason'])}" if r["reason"] else ""
            lines.append(f"- **{names[r['project']]}**, {title}{reason}")
        if chosen:
            lines.append("")
    if any(r["status"] == "merged" for r in fixes):
        lines += ["To undo a merge, open it and press **Revert**.", ""]
    return ["## Fixes", "", *lines] if lines else []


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
    lines += fix_lists(fixes, {key: p["name"] for key, p in state["projects"].items()})
    lines += [
        "## Projects",
        "",
        f"{len(projects)} projects checked so far.",
        "",
        "| Project | Status | High | Medium | Low | Tests on GitHub |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    results = {"success": "Pass", "failure": "Fail", None: "None"}
    for p in projects:
        rows = grouped(p["findings"])
        levels = [sum(f["severity"] == s for f in rows) for s in ORDER]
        tests = results.get(p["tests"], "Did not finish")
        lines.append(f"| {p['name']} | {status(p)} | {levels[0]} | {levels[1]} | {levels[2]} | {tests} |")
    lines.append("")
    lines += [details(p) for p in projects if p["findings"] or p["unfinished"]]
    return "\n".join(lines).rstrip() + "\n"
