"""Wakes one of the three Norns.

    python -m caretaker look|urd|verdandi|skuld [--all]

The run log is public, so it shows only counts: no project names and no findings.
"""

import contextlib
import os
import sys
import tomllib
from pathlib import Path

from caretaker import skuld, urd, verdandi
from caretaker.ai import AI
from caretaker.github import GitHub
from caretaker.well import Well


def main(arguments: list[str]) -> int:
    command = arguments[0] if arguments else ""
    if command not in ("look", "urd", "verdandi", "skuld"):
        print("Use: python -m caretaker look|urd|verdandi|skuld [--all]")
        return 2
    settings = tomllib.loads(Path("settings.toml").read_text())
    # Taken out of the environment, so the scanners and the projects never see them.
    ai = AI()
    github = GitHub(os.environ.pop("CARETAKER_TOKEN"))
    try:
        well = Well(github, settings)
    except PermissionError as error:
        print(error)
        return 1
    try:
        if command == "verdandi":
            verdandi.work(github, well, ai)
        elif command == "skuld":
            skuld.work(github, well)
        else:
            urd.work(github, well, everything="--all" in arguments, only_look=command == "look")
    except Exception:
        if command != "look":  # don't leave her shown as working
            with contextlib.suppress(Exception):
                well.finish(command)
        raise
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as error:  # noqa: BLE001 - the message could name a private project
        print(f"Stopped by {type(error).__name__}")
        if status := getattr(getattr(error, "response", None), "status_code", None):
            print(f"GitHub answered {status}")
        sys.exit(1)
