"""Checks whether a project can still be installed and built. Skuld runs this in her locked area.

It does not start the program itself: that could open windows, ask for keys or change something for real.
"""

import re
import shlex
from pathlib import Path

from caretaker import prove
from caretaker.scanners import BUILT, Finding

MOST_PLACES = 4
# This computer is the reason, not the project, so the result says nothing.
OUR_FAULT = re.compile(
    r"fatal error: \S+\.h|portaudio|requires a different python|invalid target release|"
    r"release version \d+ not supported|requires-python|pywin32|pypiwin32|"
    r"could not resolve|temporary failure|connection (reset|refused)|timed out|it took too long|429|"
    r"unsupported engine|no space left",
    re.IGNORECASE,
)
# Lists the imports at the top of each file that are neither in the project, in Python nor installed.
# An import inside "try" or a function is often optional, so it does not count.
IMPORTS = """
import ast, importlib.util, pathlib, sys
skip = {".venv", "node_modules", "build", "dist"}
files = [p for p in pathlib.Path(".").rglob("*.py") if not skip & set(p.parts)]
own = {p.stem for p in files} | {part for p in files for part in p.parts[:-1]}
missing = set()
for path in files:
    try:
        tree = ast.parse(path.read_bytes())
    except (SyntaxError, ValueError):
        continue
    for node in tree.body:
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
        if isinstance(node, ast.ImportFrom) and not node.level:
            names = [node.module]
        for name in {n.split(".")[0] for n in names} - own - set(sys.stdlib_module_names):
            if not importlib.util.find_spec(name):
                missing.add(name)
print("MISSING " + " ".join(sorted(missing)))
"""


def places(folder: Path) -> list[Path]:
    """Return the folder that can be built, or the ones right below it."""
    if prove.tool(folder):
        return [folder]
    below = [p for p in sorted(folder.iterdir()) if p.is_dir() and not p.is_symlink()]
    return [p for p in below if p.name[0] != "." and p.name not in BUILT and prove.tool(p)][:MOST_PLACES]


def last_error(output: str) -> str:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    errors = [line for line in lines if re.search(r"error|cannot|not found|failed", line, re.IGNORECASE)]
    return (errors or lines or ["No message"])[0][:200]


def check(folder: Path) -> list[Finding]:
    found = []
    if not (chosen := places(folder)):
        advice = "I only know Python, Maven and npm projects"
        return [Finding("start", "low", "The project", "I could not try to build it", advice)]
    for place in chosen:
        kit = prove.tool(place)
        where = "The project" if place == folder else place.name
        commands = [kit.prepare, kit.build]
        python = kit.name == "pytest"
        if python:
            uv = "uv run" in kit.build
            start = "../venv/bin/uv run --no-sync python" if uv else "../venv/bin/python"
            commands.append(f"{start} -c {shlex.quote(IMPORTS)}")
        results, output = prove.attempt(place, {}, commands, 4000)
        if OUR_FAULT.search(output) and not all(results):
            title = "I could not try to build it on this computer"
            found.append(Finding("start", "low", where, title, last_error(output)))
            continue
        if not results[0]:
            title = "Its libraries can't be installed any more"
        elif not results[1]:
            title = "It can't be built any more"
        else:
            missing = re.search(r"MISSING (.+)", output) if python and results[2] else None
            if missing:
                title = "It needs libraries that it does not list"
                found.append(
                    Finding(
                        "start", "medium", where, title, f"Used in the code: {', '.join(missing[1].split())}"
                    )
                )
            continue
        found.append(Finding("start", "high", where, title, last_error(output)))
    return found
