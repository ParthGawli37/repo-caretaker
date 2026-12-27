"""Urd's own checks. They are plain code: they read files and look up versions and links, and need no AI.

None of them runs the project. A lookup that fails says nothing about the project, so it is never a finding.
"""

import json
import re
import subprocess
import tomllib
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

import httpx

from caretaker.github import git
from caretaker.scanners import BUILT, Finding, ScanFailed, is_test, run

LONGEST_TEXT = 1_000_000
LONG_FUNCTION = 100  # lines
MOST_LINKS = 40
CODE = {".py", ".java", ".js", ".jsx", ".ts", ".tsx", ".kt", ".cs", ".go", ".rb", ".php", ".c", ".cpp"}


def files(folder: Path) -> list[str]:
    """Return the files that are in the project, without what a build made."""
    names = git(folder, "ls-files", "-z")
    if names is None:
        names = "\0".join(str(p.relative_to(folder)) for p in sorted(folder.rglob("*")) if p.is_file())
    return [n for n in names.split("\0") if n and not BUILT.intersection(Path(n).parts[:-1])]


def text(folder: Path, name: str) -> str:
    """Return a text file, or nothing for a link, a binary file or a very big one."""
    path = folder / name
    if path.is_symlink() or not path.is_file() or path.stat().st_size > LONGEST_TEXT:
        return ""
    data = path.read_bytes()
    return "" if b"\0" in data[:4096] else data.decode(errors="replace")


# --- Unsafe GitHub workflows


def workflows(folder: Path) -> list[Finding]:
    found = []

    def add(severity: str, where: str, title: str, advice: str) -> None:
        found.append(Finding("workflow", severity, where, title, advice))

    for name in files(folder):
        if not re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", name):
            continue
        content = text(folder, name)
        if match := re.search(r"(?m)^\s*permissions:\s*write-all\b", content):
            line = content[: match.start()].count("\n") + 1
            add("medium", f"{name}:{line}", "This workflow may change everything", "Allow only what it needs")
        elif not re.search(r"(?m)^\s*permissions:", content):
            advice = "Add `permissions: contents: read`, so it can't change the project"
            add("low", name, "This workflow does not say what it may do", advice)
        outsider = re.search(r"\bpull_request_target\b", content)
        if outsider and re.search(r"github\.event\.pull_request\.head|github\.head_ref", content):
            line = content[: outsider.start()].count("\n") + 1
            title = "Strangers may run code with your keys"
            add("high", f"{name}:{line}", title, "Use `pull_request` instead of `pull_request_target`")
    return found


# --- Missing basics


def basics(folder: Path) -> list[Finding]:
    names = files(folder)
    if not any(Path(n).suffix in CODE for n in names):
        return []
    top = [n.lower() for n in names if "/" not in n]
    missing = []
    if not any(n.startswith("readme") for n in top):
        missing.append("README")
    if not any(n.startswith(("license", "licence", "copying")) for n in top):
        missing.append("licence")
    if ".gitignore" not in top:
        missing.append(".gitignore")
    if not any(
        is_test(n) or re.search(r"(^test_|_test\.|\.(test|spec)\.|Tests?\.)", Path(n).name) for n in names
    ):
        missing.append("tests")
    if not missing:
        return []
    return [
        Finding("basics", "low", "The project", f"Missing: {', '.join(missing)}", "Add what fits the project")
    ]


# --- Private data

PHONE = re.compile(r"(?<![\w.+/-])(?:\+91[\s-]?|0)?([6-9]\d{4}[\s-]?\d{5})(?![\w-]|\.\d)")
FOREIGN_PHONE = re.compile(r"(?<![\w.+/-])\+(?!91)([1-9]\d{9,13})(?![\w-]|\.\d)")
EMAIL = re.compile(r"(?<![\w.+/:-])([\w.+-]+)@([\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,})\b")
MADE_UP = re.compile(
    r"example|test|dummy|fake|sample|noreply|yourname|your[-_.]?email|domain|localhost|invalid|\.local$"
)
NOT_READ = re.compile(
    r"(lock|\.lock|\.min\.\w+|\.svg|\.csv\.map|\.map)$|(^|/)(package-lock\.json|pnpm-lock\.yaml|LICEN[SC]E)"
)
DATABASE = r"\.(db3?|sqlite3?|mdb|accdb|dump|rdb)$"
LOGIN = "A file with a saved login"
HOLDS_LOGIN = re.compile(r"token|cookie|passw|secret|auth|\bsid\b", re.IGNORECASE)
PERSONAL = (
    (re.compile(r"(^|/)\.env(\.(local|production|prod|dev))?$"), "high", "A file for passwords and keys"),
    (
        re.compile(r"\.(pem|p12|pfx|jks|kdbx)$|(^|/)id_(rsa|ed25519)$"),
        "high",
        "A file that can hold a private key",
    ),
    (re.compile(DATABASE), "medium", "A database, which can hold personal data"),
    (
        re.compile(r"(^|/)(cookies?|session|credentials)\.(txt|json|pkl)$"),
        "high",
        LOGIN,
    ),
)


def made_up_number(digits: str) -> bool:
    steps = {int(b) - int(a) for a, b in zip(digits, digits[1:], strict=False)}
    return len(set(digits)) <= 3 or len(steps - {-9, 9}) == 1


def private_spots(line: str) -> list[tuple[int, int, str]]:
    """Return where a line holds a phone number or an email address that does not look made up."""
    line = re.sub(r"https?://\S+", lambda m: " " * len(m[0]), line)
    spots = [
        (*match.span(1), "phone")
        for pattern in (PHONE, FOREIGN_PHONE)
        for match in pattern.finditer(line)
        if not made_up_number(re.sub(r"\D", "", match[1]))
    ]
    for match in EMAIL.finditer(line):
        if not MADE_UP.search(match[0].lower()) and not match[2].endswith((".png", ".jpg", ".svg")):
            spots.append((*match.span(), "email"))
    return spots


def personal_file(folder: Path, name: str) -> tuple[str, str] | None:
    """Return how bad it is and what it is, if a file is private as a whole.

    A search can't clear such a file: a spoken email address in a database looks like any other text.
    """
    if ".example." in Path(name).name:  # made to be shown
        return None
    for pattern, severity, title in PERSONAL:
        if pattern.search(name) and (title != LOGIN or HOLDS_LOGIN.search(text(folder, name))):
            return severity, title
    return None


def private_data(folder: Path, tests: bool = False) -> list[Finding]:
    """Find phone numbers, email addresses and personal files. The report never repeats what it found."""
    found = []
    for name in files(folder):
        if is_test(name) and not tests:
            continue
        if personal := personal_file(folder, name):
            advice = "If it is real, remove it, add it to .gitignore and change what was in it"
            found.append(Finding("private", personal[0], name, f"{personal[1]} is in the project", advice))
        if NOT_READ.search(name):
            continue
        lines: dict[str, set[int]] = {"phone": set(), "email": set()}
        for number, line in enumerate(text(folder, name).splitlines(), 1):
            for _, _, kind in private_spots(line):
                lines[kind].add(number)
        for kind, one, many, severity in (
            ("phone", "a phone number", "phone numbers", "medium"),
            ("email", "an email address", "email addresses", "low"),
        ):
            if at := lines[kind]:
                title = f"Looks like {one if len(at) == 1 else f'{many} on {len(at)} lines'}"
                advice = "Remove it if it is private"
                found.append(Finding("private", severity, f"{name}:{min(at)}", title, advice))
    return found


def old_private_data(folder: Path) -> list[Finding]:
    """Find private data that is only in old commits. Everyone who can see the project can still read it."""
    command = ["git", "-C", str(folder), "log", "-p", "-U0", "--no-color", "--no-ext-diff", "--format="]
    try:
        done = subprocess.run(command, capture_output=True, timeout=300)  # noqa: S603
    except subprocess.TimeoutExpired as error:
        raise ScanFailed("the old commits took too long") from error
    if done.returncode != 0:
        return []  # no commits
    here = {(f.where.split(":")[0], f.title.split(" on ")[0]) for f in private_data(folder)}
    places: dict[str, set[str]] = {"phone": set(), "email": set(), "file": set()}
    now, name = set(files(folder)), ""
    for line in done.stdout.decode(errors="replace").splitlines():
        if line.startswith("diff --git "):
            name = line.rsplit(" b/", 1)[-1]
            private = ".example." not in name and any(
                p.search(name) and title != LOGIN for p, _, title in PERSONAL
            )
            if private and name not in now and not BUILT.intersection(Path(name).parts):
                places["file"].add(name)
        elif line.startswith("+") and not line.startswith("+++") and not is_test(name):
            if not NOT_READ.search(name) and not BUILT.intersection(Path(name).parts):
                for _, _, kind in private_spots(line[1:]):
                    places[kind].add(name)
    found = []
    for kind, one, many, severity in (
        ("phone", "a phone number", "phone numbers", "medium"),
        ("email", "an email address", "email addresses", "low"),
        ("file", "a private file", "private files", "medium"),
    ):
        titles = (f"Looks like {one}", f"Looks like {many}")
        old = sorted(n for n in places[kind] if not any((n, title) in here for title in titles))
        if old:
            shown = ", ".join(old[:3]) + (f" and {len(old) - 3} more" if old[3:] else "")
            advice = f"From {shown}. Make the project private, or make a clean copy without old commits"
            title = f"Old commits hold what looks like {one if len(old) == 1 else many}"
            found.append(Finding("private", severity, "Old commits", title, advice))
    return found


# --- Outdated languages and libraries


def lookup(client: httpx.Client, url: str) -> httpx.Response | None:
    try:
        response = client.get(url)
        return response if response.status_code == 200 else None
    except httpx.HTTPError:
        return None


def languages(folder: Path) -> list[tuple[str, str, str]]:
    """Return (product, version, file) for each language version that the project asks for."""
    asked = []
    for name in files(folder):
        base, content = Path(name).name, ""
        if base in ("pom.xml", "pyproject.toml", ".python-version", ".nvmrc") or base.startswith(
            "Dockerfile"
        ):
            content = text(folder, name)
        if base == "pom.xml":
            tag = (
                r"<(?:maven\.compiler\.(?:release|source)|java\.version|release|source)>\s*(?:1\.)?(\d+)\s*<"
            )
            if match := re.search(tag, content):
                asked.append(("java", match[1], name))
        elif base == "pyproject.toml":
            if match := re.search(r"requires-python\s*=\s*\"[^\"]*?(?:==|~=|<=|>=)\s*(3\.\d+)", content):
                asked.append(("python", match[1], name))
        elif base == ".python-version":
            if match := re.match(r"\s*(3\.\d+)", content):
                asked.append(("python", match[1], name))
        elif base == ".nvmrc":
            if match := re.match(r"\s*v?(\d+)", content):
                asked.append(("nodejs", match[1], name))
        elif base.startswith("Dockerfile"):
            for image, version in re.findall(r"(?mi)^FROM\s+(?:\S+/)?(python|node):(\d+(?:\.\d+)?)", content):
                python = image.lower() == "python"
                asked.append(("python", version, name) if python else ("nodejs", version.split(".")[0], name))
    return sorted(set(asked))


NAMES = {"python": "Python", "java": "Java", "nodejs": "Node.js"}
CALENDARS = {"python": "python", "java": "eclipse-temurin", "nodejs": "nodejs"}


def ended(cycles: list[dict], version: str, today: date) -> str | None:
    """Return the day on which support for a version ended."""
    for cycle in cycles:
        if str(cycle["cycle"]) == version:
            end = cycle["eol"]
            if end is True:
                return "some time ago"
            return end if isinstance(end, str) and date.fromisoformat(end) <= today else None
    return None


def old_languages(folder: Path, client: httpx.Client) -> list[Finding]:
    found, calendars = [], {}
    for product, version, name in languages(folder):
        if product not in calendars:
            response = lookup(client, f"https://endoflife.date/api/{CALENDARS[product]}.json")
            if not response:
                raise ScanFailed("the list of supported versions could not be read")
            calendars[product] = response.json()
        if day := ended(calendars[product], version, date.today()):
            title = f"{NAMES[product]} {version} gets no more security updates"
            found.append(
                Finding("old", "medium", name, title, f"Support ended {day}. Move to a newer version")
            )
    return found


def direct_libraries(folder: Path) -> list[tuple[str, str, str, str]]:
    """Return (kind, library, version, file) for the libraries that the project itself asks for."""
    asked = []
    for name in files(folder):
        base, content = Path(name).name, None
        if re.fullmatch(r"requirements[\w.-]*\.txt|pom\.xml|package\.json|uv\.lock", base):
            content = text(folder, name) if base != "uv.lock" else (folder / name).read_text(errors="replace")
        if not content:
            continue
        if base.endswith(".txt"):
            pins = re.findall(r"(?m)^\s*([\w.-]+)(?:\[[^\]]*\])?\s*==\s*([\w.]+)", content)
            asked += [("python", library, version, name) for library, version in pins]
        elif base == "uv.lock":
            try:
                packages = tomllib.loads(content).get("package", [])
            except tomllib.TOMLDecodeError:
                continue
            versions = {p["name"]: p.get("version", "") for p in packages}
            own = [p for p in packages if {"editable", "virtual"} & set(p.get("source", {}))]
            wanted = {d["name"] for p in own for d in p.get("dependencies", [])} - {p["name"] for p in own}
            asked += [("python", library, versions.get(library, ""), name) for library in sorted(wanted)]
        elif base == "pom.xml":
            values = dict(re.findall(r"<([\w.-]+)>\s*([^<>\s]+)\s*</\1>", content))
            block = (
                r"<groupId>\s*([\w.-]+)\s*</groupId>\s*<artifactId>\s*([\w.-]+)\s*</artifactId>\s*"
                r"<version>\s*([^<\s]+)"
            )
            for group, artifact, version in re.findall(block, content):
                version = re.sub(r"\$\{(.+?)\}", lambda m, values=values: values.get(m[1], ""), version)
                asked.append(("java", f"{group}:{artifact}", version, name))
        else:
            try:
                data = json.loads(content)
            except ValueError:
                continue
            listed = {**(data.get("dependencies") or {}), **(data.get("devDependencies") or {})}
            asked += [("node", library, version.lstrip("^~"), name) for library, version in listed.items()]
    return [a for a in asked if re.match(r"\d", a[2])]


def newest(client: httpx.Client, kind: str, library: str) -> str | None:
    if kind == "python":
        response = lookup(client, f"https://pypi.org/pypi/{library}/json")
        return response.json()["info"]["version"] if response else None
    if kind == "node":
        response = lookup(client, f"https://registry.npmjs.org/{library.replace('/', '%2f')}/latest")
        return response.json()["version"] if response else None
    group, artifact = library.split(":")
    base = f"https://repo1.maven.org/maven2/{group.replace('.', '/')}/{artifact}/maven-metadata.xml"
    response = lookup(client, base)
    if not response:
        return None
    versions = re.findall(r"<version>([^<]+)</version>", response.text)
    stable = [v for v in versions if re.fullmatch(r"\d+(\.\d+)*([.-](jre|Final|RELEASE|GA))?", v)]
    return max(stable, key=lambda v: [int(n) for n in re.findall(r"\d+", v)], default=None)


def old_libraries(folder: Path, client: httpx.Client) -> list[Finding]:
    """Make one finding per file for the libraries that are at least one main version behind."""
    asked = sorted(set(direct_libraries(folder)))
    with ThreadPoolExecutor(8) as pool:
        latest = list(pool.map(lambda a: newest(client, a[0], a[1]), asked))
    behind: dict[str, list[str]] = {}
    for (_, library, version, name), new in zip(asked, latest, strict=True):
        main, new_main = re.match(r"\d+", version), re.match(r"\d+", new or "")
        if main and new_main and int(new_main[0]) > int(main[0]):
            behind.setdefault(name, []).append(f"{library.split(':')[-1]} {version} (newest is {new})")
    found = []
    for name, items in behind.items():
        title = f"{len(items)} {'library is' if len(items) == 1 else 'libraries are'} a main version behind"
        shown = ", ".join(items[:6]) + (f" and {len(items) - 6} more" if items[6:] else "")
        found.append(Finding("old", "low", name, title, shown))
    return found


# --- README and links

COMMAND = re.compile(
    r"(?m)^\s*(?:[$>]\s*)?(?:uv run\s+)?(?:python3?|py|node|bash|sh|pytest|streamlit run)\s+"
    r"((?:\./)?[\w./-]+\.(?:py|js|ts|sh))\b"
)


def readme(folder: Path) -> list[Finding]:
    """Find commands in the README that start a file that is not there."""
    names = files(folder)
    known = {Path(n).name.lower() for n in names}
    found = []
    for name in names:
        if not re.fullmatch(r"(.*/)?readme\.md", name, re.IGNORECASE):
            continue
        blocks = re.findall(r"```\w*\n(.*?)```|`([^`\n]+)`", text(folder, name), re.DOTALL)
        started = [path for block in blocks for part in block for path in COMMAND.findall(part)]
        missing = [p for p in dict.fromkeys(started) if Path(p).name.lower() not in known]
        if missing:
            title = (
                f"The README starts {len(missing)} {'file' if len(missing) == 1 else 'files'} not found here"
            )
            found.append(Finding("readme", "low", name, title, ", ".join(missing[:8])))
    return found


def links(folder: Path, client: httpx.Client) -> list[Finding]:
    """Find links in the README that lead nowhere. Only a clear "not found" counts, never a refusal."""
    where: dict[str, str] = {}
    for name in files(folder):
        if re.fullmatch(r"(docs/)?readme\.md", name, re.IGNORECASE):
            prose = re.sub(r"```.*?```|`[^`\n]+`", "", text(folder, name), flags=re.DOTALL)
            for url in re.findall(r"https?://[^\s<>\"'\])]+", prose):
                where.setdefault(url.rstrip(".,;:!"), name)

    def broken(url: str) -> bool:
        host = urlparse(url).hostname or ""
        if (
            "." not in host
            or re.fullmatch(r"[\d.]+", host)
            or re.search(r"example\.|localhost|\{|\}|\$", url)
        ):
            return False
        try:
            return client.get(url).status_code in (404, 410)
        except httpx.HTTPError:
            return False

    chosen = list(where)[:MOST_LINKS]
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(broken, chosen))
    return [
        Finding("link", "low", where[url], "A link leads nowhere", url)
        for url, bad in zip(chosen, results, strict=True)
        if bad
    ]


# --- Messy code


def messy(folder: Path) -> list[Finding]:
    """Make at most three findings for a project: unused code, very long functions and copied code."""
    code = [n for n in files(folder) if Path(n).suffix in CODE and not (folder / n).is_symlink()]
    if not code:
        return []
    found = []

    def add(count: int, one: str, many: str, places: list[str]) -> None:
        shown = ", ".join(places[:3]) + (f" and {len(places) - 3} more" if places[3:] else "")
        found.append(Finding("messy", "low", "The project", f"{count} {one if count == 1 else many}", shown))

    if any(n.endswith(".py") for n in code):
        rules = [
            "ruff",
            "check",
            "--isolated",
            "--no-cache",
            "--select",
            "F401,F841",
            "--output-format",
            "json",
        ]
        unused = [
            u
            for u in json.loads(run([*rules, str(folder)], (0, 1)))
            if not u["filename"].endswith("__init__.py")
        ]
        places = [f"{Path(u['filename']).relative_to(folder)}:{u['location']['row']}" for u in unused]
        if places:
            add(len(places), "unused import or variable", "unused imports and variables", places)

    skip = [part for name in sorted(BUILT) for part in ("-x", f"*/{name}/*")]
    output = run(
        ["lizard", "-Eduplicate", "-L", str(LONG_FUNCTION), "-C", "999", "-w", *skip, str(folder)], (0, 1)
    )
    long = re.findall(r"(?m)^(.+?):(\d+): warning: .*? (\d+) length", output)
    long = sorted((f for f in long if int(f[2]) > LONG_FUNCTION), key=lambda f: -int(f[2]))
    if long:
        places = [f"{Path(file).relative_to(folder)}:{line} ({size} lines)" for file, line, size in long]
        add(len(long), "very long function", "very long functions", places)
    if match := re.search(r"Total duplicate rate: ([\d.]+)%", output):
        if float(match[1]) >= 15:
            title = f"About {float(match[1]):.0f}% of the code is copied from another place in the project"
            found.append(Finding("messy", "low", "The project", title, "Move shared code to one place"))
    return found


def client() -> httpx.Client:
    return httpx.Client(timeout=15, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 (link check)"})


def everything(folder: Path) -> tuple[list[Finding], list[str]]:
    """Return everything found, and the checks that could not finish."""
    found, unfinished = [], []
    with client() as web:
        checks = {
            "workflows": lambda: workflows(folder),
            "basics": lambda: basics(folder),
            "private data": lambda: private_data(folder),
            "old private data": lambda: old_private_data(folder),
            "language versions": lambda: old_languages(folder, web),
            "library versions": lambda: old_libraries(folder, web),
            "README": lambda: readme(folder),
            "links": lambda: links(folder, web),
            "messy code": lambda: messy(folder),
        }
        for name, check in checks.items():
            try:
                found += check()
            except (ScanFailed, ValueError, KeyError, OSError):
                unfinished.append(name)
    return found, unfinished
