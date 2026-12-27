"""Urd's own checks and Skuld's build check. Nothing here uses the internet."""

import json
import subprocess
from datetime import date

import httpx
import pytest

from caretaker import checks, starts
from caretaker.scanners import ScanFailed


@pytest.fixture
def make(tmp_path):
    def make(files):
        for name, content in files.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        return tmp_path

    return make


def web(answers):
    def answer(request):
        found = next((a for part, a in answers.items() if part in str(request.url)), None)
        if found is None:
            return httpx.Response(404)
        return httpx.Response(200, json=found) if not isinstance(found, int) else httpx.Response(found)

    return httpx.Client(transport=httpx.MockTransport(answer))


def test_finds_unsafe_workflows(make):
    strangers = (
        "on: pull_request_target\npermissions: write-all\n"
        "steps:\n  - with: {ref: '${{ github.event.pull_request.head.sha }}'}\n"
    )
    folder = make(
        files={
            ".github/workflows/bad.yml": strangers,
            ".github/workflows/open.yml": "on: push\n",
            ".github/workflows/good.yml": "on: push\npermissions:\n  contents: read\n",
        }
    )
    found = {(f.where, f.severity) for f in checks.workflows(folder)}
    assert found == {
        (".github/workflows/bad.yml:1", "high"),
        (".github/workflows/bad.yml:2", "medium"),
        (".github/workflows/open.yml", "low"),
    }


def test_lists_missing_basics_once(make):
    [found] = checks.basics(make(files={"main.py": "", "README.md": ""}))
    assert found.title == "Missing: licence, .gitignore, tests"
    assert not checks.basics(make(files={"LICENSE": "", ".gitignore": "", "tests/test_a.py": ""}))


def test_says_nothing_about_a_project_without_code(make):
    assert not checks.basics(make(files={"notes.txt": ""}))


def test_finds_private_data_and_never_repeats_it(make):
    folder = make(
        files={
            "main.py": 'PHONE = "+919812073465"\nMAIL = "someone@gmail.com"\n',
            "fake.py": 'A = "9876543210"\nB = "9999999999"\nC = "me@example.com"\n',
            "photo.toml": 'link = "https://site.org/photo_(9812073465).jpg"\nid = 98120734651234\n',
            "tests/data.py": 'PHONE = "9812073465"\n',
            ".env": "KEY=1",
            "package.json": '{"packageManager": "pnpm@10.28.0", "owner": "owner@shop.local"}',
            "session.json": '{"last_greet_date": "today"}',
            "old/session.json": '{"token": "abc"}',
            "voice.db": "",
        }
    )
    found = checks.private_data(folder)
    assert {(f.where, f.severity) for f in found} == {
        ("main.py:1", "medium"),
        ("main.py:2", "low"),
        (".env", "high"),
        ("old/session.json", "high"),
        ("voice.db", "medium"),
    }
    assert not any("98120" in str(f) or "someone" in str(f) for f in found)


def test_finds_languages_without_support(make, monkeypatch):
    folder = make(
        files={
            "pom.xml": "<maven.compiler.source>1.8</maven.compiler.source>",
            "pyproject.toml": 'requires-python = ">=3.8"',
            "Dockerfile": "FROM node:24-slim\n",
        }
    )
    assert checks.languages(folder) == [
        ("java", "8", "pom.xml"),
        ("nodejs", "24", "Dockerfile"),
        ("python", "3.8", "pyproject.toml"),
    ]
    lists = {
        "python": [{"cycle": "3.8", "eol": "2024-10-07"}],
        "nodejs": [{"cycle": "24", "eol": "2999-04-30"}],
        "eclipse-temurin": [{"cycle": "8", "eol": False}],
    }
    [found] = checks.old_languages(folder, web(lists))
    assert found.title == "Python 3.8 gets no more security updates" and "2024-10-07" in found.advice
    with pytest.raises(ScanFailed):
        checks.old_languages(folder, web({}))


def test_support_ends_on_its_day():
    cycles = [{"cycle": "3.8", "eol": "2024-10-07"}, {"cycle": "2.7", "eol": True}]
    assert checks.ended(cycles, "3.8", date(2024, 10, 6)) is None
    assert checks.ended(cycles, "3.8", date(2024, 10, 7)) == "2024-10-07"
    assert checks.ended(cycles, "2.7", date(2024, 1, 1)) and not checks.ended(cycles, "9", date(2024, 1, 1))


def test_groups_libraries_that_are_a_main_version_behind(make):
    folder = make(
        files={
            "requirements.txt": "flask==2.0\nhttpx[http2]==0.27.0\nloose>=1\n",
            "package.json": json.dumps({"dependencies": {"react": "^18.1.0", "own": "workspace:*"}}),
        }
    )
    latest = {
        "pypi.org/pypi/flask": {"info": {"version": "3.1"}},
        "pypi.org/pypi/httpx": {"info": {"version": "0.28.1"}},
        "react": {"version": "20.0.0"},
    }
    found = checks.old_libraries(folder, web(latest))
    assert {(f.where, f.advice) for f in found} == {
        ("requirements.txt", "flask 2.0 (newest is 3.1)"),
        ("package.json", "react 18.1.0 (newest is 20.0.0)"),
    }


def test_finds_readme_commands_for_files_that_are_gone(make):
    text = "Run `python main.py` or:\n```bash\npython old/start.py --fast\n./run\n```\nEdit `notes.py`.\n"
    [found] = checks.readme(make(files={"README.md": text, "main.py": ""}))
    assert found.advice == "old/start.py"


def test_only_a_clear_not_found_is_a_broken_link(make):
    text = "[a](https://a.com/gone) [b](https://b.com/busy) [c](https://c.com/ok) http://localhost:80/x\n"
    folder = make(files={"README.md": text})
    [found] = checks.links(folder, web({"b.com": 403, "c.com": 200}))
    assert found.advice == "https://a.com/gone"


def test_groups_messy_code(make, monkeypatch):
    unused = [{"filename": "", "location": {"row": 1}}]

    def run(command, _):
        if command[0] == "ruff":
            return json.dumps([u | {"filename": f"{folder}/a.py"} for u in unused])
        return (
            f"{folder}/a.py:5: warning: big has 90 NLOC, 3 CCN, 9 token, 1 PARAM, 140 length, 0 ND\n"
            f"{folder}/a.py:200: warning: fine has 48 NLOC, 3 CCN, 9 token, 1 PARAM, 99 length, 0 ND\n"
            "Total duplicate rate: 31.20%\n"
        )

    folder = make(files={"a.py": "import os\n"})
    monkeypatch.setattr(checks, "run", run)
    assert [(f.title, f.advice) for f in checks.messy(folder)] == [
        ("1 unused import or variable", "a.py:1"),
        ("1 very long function", "a.py:5 (140 lines)"),
        (
            "About 31% of the code is copied from another place in the project",
            "Move shared code to one place",
        ),
    ]


def test_one_check_that_fails_does_not_stop_the_others(make, monkeypatch):
    def broken(_):
        raise ScanFailed("no")

    monkeypatch.setattr(checks, "messy", broken)
    found, unfinished = checks.everything(make(files={"a.py": ""}))
    assert unfinished == ["messy code"] and [f.kind for f in found] == ["basics"]


@pytest.mark.parametrize(
    ("results", "output", "expected"),
    [
        ([False, False, False], "ERROR: No matching distribution for old==1", "high"),
        ([True, False, False], "SyntaxError: bad\nerror here", "high"),
        ([True, True, True], "MISSING pygame", "medium"),
        ([True, True, True], "MISSING ", None),
        ([False, False, False], "fatal error: portaudio.h: No such file", "low"),
    ],
)
def test_reports_what_stops_a_project_and_not_what_this_computer_lacks(
    make, monkeypatch, results, output, expected
):
    folder = make(files={"game/main.py": ""})
    monkeypatch.setattr(starts.prove, "attempt", lambda *_: (results, output))
    found = starts.check(folder)
    assert [f.severity for f in found] == ([expected] if expected else [])
    assert all(f.where == "game" for f in found)


def test_finds_imports_that_are_missing(make):
    code = (
        "import json, nothere\nimport helper\ntry:\n    import maybe\nexcept ImportError:\n    maybe = None\n"
    )
    folder = make(files={"main.py": code, "helper.py": ""})
    done = subprocess.run(["python3", "-c", starts.IMPORTS], cwd=folder, capture_output=True, text=True)
    assert done.stdout.strip() == "MISSING nothere"


def test_says_when_it_does_not_know_how_to_build_a_project(make):
    [found] = starts.check(make(files={"Main.kt": ""}))
    assert found.severity == "low" and "could not try" in found.title
