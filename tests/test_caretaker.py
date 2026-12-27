import base64
import hashlib
import json
import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from caretaker import __main__ as app
from caretaker import checks, report, scanners, urd
from caretaker.github import GitHub

NOW = datetime(2026, 12, 27, 9, tzinfo=UTC)


def repository(number, name, **changes):
    return {
        "id": number,
        "name": name,
        "full_name": f"me/{name}",
        "clone_url": f"https://github.com/me/{name}.git",
        "default_branch": "main",
        "pushed_at": "2026-12-27T08:00:00Z",
        "fork": False,
        "archived": False,
        "size": 5,
        "private": False,
        **changes,
    }


def version(text):
    return hashlib.sha256(text.encode()).hexdigest()


class FakeGitHub:
    """Keeps files in memory and answers like GitHub."""

    def __init__(self, repositories, private=True):
        self.repositories, self.private, self.files, self.runs = repositories, private, {}, {}
        self.headers = {}

    def __call__(self, request):
        path = request.url.path
        if path == "/user/repos":
            page = int(request.url.params["page"])
            return self.answer(self.repositories[(page - 1) * 100 : page * 100])
        if path.endswith("/actions/runs"):
            ended = self.runs.get(path.split("/")[3])
            return self.answer({"workflow_runs": [{"conclusion": ended}] if ended else []})
        if "/contents/" in path:
            name = path.split("/contents/")[1]
            old = self.files.get(name)
            if request.method in ("PUT", "DELETE"):
                body = json.loads(request.content)
                if body.get("sha") != (version(old) if old is not None else None):
                    return httpx.Response(409)  # someone else saved in the meantime
                if request.method == "DELETE":
                    del self.files[name]
                else:
                    self.files[name] = base64.b64decode(body["content"]).decode()
                return self.answer({})
            if old is None:
                return httpx.Response(404)
            text = base64.b64encode(old.encode()).decode()
            return self.answer({"content": text, "encoding": "base64", "sha": version(old)})
        return self.answer({"private": self.private})

    def answer(self, body):
        return httpx.Response(200, json=body, headers=self.headers)


@pytest.fixture
def start(monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "me")
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)

    def start(fake, *arguments, found=(), unfinished=()):
        monkeypatch.setenv("CARETAKER_TOKEN", "secret-token")
        monkeypatch.setattr(app, "GitHub", lambda token: GitHub(token, httpx.MockTransport(fake)))
        monkeypatch.setattr(urd, "clone", lambda *_: None)
        monkeypatch.setattr(scanners, "scan", lambda _: (list(found), list(unfinished)))
        monkeypatch.setattr(checks, "everything", lambda _: ([], []))
        code = app.main(list(arguments))
        return code, capsys.readouterr().out

    return start


FLAW = scanners.Finding("library", "high", "pom.xml", "log4j 2.0 has a known flaw", "Fixed in 2.17.1")


def test_checks_new_projects_once_and_again_after_a_push(start):
    fake = FakeGitHub([repository(1, "alpha")])
    assert "1 to check" in start(fake, "urd", found=[FLAW])[1]
    assert "| [alpha](projects/alpha.md) | ⚠️ Needs you | 1 | 0 | 0 | None |" in fake.files["README.md"]
    assert "0 to check" in start(fake, "urd")[1]

    fake.repositories = [repository(1, "alpha", pushed_at="2026-12-27T09:00:00Z"), repository(2, "beta")]
    assert "2 to check" in start(fake, "urd")[1]
    assert "| [alpha](projects/alpha.md) | ✅ OK |" in fake.files["README.md"]
    assert "| [beta](projects/beta.md) | ✅ OK |" in fake.files["README.md"]


def test_leaves_out_forks_archived_empty_and_its_own_reports(start):
    fake = FakeGitHub(
        [
            repository(1, "a-fork", fork=True),
            repository(2, "old", archived=True),
            repository(3, "empty", size=0),
            repository(4, "caretaker-reports"),
        ]
    )
    assert "1 projects, 0 to check" in start(fake, "urd")[1]


def test_shows_how_far_a_scan_is_and_that_it_is_online(start):
    fake = FakeGitHub([repository(1, "alpha"), repository(2, "beta")])
    pages = []
    write = GitHub.write_file

    def watch(self, name, path, text, *rest):
        pages.append(text if path == "README.md" else "")
        write(self, name, path, text, *rest)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(GitHub, "write_file", watch)
        start(fake, "urd")
    assert any("Urd is working" in page and "🔵 alpha (1 of 2)" in page for page in pages)
    assert any("🔵 beta (2 of 2)" in page and "projects/alpha.md" in page for page in pages)
    assert "Online, all Norns are resting" in fake.files["README.md"]
    assert fake.files["README.md"].count("😴 Resting") == 3


def test_gives_a_sign_of_life_once_an_hour(start):
    fake = FakeGitHub([repository(1, "alpha")])
    start(fake, "urd")
    before = fake.files["README.md"]
    start(fake, "look")
    assert fake.files["README.md"] == before
    fake.files["README.md"] = "<!-- seen 2026-01-01T00:00:00+00:00 -->\n"
    start(fake, "look")
    assert "| [alpha](projects/alpha.md) |" in fake.files["README.md"]


def test_shows_the_time_in_my_time_zone():
    page = report.page({"projects": {}, "norns": {}}, [], NOW, None, "Asia/Kolkata")
    assert "27 December, 14:30" in page


def test_forgets_a_deleted_project(start):
    fake = FakeGitHub([repository(1, "alpha")])
    start(fake, "urd")
    fake.repositories = []
    start(fake, "urd")
    assert "alpha" not in fake.files["README.md"]


def test_notices_tests_that_fail_without_a_push(start, tmp_path, monkeypatch):
    fake = FakeGitHub([repository(1, "alpha")])
    start(fake, "urd")
    fake.runs["alpha"] = "failure"
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out"))
    start(fake, "look")
    assert (tmp_path / "out").read_text().splitlines()[-1] == "urd=1"
    start(fake, "urd")
    assert "| [alpha](projects/alpha.md) | ❌ Tests fail |" in fake.files["README.md"]


def test_an_unfinished_scan_is_never_shown_as_ok_and_is_tried_three_times(start):
    fake = FakeGitHub([repository(1, "alpha")])
    for _ in range(3):
        assert "1 to check" in start(fake, "urd", unfinished=["libraries"])[1]
        assert "❔ Not fully checked" in fake.files["README.md"]
    assert "0 to check" in start(fake, "urd", unfinished=["libraries"])[1]


def test_the_public_log_names_no_project_and_shows_no_finding(start):
    fake = FakeGitHub([repository(1, "hidden-name")])
    log = start(fake, "urd", found=[FLAW])[1]
    assert "hidden-name" not in log and "log4j" not in log and "secret-token" not in log


def test_refuses_to_write_findings_in_a_public_repository(start):
    fake = FakeGitHub([repository(1, "alpha")], private=False)
    code, log = start(fake, "urd", found=[FLAW])
    assert code == 1 and "public" in log and not fake.files


def test_warns_two_weeks_before_the_token_ends(start):
    fake = FakeGitHub([])
    fake.headers = {"github-authentication-token-expiration": "2027-01-05 08:00:00 UTC"}
    github = GitHub("t", httpx.MockTransport(fake))
    github.my_repositories()
    assert "ends on 05 January 2027" in report.page(
        {"projects": {}, "norns": {}}, [], NOW, github.token_expires
    )
    later = datetime(2027, 3, 1, tzinfo=UTC)
    assert "token" not in report.page({"projects": {}, "norns": {}}, [], NOW, later)


def test_reads_library_flaws(tmp_path):
    flaw = {
        "id": "GHSA-1",
        "affected": [
            {
                "package": {"name": "pillow"},
                "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "13.1.0"}]}],
            }
        ],
    }
    package = {
        "package": {"name": "pillow", "version": "13.0.0"},
        "groups": [{"ids": ["GHSA-1"], "max_severity": "5.7"}],
        "vulnerabilities": [flaw],
    }
    results = {"results": [{"source": {"path": str(tmp_path / "uv.lock")}, "packages": [package]}]}
    [found] = scanners.read_libraries(results, tmp_path)
    assert (found.severity, found.where, found.advice) == ("medium", "uv.lock", "Fixed in 13.1.0")
    flaw["affected"] = []
    assert scanners.read_libraries(results, tmp_path)[0].advice == "No fixed version is out yet"


def test_reads_risky_code_and_skips_unsure_results(tmp_path):
    def result(confidence):
        return {
            "check_id": "python.lang.eval-detected",
            "path": str(tmp_path / "app.py"),
            "start": {"line": 3},
            "extra": {
                "message": "Do not\n use eval",
                "severity": "ERROR",
                "metadata": {"confidence": confidence},
            },
        }

    [found] = scanners.read_code({"results": [result("HIGH"), result("LOW")]}, tmp_path)
    assert (found.severity, found.where, found.title) == ("high", "app.py:3", "eval detected")


def test_a_scanner_that_breaks_is_reported(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert scanners.scan(tmp_path) == ([], ["libraries", "keys", "code"])


@pytest.mark.skipif(not shutil.which("gitleaks"), reason="gitleaks is not installed")
def test_finds_a_key_in_the_code_and_in_old_commits_without_showing_it(tmp_path):
    def git(*arguments):
        who = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(["git", *who, *arguments], cwd=tmp_path, check=True, capture_output=True)

    # Put together here, so that this file does not look like a leaked key itself.
    key = "ghp_" + "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3zA5"
    git("init", "-q")
    Path(tmp_path, "tests").mkdir()
    for name in ("old.py", "new.py", "tests/test_login.py"):
        Path(tmp_path, name).write_text(f'token = "{key}"\n')
    git("add", "-A")
    git("commit", "-qm", "one")
    Path(tmp_path, "old.py").write_text("token = None\n")
    git("commit", "-qam", "two")

    found = scanners.keys(tmp_path)
    assert [(f.severity, f.where) for f in found] == [
        ("high", "new.py:1"),
        ("low", "tests/test_login.py:1"),
        ("medium", "old.py"),
    ]
    assert key not in repr(found)


@pytest.mark.skipif(not os.environ.get("REAL_SCANNERS"), reason="needs the scanners and the internet")
def test_the_real_scanners_find_planted_problems(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    Path(tmp_path, "requirements.txt").write_text("pyyaml==5.3\n")
    Path(tmp_path, "app.py").write_text(
        "import subprocess\nimport sys\n\nsubprocess.run('ls ' + sys.argv[1], shell=True)\n"
    )
    found, unfinished = scanners.scan(tmp_path)
    assert unfinished == []
    assert any(
        f.kind == "library" and "pyyaml 5.3" in f.title.lower() and "Fixed in" in f.advice for f in found
    )
    assert any(f.kind == "code" and f.where.startswith("app.py:") for f in found)


def test_makes_one_row_for_each_library_and_repeated_problem():
    def flaw(kind, severity, where, title, advice="Fixed in 2"):
        return {"kind": kind, "severity": severity, "where": where, "title": title, "advice": advice}

    rows = report.grouped(
        [
            flaw("library", "medium", "uv.lock", "a 1 has a known flaw (X)", "No fixed version is out yet"),
            flaw("library", "high", "uv.lock", "a 1 has a known flaw (Y)"),
            flaw("code", "medium", "ci.yml:9", "old tag"),
            flaw("code", "medium", "ci.yml:10", "old tag"),
        ]
    )
    assert [(r["severity"], r["where"], r["title"]) for r in rows] == [
        ("high", "uv.lock", "a 1 has 2 known flaws"),
        ("medium", "ci.yml, lines 9, 10", "old tag"),
    ]
    assert "1 not fixed yet" in rows[0]["advice"]


def test_leaves_out_built_copies_but_not_keys_in_them(monkeypatch, tmp_path):
    copy = "target/classes/pom.xml"
    monkeypatch.setattr(scanners, "libraries", lambda _: [scanners.Finding("library", "high", copy, "a", "")])
    monkeypatch.setattr(scanners, "keys", lambda _: [scanners.Finding("key", "high", copy, "b", "")])
    monkeypatch.setattr(scanners, "code", lambda _: [])
    assert [f.title for f in scanners.scan(tmp_path)[0]] == ["b"]


def test_saves_again_when_github_still_knows_an_older_version(monkeypatch):
    monkeypatch.setattr("caretaker.github.time.sleep", lambda _: None)
    fake, refused = FakeGitHub([]), []

    def answer(request):
        if request.method == "PUT" and len(refused) < 2:
            refused.append(request)
            return httpx.Response(409)
        return fake(request)

    GitHub("t", httpx.MockTransport(answer)).write_file("me/reports", "state.json", "{}", "Save")
    assert fake.files["state.json"] == "{}"


def test_gives_up_when_github_keeps_refusing(monkeypatch):
    monkeypatch.setattr("caretaker.github.time.sleep", lambda _: None)

    def answer(request):
        return httpx.Response(409 if request.method == "PUT" else 404)

    with pytest.raises(httpx.HTTPStatusError):
        GitHub("t", httpx.MockTransport(answer)).write_file("me/reports", "state.json", "{}", "Save")


def test_each_project_has_its_own_page_that_goes_with_it(start):
    fake = FakeGitHub([repository(1, "alpha"), repository(2, "beta")])
    start(fake, "urd", found=[FLAW])
    assert "log4j 2.0" in fake.files["projects/alpha.md"] and "log4j" not in fake.files["README.md"]
    assert "**alpha**, 1 new serious problem found" in fake.files["README.md"]

    fake.repositories = [repository(1, "gamma", pushed_at="2026-12-27T09:00:00Z")]
    start(fake, "urd")
    assert {n for n in fake.files if n.startswith("projects/")} == {"projects/gamma.md"}
    assert "**gamma**, 1 serious problem solved" in fake.files["README.md"]


def test_older_entries_move_to_the_file_of_their_month(start):
    fake = FakeGitHub([repository(1, "alpha")])
    start(fake, "urd")
    state = json.loads(fake.files["state.json"])
    now = datetime.now(UTC)
    old = {"when": "2026-10-31T20:00:00+00:00", "project": "alpha", "text": "old news"}
    state["log"] = [old, {"when": now.isoformat(), "project": "alpha", "text": "fresh news"}]
    fake.files["state.json"] = json.dumps(state)
    fake.files["README.md"] = "written long ago"
    start(fake, "look")  # nothing changed, only the hourly sign of life
    assert "01 November, 01:30: **alpha**, old news" in fake.files["history/2026-11.md"]
    page = fake.files["README.md"]
    assert "fresh news" in page and "old news" not in page
    assert "[November 2026](history/2026-11.md)" in page

    fake.files["state.json"] = json.dumps(state)  # as if the run was cut off before it saved
    start(fake, "urd")
    assert fake.files["history/2026-11.md"].count("old news") == 1


def test_checks_everything_again_after_a_week(start):
    fake = FakeGitHub([repository(1, "alpha")])
    start(fake, "urd")
    assert "0 to check" in start(fake, "urd")[1]
    state = json.loads(fake.files["state.json"])
    state["all_checked"] = (datetime.now(UTC) - timedelta(days=8)).isoformat()
    fake.files["state.json"] = json.dumps(state)
    assert "1 to check" in start(fake, "look")[1]
    assert "1 to check" in start(fake, "urd")[1]
    assert "0 to check" in start(fake, "urd")[1]


def test_does_not_mention_private_data_that_the_owner_leaves(start):
    fake = FakeGitHub([repository(1, "alpha"), repository(2, "beta")])
    fake.files["private.toml"] = 'leave = ["alpha"]'
    start(
        fake, "urd", found=[scanners.Finding("private", "medium", "a.py:1", "Looks like a phone number", "")]
    )
    assert "phone" not in fake.files["projects/alpha.md"] and "phone" in fake.files["projects/beta.md"]
