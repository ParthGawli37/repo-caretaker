"""Tries Verdandi and Skuld on a folder on this computer and changes nothing in it.

python -m caretaker.try_folder sample results
"""

import difflib
import shutil
import sys
import tempfile
from pathlib import Path

from caretaker import prove, scanners, skuld, verdandi
from caretaker.ai import AI, NoModel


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
        print(f"URD found {len(findings)} problems")
        for f in findings:
            print(f"  {f.where}: {f.title}. {f.advice}"[:200])
        if unfinished:
            print(f"  Could not finish: {', '.join(unfinished)}")

        ai = AI()
        helper = ai if ai.services else None
        written, unread, _ = verdandi.write(folder, findings, verdandi.changed_files(folder, None), helper)
        print(f"\nVERDANDI wrote {len(written)} fixes")
        if not helper or unread:
            print("  No AI model answered, so the code review is missing or not complete")

        number = 0
        for first in written:
            fix, tries = first, 0
            while fix:
                proof = prove.prove(folder, fix)
                print(f"\nSKULD {'accepts' if proof.good else 'rejects'}: {fix.title}")
                print(f"  {fix.why}\n  {proof.reason}\n  {fix.found_by}")
                if proof.good:
                    ask = skuld.why_ask(folder, fix, proof)
                    print(
                        f"  You decide, because {ask}."
                        if ask
                        else "  Small and fully tested: she may merge it."
                    )
                    number += 1
                    save(results / f"fix-{number}.md", folder, fix, skuld.description(fix, proof, ask))
                    break
                try:
                    fix = verdandi.again(folder, fix, helper) if tries == 0 else None
                except NoModel:
                    fix = None
                tries += 1
    return 0


def save(file: Path, folder: Path, fix: verdandi.Fix, text: str) -> None:
    lines = [f"# {fix.title}", "", text, "", "```diff"]
    for name, after in (fix.files | ({fix.test[0]: fix.test[1]} if fix.test else {})).items():
        path = folder / name
        before = path.read_text().splitlines() if path.exists() else []
        lines += difflib.unified_diff(
            before, (after or "").splitlines(), f"a/{name}", f"b/{name}", lineterm=""
        )
    file.write_text("\n".join([*lines, "```", ""]))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("Use: python -m caretaker.try_folder <project folder> <results folder>")
    sys.exit(main(sys.argv[1], sys.argv[2]))
