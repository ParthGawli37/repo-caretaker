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
    assert project["unread"] == ["prices.py"]
    assert "1, 1 file to read" in world.files["README.md"]
    records, asked = run(world, "verdandi", answers=[found()])
    project = json.loads(world.files["state.json"])["projects"]["1"]
    assert len(asked) == 1 and len(records) == 1 and project["unread"] == []


def test_waits_and_forgets_nothing_when_every_ai_service_is_full(world):
    run(world, "urd")
    github = GitHub("t", httpx.MockTransport(world))
    well = Well(github, SETTINGS)
    os.environ["GROQ_API_KEY"] = "one"
    verdandi.work(github, well, AI(service({"api.groq.com": lambda _: httpx.Response(429)}, [])))
    [project] = json.loads(world.files["state.json"])["projects"].values()
    assert project["unread"] == ["orders.py", "prices.py"]
    assert Well(github, SETTINGS).for_verdandi() == 0


def test_never_shows_private_code_to_an_ai(world):
    world.repositories[0]["private"] = True
    records, asked = run(world, "urd", "verdandi", answers=[found()])
    assert records == [] and asked == []


def test_stops_merging_after_three_in_a_week(world):
    run(world, "urd", "verdandi", answers=[found()])
    records = json.loads(world.files["fixes.json"])
    now = datetime.now(UTC).isoformat()
    old = [records[0] | {"id": str(n), "status": "merged", "when": now} for n in range(3)]
    world.files["fixes.json"] = json.dumps(old + records)
    records, _ = run(world, "skuld")
    assert records[-1]["status"] == "yours" and "already merged" in records[-1]["reason"]


GOOD = Proof(True, "Tested.", True, True)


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


def well(world, **settings):
    return Well(GitHub("t", httpx.MockTransport(world)), SETTINGS | settings)


def test_norns_who_work_at_the_same_time_keep_each_others_work(world):
    run(world, "urd", "verdandi", answers=[found()])
    first, second = well(world), well(world)
    mine, [record] = first.projects["1"], first.fixes
    first.mark(record, "back", "it fails")
    mine["start"] = []
    first.save()
    second.projects["1"]["unread"] = ["a.py"]
    second.add("1", fixes.Fix("Other", "w", "code", {"a.py": "x"}), None)
    second.did("verdandi", "wrote a fix")
    second.log("shop", "second")
    second.save()
    first.did("skuld", "tested a fix")
    first.log("shop", "first")
    first.save()

    assert first.projects["1"] is mine and mine["unread"] == ["a.py"]  # the same object, brought up to date
    last = well(world)
    assert last.state == first.state
    assert last.projects["1"]["start"] == [] and last.projects["1"]["unread"] == ["a.py"]
    assert {r["fix"]["title"]: r["status"] for r in last.fixes} == {"No prices": "back", "Other": "written"}
    assert [item["text"] for item in last.state["log"] if item["text"] in ("first", "second")] == [
        "second",
        "first",
    ]
    assert last.state["norns"].keys() == {"verdandi", "skuld", "urd"}


def test_a_deleted_project_stays_deleted(world):
    run(world, "urd")
    first, second = well(world), well(world)
    del first.projects["1"]
    first.save()
    second.projects["1"]["unread"] = ["a.py"]
    second.save()
    assert well(world).projects == {} == second.projects


def test_skuld_takes_what_comes_in_while_she_works(world, monkeypatch):
    run(world, "urd")
    tested = []

    def check(_):
        if not tested:
            run(world, "verdandi", answers=[found()])  # at the same time as Skuld
        tested.append(1)
        return []

    monkeypatch.setattr("caretaker.starts.check", check)
    [record], _ = run(world, "skuld")
    assert record["status"] == "waiting" and len(tested) == 1


def test_wakes_a_norn_only_when_there_is_work_and_she_rests(world, monkeypatch):
    woken = []
    monkeypatch.setattr(Well, "wake", lambda self, *norns: woken.extend(norns))
    run(world, "urd")
    assert set(woken) == {"verdandi", "skuld"}

    woken.clear()
    busy = well(world)
    busy.now("skuld", 0, 1, "shop")
    well(world).pass_on("verdandi")
    assert woken == []
    busy.finish("skuld")
    well(world).pass_on("verdandi")
    assert woken == ["skuld"]

    run(world, "skuld", "verdandi", answers=[None])
    woken.clear()
    well(world).pass_on("urd")
    assert woken == [] and "😴 Resting" in world.files["README.md"]


def test_wakes_through_github_and_keeps_the_key_to_itself(world, monkeypatch, capsys):
    monkeypatch.setenv("WAKE_TOKEN", "short-lived")
    monkeypatch.setenv("GITHUB_REPOSITORY", "me/agent")
    asked = []

    def post(address, **more):
        asked.append((address, more["json"]))
        return httpx.Response(204)

    monkeypatch.setattr("caretaker.well.httpx.post", post)
    well(world).wake("skuld")
    address = "https://api.github.com/repos/me/agent/actions/workflows/skuld.yml/dispatches"
    assert asked == [(address, {"ref": "main"})]
    assert "WAKE_TOKEN" not in os.environ and "short-lived" not in capsys.readouterr().out


def test_asks_when_a_fix_only_changes_the_answer(world):
    test = "import prices\n\n\ndef test_tax():\n    assert prices.with_tax(0) == 1\n"
    edit = {
        "find": "return round(price * (1 + rate), 2)",
        "replace": "return round(price * (1 + rate), 2) or 1",
    }
    [record], _ = run(world, "urd", "verdandi", "skuld", answers=[found(test, edit)])
    assert record["status"] == "yours" and "which answer is right" in record["reason"]


def test_verdandi_helps_with_a_fix_before_the_next_scan(world):
    run(world, "urd", "verdandi", "skuld", answers=[found(GOOD_TEST.replace("== 0", "== 5"))])
    state = json.loads(world.files["state.json"])
    del state["projects"]["1"]["checked"]
    world.files["state.json"] = json.dumps(state)
    [record], _ = run(world, "verdandi", answers=[found()])
    assert record["status"] == "written"


def test_taking_out_private_data_always_waits_for_the_owner(world, project):
    (project / "voice.db").write_text("hello")
    (project / "me.py").write_text('PHONE = "+919812073465"\n')
    commit(project, "Private")
    settings = {"fix": [], "clean": ["shop"]}
    [record], asked = run(world, "urd", "verdandi", "skuld", settings=settings)
    assert record["status"] == "yours" and "really private" in record["reason"] and asked == []
    files = world.branches["caretaker/" + record["fix"]["key"]]
    assert files["me.py"] == 'PHONE = "+919999999999"\n' and "/voice.db" in files[".gitignore"]
    assert "98120" not in world.pulls[0]["body"] + json.dumps(json.loads(world.files["fixes.json"]))
