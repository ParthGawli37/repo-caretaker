"""Updates the libraries in uv.lock.

The uv tool may run a library's own setup code, so it runs in the same locked-down place as project code.
"""

import hashlib
import shlex
import tomllib
from pathlib import Path

from caretaker import prove
from caretaker.fixes import Fix, version_key
from caretaker.scanners import Finding

UV = "python3 -m venv ../venv && ../venv/bin/pip install -q uv"


def versions(lock: str) -> dict[str, str]:
    return {p["name"]: p.get("version", "") for p in tomllib.loads(lock).get("package", [])}


def lock_fixes(folder: Path, findings: list[Finding]) -> list[Fix]:
    files = dict.fromkeys(
        f.where for f in findings if f.kind == "library" and Path(f.where).name == "uv.lock"
    )
    return [fix for name in files if (fix := lock_fix(folder, findings, name))]


def lock_fix(folder: Path, findings: list[Finding], lock: str = "uv.lock") -> Fix | None:
    """Make one fix that updates every library with a known flaw, because they share one file."""
    flawed = {}
    for f in findings:
        if f.kind == "library" and f.where == lock and f.advice.startswith("Fixed in "):
            name = f.title.split(" has a known flaw")[0].rsplit(" ", 1)[0]
            flawed[name] = flawed.get(name, 0) + 1
    if not flawed or not (folder / lock).is_file():
        return None
    wanted = " ".join(f"--upgrade-package {shlex.quote(name)}" for name in sorted(flawed))
    place = shlex.quote(str(Path(lock).parent))
    command = f"cd {place} && ({UV} && ../venv/bin/uv lock {wanted}) > /dev/null 2>&1 && cat uv.lock"
    [worked], new = prove.attempt(folder, {}, [command], keep=None)
    try:
        before, after = versions((folder / lock).read_text()), versions(new)
    except tomllib.TOMLDecodeError:
        return None
    raised = [
        n for n in sorted(flawed) if n in after and version_key(after[n]) > version_key(before.get(n, "0"))
    ]
    if not worked or not raised:
        return None
    changes = [f"{n} from {before.get(n)} to {after[n]}" for n in raised]
    count = sum(flawed[n] for n in raised)
    return Fix(
        title=f"Update {raised[0]}"
        + (f" and {len(raised) - 1} more" if raised[1:] else "")
        + ": known security flaws",
        why=f"{len(raised)} libraries have {count} known security flaws. This updates {'; '.join(changes)}.",
        kind="library",
        files={lock: new},
        steps=[(n, before[n], v) for n, v in after.items() if n in before and before[n] != v],
        found_by="OSV-Scanner",
        key="libraries-" + hashlib.sha256(" ".join(changes).encode()).hexdigest()[:10],
    )
