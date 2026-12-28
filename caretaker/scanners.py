"""Runs the free scanners on a copy of a project. None of them runs the project's own code."""

import json
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

TIMEOUT = 600
BUILT = {"target", "node_modules", ".venv", "dist", "build"}  # copies that a build made
FALSE_ALARMS = (
    "python36-compatibility",
    "python37-compatibility",
)  # about Python versions that are long gone


@dataclass(frozen=True)
class Finding:
    kind: str  # "library", "key" or "code"
    severity: str  # "high", "medium" or "low"
    where: str
    title: str
    advice: str

    as_dict = asdict


class ScanFailed(Exception):
    """A scanner did not finish, so its result is unknown. Never treat this as "nothing found"."""


def run(command: list[str], good_exits: tuple[int, ...]) -> str:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=TIMEOUT)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ScanFailed(f"{command[0]} did not finish") from error
    if done.returncode not in good_exits:
        raise ScanFailed(f"{command[0]} stopped with exit code {done.returncode}")
    return done.stdout


def libraries(folder: Path) -> list[Finding]:
    # 0: nothing found, 1: flaws found, 128: the project lists no libraries
    command = ["osv-scanner", "scan", "source", "--recursive", "--format", "json", str(folder)]
    text = run(command, (0, 1, 128))
    return read_libraries(json.loads(text), folder) if text.strip() else []


def level(score: str) -> str:
    try:
        number = float(score)
    except ValueError:
        return "medium"  # no score was published
    return "high" if number >= 7 else "medium" if number >= 4 else "low"


def fixed_versions(vulnerabilities: list[dict], name: str) -> list[str]:
    return sorted(
        {
            event["fixed"]
            for vulnerability in vulnerabilities
            for affected in vulnerability.get("affected", [])
            if affected.get("package", {}).get("name") == name
            for span in affected.get("ranges", [])
            if span.get("type") != "GIT"
            for event in span.get("events", [])
            if "fixed" in event
        }
    )


def read_libraries(report: dict, folder: Path) -> list[Finding]:
    found = []
    for result in report.get("results") or []:
        path = Path(result["source"]["path"])
        where = str(path.relative_to(folder)) if path.is_relative_to(folder) else path.name
        for entry in result["packages"]:
            package = entry["package"]
            for group in entry.get("groups", []):
                flaws = [v for v in entry.get("vulnerabilities", []) if v["id"] in group["ids"]]
                fixes = fixed_versions(flaws, package["name"])
                found.append(
                    Finding(
                        kind="library",
                        severity=level(group.get("max_severity", "")),
                        where=where,
                        title=f"{package['name']} {package['version']} has a known flaw ({group['ids'][0]})",
                        advice=f"Fixed in {', '.join(fixes)}" if fixes else "No fixed version is out yet",
                    )
                )
    return found


def keys(folder: Path) -> list[Finding]:
    common = ["--redact", "--no-banner", "--exit-code", "0", "--report-format", "json", "--report-path", "-"]
    history = json.loads(run(["gitleaks", "git", str(folder), *common], (0,)) or "[]")
    files = json.loads(run(["gitleaks", "dir", str(folder), *common], (0,)) or "[]")
    return read_keys(history, files, folder)


def is_test(name: str) -> bool:
    return any(
        part.lower() in ("test", "tests") or part.lower().startswith("test_") for part in Path(name).parts
    )


def read_keys(history: list[dict], files: list[dict], folder: Path) -> list[Finding]:
    def place(leak: dict) -> tuple[str, str]:
        path = Path(leak["File"])
        name = str(path.relative_to(folder)) if path.is_relative_to(folder) else str(path)
        return name, leak["RuleID"]

    def finding(name: str, where: str, severity: str, title: str, advice: str) -> Finding:
        if is_test(name):
            severity, advice = "low", "Probably a made-up key for a test. Check that it is not a real one"
        return Finding("key", severity, where, title, advice)

    now = {place(leak): leak["StartLine"] for leak in files if not place(leak)[0].startswith(".git/")}
    old = {place(leak) for leak in history} - now.keys()
    found = []
    for (name, rule), line in sorted(now.items()):
        title, advice = f"A key is in the code ({rule})", "Replace the key, then remove it"
        found.append(finding(name, f"{name}:{line}", "high", title, advice))
    for name, rule in sorted(old):
        title, advice = f"An old commit holds a key ({rule})", "Make sure this key no longer works"
        found.append(finding(name, name, "medium", title, advice))
    return found


def code(folder: Path) -> list[Finding]:
    command = [
        "semgrep",
        "scan",
        "--config",
        "p/default",
        "--metrics",
        "off",
        "--json",
        "--quiet",
        str(folder),
    ]
    return read_code(json.loads(run(command, (0,))), folder)


def source(result: dict) -> str:
    """Return the lines that a finding is about."""
    try:
        lines = Path(result["path"]).read_text(errors="replace").splitlines()
    except OSError:
        return ""
    first = result["start"]["line"]
    return "\n".join(lines[first - 1 : result.get("end", {}).get("line", first)])


def read_code(report: dict, folder: Path) -> list[Finding]:
    levels = {"CRITICAL": "high", "ERROR": "high", "HIGH": "high", "WARNING": "medium", "MEDIUM": "medium"}
    found = []
    for result in report["results"]:
        extra = result["extra"]
        if extra.get("metadata", {}).get("confidence") == "LOW":
            continue  # mostly false alarms
        if any(name in result["check_id"] for name in FALSE_ALARMS):
            continue
        path = Path(result["path"])
        if "hash" in result["check_id"] and "usedforsecurity=False" in source(result):
            continue  # the code says itself that this hash protects nothing
        name = path.relative_to(folder) if path.is_relative_to(folder) else path
        found.append(
            Finding(
                kind="code",
                severity=levels.get(extra["severity"], "low"),
                where=f"{name}:{result['start']['line']}",
                title=result["check_id"].rsplit(".", 1)[-1].replace("-", " "),
                advice=" ".join(extra["message"].split()),
            )
        )
    return found


def scan(folder: Path) -> tuple[list[Finding], list[str]]:
    """Return everything found, and the checks that could not finish."""
    found, unfinished = [], []
    for name, check in (("libraries", libraries), ("keys", keys), ("code", code)):
        try:
            found += check(folder)
        except (ScanFailed, ValueError, KeyError):
            unfinished.append(name)
    found = [f for f in found if f.kind == "key" or not BUILT.intersection(Path(f.where).parts[:-1])]
    return found, unfinished
