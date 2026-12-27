# Repo Caretaker

Watches all my GitHub projects day and night, finds problems and writes them on a private status page. It runs on
GitHub for free, so no computer has to stay on.

It checks each project for:

- libraries with known security flaws ([OSV-Scanner](https://github.com/google/osv-scanner))
- leaked keys and passwords, also in old commits ([Gitleaks](https://github.com/gitleaks/gitleaks))
- risky code ([Semgrep](https://github.com/semgrep/semgrep))
- tests that fail on GitHub

About every 10 minutes it looks for new commits and new projects. Every Monday it checks everything again, because new
flaws are found in old libraries. It never changes a project.

## Set it up

1. Make a **private** repository named `caretaker-reports`, with a README. The status page goes there.
2. Make a [fine-grained token](https://github.com/settings/personal-access-tokens/new) for **All repositories** with
   these permissions: **Contents** and **Pull requests** read and write, **Actions** read-only.
3. In this repository, open **Settings > Secrets and variables > Actions** and save the token as `CARETAKER_TOKEN`.
4. Open **Actions > Watch > Run workflow** to start the first check. After that it runs by itself.

To leave out a project, add its name to `ignore` in `settings.toml`. Forks and archived projects are always left out.

## Keeping it safe

- This repository and its run logs are public, so the logs show only counts. Names and findings go to the private
  repository, and the caretaker stops if that one is public.
- The scanners read a project's files but never run its code, and they never get the token.
- The first line of the status page warns you two weeks before the token ends.

## Work on it

```bash
./install-scanners.sh   # needs Go and uv
uv run pytest
uv run ruff check .
```

| File | What it does |
|---|---|
| `caretaker/__main__.py` | Finds what changed, scans it and saves the result |
| `caretaker/scanners.py` | Runs the scanners and reads their results |
| `caretaker/report.py` | Writes the status page |
| `caretaker/github.py` | Talks to GitHub |
