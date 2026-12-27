"""The three Norns together, with a made-up GitHub and a real Git project."""

import json
import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from test_caretaker import FakeGitHub, repository
from test_fixes import EDIT, GOOD_TEST, says, service

from caretaker import fixes, skuld, urd, verdandi
from caretaker import report as report_page
from caretaker.ai import AI
from caretaker.github import GitHub, head
from caretaker.prove import Proof
from caretaker.well import Well

SAMPLE = Path(__file__).parent.parent / "sample"
SETTINGS = {
    "ignore": [],
    "fix": ["shop"],
    "reports": "caretaker-reports",
    "time_zone": "Asia/Kolkata",
    "skip": {},
    "auto_merge": True,
    "never_merge": ["portfolio"],
}


class World(FakeGitHub):
    """Adds branches, pull requests and checks to the made-up GitHub."""

    def __init__(self, project: Path):
        super().__init__([repository(1, "shop", clone_url=str(project))])
        self.project, self.pulls, self.branches, self.checks, self.merged = project, [], {}, [], []

    def __call__(self, request):
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else {}
        if path.startswith("/repos/me/shop/"):
            rest = path.removeprefix("/repos/me/shop/")
            if rest == "pulls" and method == "POST":
                pull = {
                    "number": len(self.pulls) + 1,
                    "html_url": f"https://github.com/me/shop/pull/{len(self.pulls) + 1}",
                    "state": "open",
                    "merged": False,
                    "created_at": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
                    "head": {"ref": body["head"], "sha": body["head"]},
                    "body": body["body"],
                }
                self.pulls.append(pull)
                return self.answer(pull)
            if rest == "pulls":
                wanted = request.url.params.get("head", "").removeprefix("me:")
                state = request.url.params["state"]
                found = [p for p in self.pulls if state in ("all", p["state"])]
                return self.answer([p for p in found if not wanted or p["head"]["ref"] == wanted])
            if rest.endswith("/merge"):
                pull = self.pulls[int(rest.split("/")[1]) - 1]
                assert body == {"sha": pull["head"]["sha"], "merge_method": "squash"}
                pull.update(state="closed", merged=True)
                self.merged.append(pull["number"])
                return self.answer({})
            if rest.endswith("/files"):
                pull = self.pulls[int(rest.split("/")[1]) - 1]
                return self.answer([{"filename": n} for n in self.branches[pull["head"]["ref"]]])
            if rest.startswith("pulls/"):
                return self.answer(self.pulls[int(rest.split("/")[1]) - 1])
            if rest == "git/refs":
                self.branches[body["ref"].removeprefix("refs/heads/")] = {}
                return self.answer({})
            if rest.startswith("git/ref/heads/"):
                return self.answer({"object": {"sha": head(self.project)}})
            if rest == "actions/runs" and "head_sha" in request.url.params:
                return self.answer({"workflow_runs": self.checks})
            if rest.startswith("contents/"):
                name = body.get("branch") or request.url.params.get("ref")
                shop, self.files = self.files, self.branches[name]
                try:
                    return super().__call__(request)
                finally:
                    self.files = shop
        return super().__call__(request)


def commit(project: Path, text: str) -> None:
    subprocess.run(["git", "-C", str(project), "add", "-A"], check=True)
    who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "-C", str(project), *who, "commit", "-qm", text], check=True)


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "shop"
    shutil.copytree(SAMPLE, folder, ignore=shutil.ignore_patterns("requirements.txt", "settings.py", "tests"))
    (folder / "tests").mkdir()
    (folder / "tests/test_shop.py").write_text(
        "import prices\n\n\ndef test_it():\n    assert prices.with_tax(100) == 118\n"
    )
    subprocess.run(["git", "init", "-q", "-b", "main", str(folder)], check=True)
    commit(folder, "Start")
    return folder


@pytest.fixture
def world(project, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "me")
    monkeypatch.setattr("caretaker.scanners.scan", lambda _: ([], []))
    monkeypatch.setattr("caretaker.checks.everything", lambda _: ([], []))
    monkeypatch.setattr("caretaker.starts.check", lambda _: [])
    return World(project)


def found(test=GOOD_TEST, edit=EDIT):
    return {"title": "No prices", "why": "It crashes.", "edits": [edit], "test": test}


def run(world, *norns, answers=(), settings=None):
    """Wake some Norns one after the other. Each reads the Well again, as on GitHub."""
    replies = iter([json.dumps({"problems": [a] if a else []}) for a in answers])
    asked = []

    def answer(request):
        question = json.loads(request.content)["messages"][1]["content"]
        if "File: prices.py" not in question:
            return says('{"problems": []}')(request)
        asked.append(question)
        return says(next(replies))(request)

    for norn in norns:
        github = GitHub("t", httpx.MockTransport(world))
        well = Well(github, SETTINGS | (settings or {}))
        if norn == "urd":
            urd.work(github, well, everything=False, only_look=False)
        elif norn == "verdandi":
            os.environ["GROQ_API_KEY"] = "one"  # taken out again by AI()
            verdandi.work(github, well, AI(service({"api.groq.com": answer}, [])))
        else:
            skuld.work(github, well)
    return json.loads(world.files["fixes.json"]), asked


def test_a_small_fix_goes_from_urd_to_a_merge(world):
    [record], _ = run(world, "urd", "verdandi", "skuld", answers=[found()])
    assert record["status"] == "waiting" and "**shop**, [No prices]" in world.files["README.md"]
    assert list(world.branches["caretaker/no-prices"]) == ["prices.py", "tests/test_caretaker_prices_1.py"]

    world.checks = [{"status": "in_progress", "conclusion": None}]
    assert run(world, "skuld")[0][0]["status"] == "waiting" and not world.merged
    world.checks = [{"status": "completed", "conclusion": "success"}]
    [record], _ = run(world, "skuld")
    assert record["status"] == "merged" and world.merged == [1] and record["fix"]["files"] == {}
    page = world.files["README.md"]
    assert "Skuld merged it" in page and "Revert" in page and "| Skuld |" in page


def test_a_rejected_fix_goes_back_to_verdandi_once(world):
    wrong = found(GOOD_TEST.replace("== 0", "== 5"))
    [record], _ = run(world, "urd", "verdandi", "skuld", answers=[wrong])
    assert record["status"] == "back" and not world.pulls
    [record], asked = run(world, "verdandi", "skuld", answers=[wrong])
    assert "assert 0 == 5" in asked[0]
    assert record["status"] == "thrown" and not world.pulls
    assert "tried and thrown away" in world.files["README.md"]


@pytest.mark.parametrize("settings", [{"auto_merge": False}, {"never_merge": ["shop"]}])
def test_never_merges_where_it_is_switched_off(world, settings):
    [record], _ = run(world, "urd", "verdandi", "skuld", "skuld", answers=[found()], settings=settings)
    assert record["status"] == "yours" and not world.merged
    assert "This waits for you" in world.pulls[0]["body"]
    world.pulls[0].update(state="closed")
    assert run(world, "skuld")[0][0]["status"] == "closed"


def test_does_not_merge_when_a_check_fails_or_the_pull_request_changed(world):
    run(world, "urd", "verdandi", "skuld", answers=[found()])
    world.checks = [{"status": "completed", "conclusion": "failure"}]
    assert run(world, "skuld")[0][0]["status"] == "yours" and not world.merged


def test_does_not_merge_a_pull_request_that_someone_changed(world):
    run(world, "urd", "verdandi", "skuld", answers=[found()])
    world.checks = [{"status": "completed", "conclusion": "success"}]
    world.branches["caretaker/no-prices"]["prices.py"] = "print('something else')\n"
    [record], _ = run(world, "skuld")
    assert record["status"] == "yours" and "changed" in record["reason"] and not world.merged


def test_tests_again_when_the_project_changed(world, project):
    run(world, "urd", "verdandi", "skuld", answers=[found()])
    world.checks = [{"status": "completed", "conclusion": "success"}]
    (project / "new.txt").write_text("hello")
    commit(project, "Something else")
    [record], _ = run(world, "skuld")
    assert record["status"] == "waiting" and record["commit"] == head(project) and not world.merged
    assert run(world, "skuld")[0][0]["status"] == "merged" and len(world.pulls) == 1


def test_reads_a_big_project_a_few_files_at_a_time(world, monkeypatch):
    monkeypatch.setattr(verdandi, "MAX_FILES", 1)
    run(world, "urd", "verdandi")
    project = json.loads(world.files["state.json"])["projects"]["1"]
    assert project["unread"] == ["prices.py"] and project["for_verdandi"]
    assert "1 file still to read" in world.files["README.md"]
    records, asked = run(world, "verdandi", answers=[found()])
    project = json.loads(world.files["state.json"])["projects"]["1"]
    assert len(asked) == 1 and len(records) == 1 and project["unread"] == [] and not project["for_verdandi"]


def test_waits_and_forgets_nothing_when_every_ai_service_is_full(world):
    run(world, "urd")
    github = GitHub("t", httpx.MockTransport(world))
    well = Well(github, SETTINGS)
    os.environ["GROQ_API_KEY"] = "one"
    verdandi.work(github, well, AI(service({"api.groq.com": lambda _: httpx.Response(429)}, [])))
    [project] = json.loads(world.files["state.json"])["projects"].values()
    assert project["unread"] == ["orders.py", "prices.py"] and project["for_verdandi"]
    assert Well(github, SETTINGS).for_verdandi() == 0


def test_never_shows_private_code_to_an_ai(world):
    world.repositories[0]["private"] = True
    records, asked = run(world, "urd", "verdandi", answers=[found()])
    assert records == [] and asked == []


def test_stops_merging_after_three_in_a_week(world):
    run(world, "urd", "verdandi", answers=[found()])
    records = json.loads(world.files["fixes.json"])
    now = datetime.now(UTC).isoformat()
    old = [records[0] | {"status": "merged", "when": now} for _ in range(3)]
    world.files["fixes.json"] = json.dumps(old + records)
    records, _ = run(world, "skuld")
    assert records[-1]["status"] == "yours" and "already merged" in records[-1]["reason"]


GOOD = Proof(True, "Tested.", True)


@pytest.mark.parametrize(
    ("old", "new", "asks"),
    [
        ("2.19.0", "2.21.7", False),
        ("12.3.0", "13.0.0", True),
        ("0.4.1", "0.5.0", True),
        ("0.4.1", "0.4.2", False),
    ],
)
def test_asks_before_a_library_moves_to_a_new_main_version(tmp_path, old, new, asks):
    fix = fixes.Fix("t", "w", "library", {"pom.xml": "x"}, steps=[("a", old, new)])
    assert bool(skuld.why_ask(tmp_path, fix, GOOD)) is asks


@pytest.mark.parametrize(
    ("name", "old", "new", "word"),
    [
        ("a.py", "x = 1\n", "x = 2\n", None),
        ("a.py", "x\n" * 9, "y\n" * 9, "lines"),
        ("login.py", "x = 1\n", "x = 2\n", "logins"),
        ("a.py", "x = 1\n", "check_password(x)\n", "logins"),
    ],
)
def test_asks_before_a_big_or_sensitive_change(tmp_path, name, old, new, word):
    (tmp_path / name).write_text(old)
    fix = fixes.Fix("t", "w", "code", {name: new}, ("test_a.py", "x"))
    ask = skuld.why_ask(tmp_path, fix, GOOD)
    assert ask is None if word is None else word in ask
    assert "not fully tested" in skuld.why_ask(tmp_path, fix, Proof(True, "Builds."))


def test_pull_request_text_mentions_nobody():
    fix = fixes.Fix("t", "Ask @someone at https://x.example", "code", {"a.py": "x"}, found_by="AI")
    text = skuld.description(fix, GOOD, None)
    assert "@someone" not in text and "https://" not in text


def test_a_new_test_never_replaces_an_existing_one(world, project):
    (project / "tests/test_caretaker_prices_1.py").write_text("def test_old():\n    assert True\n")
    commit(project, "Add a test")
    [record], _ = run(world, "urd", "verdandi", answers=[found()])
    assert record["fix"]["test"][0] == "tests/test_caretaker_prices_2.py"


def test_the_well_keeps_a_fix_as_it_was():
    other = fixes.Fix("b", "w", "library", {"x": "2"}, steps=[("a", "1", "3")])
    fix = fixes.Fix("a", "w", "code", {"x": "1"}, ("t.py", "y"), other=other)
    assert fixes.Fix.from_dict(json.loads(json.dumps(fix.as_dict()))) == fix


def test_counts_read_well():
    assert [report_page.count(n, "fix") for n in (1, 2)] == ["1 fix", "2 fixes"]
    assert report_page.count(3, "project") == "3 projects"
