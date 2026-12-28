# Repo Caretaker

An AI agent that watches all my GitHub projects day and night, finds problems, writes small fixes and proves that they
work. It merges only small, fully tested ones by itself. It runs on GitHub for free, so no computer has to stay on.

It checks each project for:

- libraries with known security flaws ([OSV-Scanner](https://github.com/google/osv-scanner))
- leaked keys and passwords, also in old commits ([Gitleaks](https://github.com/gitleaks/gitleaks))
- risky code ([Semgrep](https://github.com/semgrep/semgrep))
- tests that fail on GitHub
- projects that can't be installed or built any more, tried in the same locked area as the tests
- languages without security updates, and libraries that are a main version behind
- private data: phone numbers, email addresses, databases and saved logins, also in old commits. The report says
  where, never what
- GitHub workflows that may do too much
- small things: a missing README, licence, `.gitignore` or tests, README commands for files that are gone, broken
  links, unused, copied or very long code ([Ruff](https://github.com/astral-sh/ruff),
  [Lizard](https://github.com/terryyin/lizard))

About every 10 minutes it looks for new commits and new projects. Once a week it checks everything again, because
new flaws are found in old libraries. Everything it finds goes to a private repository.

## The report

- **The front page** is short: whether the agent runs, what waits for me, the last 7 days (at most 20 entries) and one
  line per project.
- **`projects/`** has a page for each project, with the serious problems on top and the small things folded together.
- **`history/`** has a file for each month, such as `history/2026-12.md`. Entries older than 7 days move there.

## The three Norns

The agent is three separate workflows, named after the Norns of Norse myth. Each has only the keys it needs.

They work at the same time. Each has her own queue in the private repository, takes the next item when she is free and
wakes the next Norn as soon as there is something for her. So a slow test or a used-up AI limit does not hold up the
others. When her queue is empty she rests: nothing runs and no AI is used.

| | Urd | Verdandi | Skuld |
|---|---|---|---|
| Job | Finds problems | Writes fixes | Tests, rejects, opens pull requests, merges, tries to build each project |
| Uses | OSV-Scanner, Gitleaks, Semgrep, Ruff, Lizard, plain code | Free AI models, library updates | The project's own tests |
| Never | changes code | opens a pull request | writes a fix or asks an AI |

1. **Libraries:** Verdandi moves a library with a known flaw to a safe version. This needs no AI. She knows
   `requirements.txt`, `pom.xml` and `uv.lock`.
2. **Code:** a free AI model reads the changed files, names real bugs and security holes, and writes a small change and
   a new test for each. She asks Groq first, then OpenRouter, then NVIDIA, and reads
   at most 15 files on each run. The rest waits in line. When every service is full, she tries again after 6 hours.
3. **Proof:** Skuld runs the new test on the old code, where it must fail, and on the new code, where it and all other
   tests must pass. A rejected fix goes back to Verdandi once, with the reason. After that it is thrown away.
   New tests are written for Python projects only, for now.
4. **Pull request:** it says what was wrong, what changed and what was tested. At most 3 are open per project.

Only the projects under `fix` in `settings.toml` get fixes.

## Taking out private data

For the projects under `clean` in `private.toml` in the private repository, Verdandi also suggests a pull request that
puts placeholders in the place of phone numbers and email addresses, and takes databases, saved logins and key files out of Git. It follows fixed
rules without AI, and it always waits for me. Old commits still hold the data, because the agent never rewrites history.

To show a project without its old commits, make a new, empty repository and run **Actions > Clean copy**. The agent puts
a cleaned copy there with a single new commit. The project itself does not change. It stops if the new repository is not
empty, or if the copy still holds a key or what looks like private data. Databases and recordings are never copied,
because no search can tell what was said in them. A folder `examples/<project>` can hold example data to show instead.
Projects under `leave` in the same file stay as they are, and the report does not mention their private data again.
No search finds everything, such as names and places in a text, so read the copy before you share it.

## What Skuld may merge without me

Only if `auto_merge` is on in `settings.toml`, and all of this is true:

- the project has tests, and they pass before and after the change
- a library stays on its main version (2.19 to 2.21 is fine, 12 to 13 is not)
- a code fix changes at most 5 lines in one file, plus one new test file
- the old code crashed in the new test, and not by an error it raises on purpose. When a fix only changes an answer, I decide which answer is right
- it touches nothing about logins, keys or permissions, and no existing test
- the checks on GitHub pass, and the project has not changed since she tested it
- fewer than 3 fixes were merged this way in the project in the last 7 days
- the project is not under `never_merge`

Everything else waits for me as a pull request. Each merge is listed on the status page and can be undone with
**Revert** on its pull request.

## Is it running?

The top of the status page shows it: 🔵 with what each Norn is working on, 🟢 when all of them rest, and
the last time it was awake. If that time is more than 3 hours old, it has stopped. **Actions** shows every run.

## Set it up

1. Make a **private** repository named `caretaker-reports`, with a README. The status page goes there.
2. Make a [fine-grained token](https://github.com/settings/personal-access-tokens/new) for **All repositories** with
   these permissions: **Contents** and **Pull requests** read and write, **Actions** read-only.
3. In this repository, open **Settings > Secrets and variables > Actions** and save the token as `CARETAKER_TOKEN`.
4. Make a free [Groq key](https://console.groq.com/keys) and a free [OpenRouter key](https://openrouter.ai/keys) and
   save them the same way as `GROQ_API_KEY` and `OPENROUTER_API_KEY`. One is enough. Without them there is no AI review.
   An [NVIDIA key](https://build.nvidia.com), saved as `NVIDIA_API_KEY`, is an optional extra backup.
5. Open **Settings > Environments > New environment**, name it `Urd-10-min-wake-up`, tick **Wait timer**, enter `10` and save.
   GitHub's own timer can be hours late. This makes the agent rest exactly 10 minutes between two looks, for free and
   without a computer that runs meanwhile.
6. Open **Actions > Urd > Run workflow** to start the first check. After that it runs by itself.

To leave out a project, add its name to `ignore` in `settings.toml`. Forks and archived projects are always left out.

## Keeping it safe

- This repository and its run logs are public, so the logs show only counts. Names and findings go to the private
  repository, and the caretaker stops if that one is public.
- A project's own code runs only to test a fix, as a separate user that has no rights and can't see any key.
- The code of private projects is never sent to an AI service.
- What the AI answers is not trusted: a change must fit the file exactly, and it can't change existing tests.
- The AI keys are only in Verdandi's job. Skuld, who can merge, never listens to an AI.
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

## Practice

The Norns practise on a real project with **Actions > Practice > Run workflow**. There are two kinds:

- **planted:** harmless problems from `practice/<project>.toml` are put into a copy of the project. Each has a hidden
  check, so it is known whether a fix really works. Skuld also gets good and bad fixes to judge. Each Norn gets a score.
- **real:** the project as it is, with its own problems.

What they make goes to the branches `norns-practice-planted` and `norns-practice-real` of that project. Each round
replaces the one before. Nothing opens a pull request and nothing is merged. The score is in the folder `practice` of the
private report repository. Unlike in the daily work, all three run in one job here.

## Work on it

```bash
./install-scanners.sh   # needs Go and uv
uv run pytest
uv run ruff check .
```

| File | What it does |
|---|---|
| `caretaker/practice.py` | Lets the Norns practise and scores them |
| `caretaker/urd.py` | Finds what changed and scans it |
| `caretaker/verdandi.py` | Writes fixes, with `ai.py`, `fixes.py` and `locks.py` |
| `caretaker/skuld.py` | Judges fixes, opens pull requests and merges, with `prove.py` |
| `caretaker/well.py` | What the Norns share, kept in the private repository |
| `caretaker/scanners.py` | Runs the scanners and reads their results |
| `caretaker/checks.py` | Urd's own checks |
| `caretaker/clean.py`, `clean_copy.py` | Take out private data, and make a clean copy |
| `caretaker/starts.py` | Tries whether a project can still be installed and built |
| `caretaker/report.py` | Writes the front page and the project pages |
| `caretaker/github.py` | Talks to GitHub |
