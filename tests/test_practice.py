import json
import subprocess
from pathlib import Path

import httpx
import pytest

from caretaker import practice, prove
from caretaker.ai import AI
from caretaker.fixes import Fix, around, import_name
from caretaker.scanners import Finding

PRICES = "def average(prices):\n    if not prices:\n        return 0\n    return sum(prices) / len(prices)\n"
GUARD = "    if not prices:\n        return 0\n"
TEST = "from prices import average\n\n\ndef test_average():\n    assert average([1, 3]) == 2\n"
CHECK = "from prices import average\n\n\ndef test_none():\n    assert average([]) == 0\n"
EXAM = {
    "leave_out": ["backend/tests/database/test_*.py"],
    "tests": "backend/requirements.txt",
    "clean": [],
    "read": [],
    "new": [{"file": "backend/shop.py", "text": "run(name, shell=True)\n"}],
    "problem": [
        {"what": "No prices", "file": "backend/prices.py", "find": GUARD, "replace": "", "check": CHECK},
        {"what": "Shell", "file": "backend/shop.py", "find": "run", "replace": "run", "urd": True},
    ],
    "handed": [],
}


@pytest.fixture
def project(tmp_path) -> Path:
    folder = tmp_path / "project"
    (folder / "backend" / "tests" / "database").mkdir(parents=True)
    (folder / "backend" / "requirements.txt").write_text("")
    (folder / "backend" / "prices.py").write_text(PRICES)
    (folder / "backend" / "conftest.py").write_text("")
    (folder / "backend" / "tests" / "test_prices.py").write_text(TEST)
    (folder / "backend" / "tests" / "database" / "test_db.py").write_text("def test_db(): assert False\n")
    for command in (["init", "-q", "-b", "main"], ["add", "-A"], [*practice.NAME, "commit", "-qm", "start"]):
        subprocess.run(["git", "-C", str(folder), *command], check=True)
    return folder


def test_proves_a_fix_in_a_folder_of_the_project(project):
    practice.plant(project, EXAM)
    (project / "backend" / "tests" / "database" / "test_db.py").unlink()
    fix = Fix("No prices", "It crashes.", "code", {"backend/prices.py": PRICES})
    fix.test = ("backend/tests/test_new.py", CHECK)
    proof = prove.prove(project, fix)
    assert proof.good and proof.full and proof.crash
    assert prove.tool_for(project, "backend/prices.py").new_test == "backend/tests/test_caretaker_{n}.py"


def test_an_error_the_code_raises_itself_is_no_crash(project):
    file = "backend/prices.py"
    (project / file).write_text("def average(prices):\n    raise ValueError\n    return 1 / 0\n")
    fix = Fix("x", "x", "code", {file: ""})
    assert not prove.crashed(project, "prices.py:2: ValueError", fix, "backend/")
    assert prove.crashed(project, "prices.py:3: ZeroDivisionError", fix, "backend/")


def test_tells_the_model_how_a_test_imports_the_file():
    assert import_name("packages/forge-agent/src/forge_agent/adb.py") == "forge_agent.adb"
    assert import_name("src/shop/__init__.py") == "shop"
    assert import_name("prices.py") == "prices"


def test_a_long_file_is_shown_around_what_was_found():
    text = "\n".join(f"line {n} " + "x" * 40 for n in range(1000))
    shown = around(text, [500])
    assert "line 499 " in shown and "line 2 " in shown and "line 700 " not in shown
    assert around("short", [1]) == "short"


def test_gives_each_norn_a_score_and_keeps_main_as_it_is(project, tmp_path, monkeypatch):
    saved, pushed = {}, []

    class Server:
        token = "t"

        def __init__(self, token):
            pass

        def get(self, path):
            return {"login": "me", "private": True}

        def write_file(self, name, path, text, message):
            saved[path] = text

    answer = {
        "problems": [
            {
                "title": "Crashes without prices",
                "why": "It divides by zero.",
                "edits": [{"find": "    return sum(", "replace": GUARD + "    return sum("}],
                "test": CHECK,
            }
        ]
    }

    def model(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "m"}]})
        asked = json.loads(request.content)["messages"][1]["content"]
        content = json.dumps(answer if asked.startswith("File: backend/prices.py") else {"problems": []})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    def clone(address, token, folder):
        subprocess.run(["git", "clone", "-q", str(project), str(folder)], check=True)

    def push(folder, token, branch):
        subprocess.run(
            ["git", "-C", str(folder), "push", "-q", "origin", f"HEAD:refs/heads/{branch}"], check=True
        )
        pushed.append(branch)

    exam = EXAM | {
        "handed": [
            {
                "what": "Bad",
                "file": "backend/prices.py",
                "answer": "reject",
                "edit": [{"find": "sum(prices)", "replace": "0"}],
                "test": [
                    "backend/tests/test_bad.py",
                    "from prices import average\n\n\ndef test_x():\n    assert average([1]) == 0\n",
                ],
            }
        ]
    }
    monkeypatch.setattr(practice.tomllib, "loads", lambda text: exam if text == "exam" else {"reports": "r"})
    (tmp_path / "practice").mkdir()
    (tmp_path / "practice" / "shop.toml").write_text("exam")
    (tmp_path / "settings.toml").write_text("")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CARETAKER_TOKEN", "t")
    monkeypatch.setenv("LOCAL_AI_URL", "http://ai/v1")
    monkeypatch.setattr(practice, "AI", lambda: AI(httpx.MockTransport(model)))
    monkeypatch.setattr(practice, "GitHub", Server)
    monkeypatch.setattr(practice, "clone", clone)
    monkeypatch.setattr(practice, "push", push)
    shell = Finding("code", "high", "backend/shop.py:1", "shell", "x")
    monkeypatch.setattr(practice.scanners, "scan", lambda folder: ([shell], []))
    monkeypatch.setattr(practice.checks, "everything", lambda folder: ([], []))

    before = practice.git(project, "rev-parse", "main")
    assert practice.main("shop", "planted") == 0
    text = saved["practice/shop-planted.md"]
    assert "| Urd | 1 of 1 (100%)" in text
    assert "| Verdandi | 1 of 1 (100%)" in text
    assert "| Skuld | 2 of 2 (100%)" in text
    assert "1 fixes, and the tests pass with all of them" in text
    assert pushed == ["norns-practice-planted"]
    assert practice.git(project, "rev-parse", "main") == before
    assert "return 0" in practice.git(project, "show", "norns-practice-planted:backend/prices.py")


def test_only_a_practice_branch_can_be_replaced(project):
    from caretaker.github import push

    with pytest.raises(ValueError):
        push(project, "t", "main")


def test_a_hash_that_protects_nothing_is_no_problem(tmp_path):
    from caretaker.scanners import read_code

    (tmp_path / "a.py").write_text("hashlib.sha1(x, usedforsecurity=False)\nhashlib.sha1(password)\n")
    hits = [
        {
            "path": str(tmp_path / "a.py"),
            "check_id": "x.insecure-hash-algorithm-sha1",
            "start": {"line": line},
            "extra": {"severity": "WARNING", "message": "m"},
        }
        for line in (1, 2)
    ]
    assert [f.where for f in read_code({"results": hits}, tmp_path)] == ["a.py:2"]
