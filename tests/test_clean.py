"""Taking private data out: from the current files, and in a clean copy without old commits."""

import os
import subprocess

import httpx
import pytest

from caretaker import checks, clean, clean_copy, prove
from caretaker import github as github_module
from caretaker.github import GitHub

PHONE, MAIL = "+919812073465", "someone@gmail.com"


def git(folder, *arguments):
    who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    done = subprocess.run(
        ["git", "-C", str(folder), *who, *arguments], check=True, capture_output=True, text=True
    )
    return done.stdout


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "me" / "app.git"
    folder.mkdir(parents=True)
    git(folder, "init", "-q", "-b", "main")
    (folder / "old.txt").write_text(f"call {PHONE}\n")
    (folder / "old.db").write_text("x")
    (folder / "target").mkdir()
    (folder / "target/crash.dump").write_text("x")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "First")
    (folder / "old.txt").write_text("call me\n")
    (folder / "old.db").unlink()
    (folder / "target/crash.dump").unlink()
    (folder / "main.py").write_text(
        f'OWNER = "{PHONE}"\r\nMAIL = "{MAIL}"\nLINK = "https://a.org/9812073465"\n'
    )
    (folder / "voice.db").write_text("my mail is someone at the rate gmail")
    (folder / "voice.example.db").write_text("open the calculator")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "Second")
    return folder


def test_finds_private_data_in_old_commits(project):
    found = {(f.title, f.severity) for f in checks.old_private_data(project)}
    assert found == {
        ("Old commits hold what looks like a phone number", "medium"),
        ("Old commits hold what looks like a private file", "medium"),
    }
    assert "98120" not in str(checks.old_private_data(project))


def test_takes_private_data_out_of_the_current_files(project):
    fix = clean.fix(project)
    assert fix.files == {
        "main.py": 'OWNER = "+919999999999"\r\nMAIL = "you@example.com"\nLINK = "https://a.org/9812073465"\n',
        "voice.db": None,
        ".gitignore": "# Private files, kept only on my computer\n/voice.db\n",
    }
    assert "1 private file" in fix.title and "Old commits still hold the data" in fix.why
    assert "98120" not in str(fix.as_dict()).replace("9812073465", "", 1) and MAIL not in str(fix.as_dict())


def test_has_nothing_to_do_after_its_own_change(project):
    for name, content in clean.fix(project).files.items():
        if content is None:
            git(project, "rm", "-q", name)
        else:
            (project / name).write_text(content, newline="")
    git(project, "add", "-A")
    assert clean.fix(project) is None and checks.private_data(project) == []


def test_a_change_can_delete_a_file(project):
    [gone], _ = prove.attempt(project, {"voice.db": None}, ["test ! -e voice.db"])
    assert gone and (project / "voice.db").exists()


@pytest.fixture
def copy(tmp_path, project, monkeypatch):
    target = tmp_path / "me" / "show.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(target)], check=True)
    monkeypatch.setattr(clean_copy.scanners, "keys", lambda _: [])
    monkeypatch.setattr(clean_copy, "EXAMPLES", tmp_path / "examples")

    def local(_):
        return os.environ | {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{tmp_path}/.insteadOf",
            "GIT_CONFIG_VALUE_0": "https://github.com/",
        }

    monkeypatch.setattr(github_module, "with_token", local)
    monkeypatch.setattr(clean_copy, "with_token", local)

    def make(status=409):
        def answer(request):
            if request.url.path.endswith("/commits"):
                return httpx.Response(status, json=[])
            return httpx.Response(200, json={"id": 7, "login": "me"})

        return clean_copy.make(GitHub("t", httpx.MockTransport(answer)), "me", "app", "show")

    return make, target


def test_makes_a_clean_copy_without_old_commits(copy, project, tmp_path):
    make, target = copy
    (tmp_path / "examples/app").mkdir(parents=True)
    (tmp_path / "examples/app/README.md").write_text("Try it\n")
    (project / "tests").mkdir()
    (project / "tests/test_a.py").write_text(f'A = "{PHONE}"\n')
    (project / "call.mp3").write_text("hello")
    git(project, "add", "-A")
    git(project, "commit", "-qm", "Third")
    before = git(project, "log")
    make()
    assert git(target, "log", "--format=%an %ae").splitlines() == ["me 7+me@users.noreply.github.com"]
    names = git(target, "ls-tree", "-r", "--name-only", "main").splitlines()
    assert set(names) == {
        ".gitignore",
        "README.md",
        "main.py",
        "old.txt",
        "tests/test_a.py",
        "voice.example.db",
    }
    assert "98120" not in git(target, "log", "-p").replace("a.org/9812073465", "")
    assert git(project, "log") == before


@pytest.mark.parametrize(("status", "words"), [(200, "not empty"), (404, "not found")])
def test_touches_only_an_empty_repository(copy, status, words):
    make, target = copy
    with pytest.raises(clean_copy.Stopped, match=words):
        make(status)
    assert git(target, "branch") == ""


def test_sends_nothing_when_the_copy_still_holds_a_key(copy, monkeypatch):
    make, target = copy
    monkeypatch.setattr(clean_copy.scanners, "keys", lambda _: ["a key"])
    with pytest.raises(clean_copy.Stopped, match="key"):
        make()
    assert git(target, "branch") == ""
