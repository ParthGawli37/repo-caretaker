"""Tries the caretaker on a folder on this computer and changes nothing in it.

python -m caretaker.try_folder sample results
"""

import difflib
import shutil
import sys
import tempfile
from pathlib import Path

from caretaker import scanners, work
from caretaker.ai import AI


def main(source: str, output: str) -> int:
    results = Path(output)
    results.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary) / "project"
        skip = shutil.ignore_patterns(
            ".git", ".venv", "__pycache__", "node_modules", "target", "planted.toml"
        )
        shutil.copytree(source, folder, ignore=skip)
        findings, unfinished = scanners.scan(folder)
        print(f"Scanners: {len(findings)} problems found")
        for f in findings:
            print(f"  {f.where}: {f.title}. {f.advice}"[:200])
        if unfinished:
            print(f"Could not finish: {', '.join(unfinished)}")
        ai = AI()
        outcome = work.improve(
            folder, findings, work.changed_files(folder, None), ai if ai.services else None
        )
        if not ai.services or outcome.ai_unavailable:
            print("No AI model answered, so the code review is missing or not complete")
        for number, (fix, proof) in enumerate(outcome.proven, 1):
            print(f"\nFIX {number}: {fix.title}\n  {fix.why}\n  {proof}\n  {fix.found_by}")
            text = [f"# {fix.title}", "", work.description(fix, proof), "", "```diff"]
            new = fix.files | ({fix.test[0]: fix.test[1]} if fix.test else {})
            for name, after in new.items():
                path = folder / name
                before = path.read_text().splitlines() if path.exists() else []
                text += difflib.unified_diff(
                    before, after.splitlines(), f"a/{name}", f"b/{name}", lineterm=""
                )
            (results / f"fix-{number}.md").write_text("\n".join([*text, "```", ""]))
        for fix, reason in outcome.dropped:
            print(f"\nTHROWN AWAY: {fix.title}\n  {reason}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("Use: python -m caretaker.try_folder <project folder> <results folder>")
    sys.exit(main(sys.argv[1], sys.argv[2]))
