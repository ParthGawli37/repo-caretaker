# Repo Caretaker

An AI agent that watches all my GitHub projects day and night, finds problems, writes small fixes and proves that they
work. I get a pull request and decide. It runs on GitHub for free, so no computer has to stay on.

It checks each project for:

- libraries with known security flaws ([OSV-Scanner](https://github.com/google/osv-scanner))
- leaked keys and passwords, also in old commits ([Gitleaks](https://github.com/gitleaks/gitleaks))
- risky code ([Semgrep](https://github.com/semgrep/semgrep))
- tests that fail on GitHub

About every 10 minutes it looks for new commits and new projects. Every Monday it checks everything again, because new
flaws are found in old libraries. Everything it finds goes on a private status page.

## Is it running?

The top of the status page shows it: 🔵 with a progress bar while it scans, 🟢 when it is online and waiting, and the
last time it was awake. If that time is more than 3 hours old, it has stopped. **Actions > Watch** shows every run.

## How it fixes a problem

1. **Libraries:** it moves a library with a known flaw to the nearest safe version, or to the newest
   one if that breaks a Python project. This needs no AI. It knows
   `requirements.txt`, `pom.xml` and `uv.lock`.
2. **Code:** a free AI model reads the changed files, names real bugs and security holes, and writes a small change
   and a new test for each. It tries Groq first, then OpenRouter, then NVIDIA. It reads at most 10 files of a project per check.
3. **Proof:** the new test must fail on the old code and pass on the new code, and all other tests must still pass.
   A fix that fails goes back to the AI once, with the test output. A fix without proof is thrown away. New tests are written for Python projects only, for now.
4. **Pull request:** it says what was wrong, what changed and what was tested. At most 3 are open per project.

It never merges and never changes `main`. Only the projects under `fix` in `settings.toml` get fixes.

## Set it up

1. Make a **private** repository named `caretaker-reports`, with a README. The status page goes there.
2. Make a [fine-grained token](https://github.com/settings/personal-access-tokens/new) for **All repositories** with
   these permissions: **Contents** and **Pull requests** read and write, **Actions** read-only.
3. In this repository, open **Settings > Secrets and variables > Actions** and save the token as `CARETAKER_TOKEN`.
4. Make a free [Groq key](https://console.groq.com/keys) and a free [OpenRouter key](https://openrouter.ai/keys) and
   save them the same way as `GROQ_API_KEY` and `OPENROUTER_API_KEY`. One is enough. Without them there is no AI review.
   An [NVIDIA key](https://build.nvidia.com), saved as `NVIDIA_API_KEY`, is an optional extra backup.
5. Open **Actions > Watch > Run workflow** to start the first check. After that it runs by itself.

To leave out a project, add its name to `ignore` in `settings.toml`. Forks and archived projects are always left out.

## Keeping it safe

- This repository and its run logs are public, so the logs show only counts. Names and findings go to the private
  repository, and the caretaker stops if that one is public.
- A project's own code runs only to test a fix, as a separate user that has no rights and can't see any key.
- The code of private projects is never sent to an AI service.
- What the AI answers is not trusted: a change must fit the file exactly, and it can't change existing tests.
- The first line of the status page warns you two weeks before the token ends.

## Try it

Open **Actions > Try it on the sample > Run workflow**. It shows each fix it makes and changes nothing.

Or try it on your computer:

This tries a folder, changes nothing in it, and writes the fixes to `results`. The sample is a tiny shop with five
planted problems.

```bash
export GROQ_API_KEY=...   # or LOCAL_AI_URL=http://127.0.0.1:11434/v1 for a model on this computer
uv run python -m caretaker.try_folder sample results
```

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
| `caretaker/ai.py` | Asks a free AI model, and the next one if the first is full |
| `caretaker/fixes.py` | Turns problems into small changes |
| `caretaker/locks.py` | Updates the libraries in `uv.lock` |
| `caretaker/prove.py` | Runs the tests before and after a change |
| `caretaker/work.py` | Puts these steps together and opens pull requests |
| `caretaker/report.py` | Writes the status page |
| `caretaker/github.py` | Talks to GitHub |
