"""Takes private data out of a project. It only follows fixed rules: no AI sees the data.

A phone number becomes 9999999999, an email address you@example.com, and a file that is private as a whole
goes away. The owner always decides, because only they know what is really private.
"""

import hashlib
import re
from pathlib import Path

from caretaker.checks import NOT_READ, files, personal_file, private_spots, text
from caretaker.fixes import Fix
from caretaker.report import count
from caretaker.scanners import is_test

EMAIL = "you@example.com"


def without_private_data(line: str) -> str:
    for start, end, kind in sorted(private_spots(line), reverse=True):
        found = line[start:end]
        line = line[:start] + (EMAIL if kind == "email" else re.sub(r"\d", "9", found)) + line[end:]
    return line


# Left out of a copy that others will see, because no search can tell what is said or shown in them.
RECORDING = re.compile(
    r"\.(wav|mp3|m4a|ogg|opus|flac|aac|amr|webm|mp4|mov|avi|mkv|log|pkl|pickle)$", re.IGNORECASE
)


def changes(folder: Path, for_others: bool = False) -> dict[str, str | None]:
    """Return the new text of each file that holds private data, or None for a file that must go."""
    new: dict[str, str | None] = {}
    for name in files(folder):
        if is_test(name) and not for_others:
            continue
        if personal_file(folder, name) or (for_others and RECORDING.search(name)):
            new[name] = None
        elif not NOT_READ.search(name):
            old = text(folder, name)
            if "\ufffd" in old:
                continue  # not plain text, so writing it back could damage it
            clean = "".join(without_private_data(line) for line in old.splitlines(keepends=True))
            if clean != old:
                new[name] = clean
    if gone := [name for name, content in new.items() if content is None]:
        ignored = text(folder, ".gitignore")
        lines = [f"/{name}" for name in gone if f"/{name}" not in ignored.splitlines()]
        if lines:
            start = ignored + ("\n" if ignored and not ignored.endswith("\n") else "")
            new[".gitignore"] = (
                start + "# Private files, kept only on my computer\n" + "\n".join(lines) + "\n"
            )
    return new


def fix(folder: Path) -> Fix | None:
    new = changes(folder)
    if not new:
        return None
    gone = sum(content is None for content in new.values())
    changed = len(new) - gone - (gone > 0 and ".gitignore" in new)
    did = []
    why = "The project holds what looks like private data."
    if changed:
        did.append(f"placeholders in {count(changed, 'file')}")
        why += " This puts placeholders in the place of phone numbers and email addresses."
    if gone:
        did.append(f"{count(gone, 'private file')} out of Git")
        why += (
            " It also takes private files out of Git. Copy them to another place before you pull this change,"
            " because Git then deletes them on your computer too."
        )
    why += (
        " Old commits still hold the data. To get rid of those, use the Clean copy button of the caretaker."
    )
    names = hashlib.sha256("\n".join(sorted(new)).encode()).hexdigest()[:8]
    title = f"Take out private data: {', '.join(did)}"
    return Fix(title, why, "private", new, found_by="fixed rules, no AI", key=f"private-{names}")
