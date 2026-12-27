import json
from pathlib import Path

import httpx
import pytest
from test_caretaker import FakeGitHub, repository

from caretaker import fixes, locks, prove, work
from caretaker.ai import AI, NoModel
from caretaker.github import GitHub
from caretaker.scanners import Finding

SAMPLE = Path(__file__).parent.parent / "sample"
FLAW = Finding(
    "library", "high", "requirements.txt", "pyyaml 5.3 has a known flaw (X-1)", "Fixed in 5.4, 6.0"
)


@pytest.fixture(autouse=True)
def newest(monkeypatch):
    monkeypatch.setattr(fixes, "newest_version", lambda _: "6.0.3")


def test_tries_the_newest_version_when_the_nearest_breaks_the_project(monkeypatch, tmp_path):
    (tmp_path / "requirements.txt").write_text("pyyaml==5.3\n")
    works = lambda _, fix: ("6.0.3" in fix.title, "Tested.")  # noqa: E731
    monkeypatch.setattr(prove, "prove", works)
    result = work.improve(tmp_path, [FLAW], [], None)
    assert [f.title for f, _ in result.dropped] == ["Update pyyaml from 5.3 to 5.4"]
    assert [f.files for f, _ in result.proven] == [{"requirements.txt": "pyyaml==6.0.3\n"}]


def test_updates_a_python_library_by_the_smallest_safe_step(tmp_path):
    (tmp_path / "requirements.txt").write_text("PyYAML==5.3  # settings\npyyaml-extra==5.3\n")
    [fix] = fixes.library_fixes(tmp_path, [FLAW])
    assert fix.files == {"requirements.txt": "PyYAML==5.4  # settings\npyyaml-extra==5.3\n"}
    assert fix.title == "Update pyyaml from 5.3 to 5.4"


def test_updates_a_version_that_the_scanner_writes_longer(tmp_path):
    (tmp_path / "requirements.txt").write_text("pyyaml==5.3\n")
    longer = Finding(
        "library", "high", "requirements.txt", "pyyaml 5.3.0 has a known flaw (X)", "Fixed in 5.4"
    )
    [fix] = fixes.library_fixes(tmp_path, [longer])
    assert fix.files == {"requirements.txt": "pyyaml==5.4\n"}


def test_one_update_fixes_all_flaws_of_a_library(tmp_path):
    (tmp_path / "requirements.txt").write_text("pyyaml==5.3\n")
    second = Finding(
        "library", "high", "requirements.txt", "pyyaml 5.3 has a known flaw (X-2)", "Fixed in 5.3.1"
    )
    [fix] = fixes.library_fixes(tmp_path, [FLAW, second])
    assert fix.files["requirements.txt"] == "pyyaml==5.4\n" and "2 known" in fix.why
    unfixed = Finding("library", "high", "requirements.txt", FLAW.title, "No fixed version is out yet")
    assert fixes.library_fixes(tmp_path, [unfixed]) == []


POM = "<properties><v>1.0</v></properties><dependency><groupId>a.b</groupId><artifactId>c</artifactId>\n"


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("<version>1.0</version>", POM + "<version>1.2</version>"),
        ("<version>${v}</version>", POM.replace("1.0", "1.2") + "<version>${v}</version>"),
    ],
)
def test_updates_a_java_library(tmp_path, version, expected):
    (tmp_path / "pom.xml").write_text(POM + version)
    flaw = Finding("library", "high", "pom.xml", "a.b:c 1.0 has a known flaw (X)", "Fixed in 1.2")
    [fix] = fixes.library_fixes(tmp_path, [flaw])
    assert fix.files == {"pom.xml": expected}


def problem(**changes):
    return {"title": "t", "why": "w", "edits": [{"find": "b", "replace": "c"}], **changes}


@pytest.mark.parametrize(
    "bad",
    [
        "text",
        problem(edits=[]),
        problem(edits=[{"find": "zzz", "replace": "c"}]),
        problem(edits=[{"find": "a", "replace": "c"}]),
        problem(edits=[{"find": "b", "replace": "b"}]),
        problem(title=None),
    ],
)
def test_refuses_a_change_that_does_not_fit_the_file(bad):
    assert fixes.read_problem(bad, "x.py", "a a b", "test_x.py") is None


def test_never_reviews_tests_or_files_outside_the_project(tmp_path):
    project = tmp_path / "project"
    (project / "tests").mkdir(parents=True)
    for name in ("tests/helper.py", "test_a.py", "a.py"):
        (project / name).write_text("x = 1\n")
    (tmp_path / "secret.py").write_text("x = 1\n")
    (project / "link.py").symlink_to(tmp_path / "secret.py")
    names = ["tests/helper.py", "test_a.py", "a.py", "link.py", "../secret.py"]
    assert fixes.reviewable(project, names) == ["a.py"]


def service(answers, asked):
    def answer(request):
        asked.append(request.url.host)
        if request.url.path.endswith("/models"):
            ids = ["openai/gpt-oss-20b", "openrouter/free"]
            return httpx.Response(200, json={"data": [{"id": i} for i in ids]})
        return answers[request.url.host](request)

    return httpx.MockTransport(answer)


def says(text):
    return lambda _: httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


@pytest.fixture
def two_keys(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "one")
    monkeypatch.setenv("OPENROUTER_API_KEY", "two")


def test_moves_to_the_next_ai_service_when_one_is_full(two_keys):
    asked = []
    full = lambda _: httpx.Response(429)  # noqa: E731
    answers = {"api.groq.com": full, "openrouter.ai": says('Sure: {"problems": []}')}
    ai = AI(service(answers, asked))
    assert ai.ask("i", "q") == {"problems": []} and ai.used == "OpenRouter, openrouter/free"
    asked.clear()
    ai.ask("i", "q")
    assert "api.groq.com" not in asked


def test_says_so_when_no_ai_service_answers(two_keys):
    broken = lambda _: httpx.Response(500)  # noqa: E731
    with pytest.raises(NoModel):
        AI(service({"api.groq.com": broken, "openrouter.ai": broken}, [])).ask("i", "q")


GOOD_TEST = "from prices import average_price\n\n\ndef test_empty():\n    assert average_price([]) == 0\n"
EDIT = {
    "find": "return sum(prices) / len(prices)",
    "replace": "return sum(prices) / len(prices) if prices else 0",
}


def review(test, edit=EDIT):
    return fixes.read_problem(
        {"title": "No prices", "why": "It crashes.", "edits": [edit], "test": test},
        "prices.py",
        (SAMPLE / "prices.py").read_text(),
        "tests/test_caretaker_prices_1.py",
    )


def test_keeps_a_fix_only_if_its_test_fails_before_and_passes_after():
    good, reason = prove.prove(SAMPLE, review(GOOD_TEST))
    assert good, reason
    good, reason = prove.prove(SAMPLE, review("def test_nothing():\n    assert True\n"))
    assert not good and "not proven" in reason
    good, reason = prove.prove(SAMPLE, review(None))
    assert not good and "no test" in reason


def test_throws_away_a_fix_that_breaks_other_tests():
    breaks = {"find": "return sum(prices) / len(prices)", "replace": "return 0"}
    good, reason = prove.prove(SAMPLE, review(GOOD_TEST, breaks))
    assert not good and "fail after" in reason


def test_installs_the_libraries_that_the_tests_need(tmp_path):
    file = tmp_path / "pyproject.toml"
    file.write_text('[project]\nname = "a"\n[project.optional-dependencies]\ndev = []\nx = []\n')
    assert prove.python_project(file) == " '.[dev]'"
    file.write_text('[project]\nname = "a"\n[dependency-groups]\ntest = []\n')
    assert prove.python_project(file) == " . --group test"


def test_project_code_cannot_see_keys(monkeypatch, tmp_path):
    monkeypatch.setenv("GROQ_API_KEY", "hidden")
    assert prove.run('test -z "$GROQ_API_KEY" && test -n "$PATH"', tmp_path)[0]


def test_a_failed_fix_goes_back_to_the_ai_once(two_keys):
    asked = []

    def answer(request):
        question = json.loads(request.content)["messages"][1]["content"]
        asked.append(question)
        test = (
            GOOD_TEST if "With your change the tests fail" in question else GOOD_TEST.replace("== 0", "== 5")
        )
        found = {"title": "No prices", "why": "It crashes.", "edits": [EDIT], "test": test}
        return says(json.dumps({"problems": [found]}))(request)

    ai = AI(service({"api.groq.com": answer}, []))
    result = work.improve(SAMPLE, [], ["prices.py"], ai)
    assert len(result.proven) == 1 and len(result.dropped) == 1
    assert len(asked) == 2 and "assert 0 == 5" in asked[1]


def test_waits_for_a_service_that_is_full_for_a_moment(two_keys, monkeypatch):
    waits = []
    monkeypatch.setattr("caretaker.ai.time.sleep", waits.append)
    replies = iter([lambda _: httpx.Response(429, headers={"retry-after": "7"}), says("{}")])
    ai = AI(service({"api.groq.com": lambda request: next(replies)(request)}, []))
    ai.ask("i", "q")
    assert waits == [8] and ai.used.startswith("Groq")


class FakePulls(FakeGitHub):
    def __init__(self, open_refs=(), known=()):
        super().__init__([])
        self.open_refs, self.known, self.posted = open_refs, known, []

    def __call__(self, request):
        path = request.url.path
        if request.method == "POST":
            self.posted.append((path.split("/", 4)[4], json.loads(request.content)))
            return self.answer({})
        if path.endswith("/pulls"):
            if request.url.params["state"] == "all":
                return self.answer([{}] if request.url.params["head"].split(":")[1] in self.known else [])
            return self.answer([{"head": {"ref": ref}} for ref in self.open_refs])
        if "/git/ref/" in path:
            return self.answer({"object": {"sha": "abc"}})
        return super().__call__(request)


def outcome(*titles):
    made = [fixes.Fix(t, "Ask @someone", "code", {"a.py": "x"}, ("test_a.py", "y"), "AI") for t in titles]
    return work.Outcome(proven=[(fix, "Tested.") for fix in made])


def test_opens_a_pull_request_on_its_own_branch():
    fake = FakePulls()
    assert work.send(GitHub("t", httpx.MockTransport(fake)), repository(1, "alpha"), outcome("Fix it!")) == 1
    [(_, ref), (_, pull)] = fake.posted
    assert ref["ref"] == "refs/heads/caretaker/fix-it"
    assert (pull["head"], pull["base"]) == ("caretaker/fix-it", "main")
    assert "@someone" not in pull["body"] and fake.files == {"a.py": "x", "test_a.py": "y"}


def test_sends_at_most_three_and_never_repeats_one():
    fake = FakePulls(open_refs=["caretaker/x", "caretaker/y", "my-work"], known=["caretaker/one"])
    github = GitHub("t", httpx.MockTransport(fake))
    assert work.send(github, repository(1, "alpha"), outcome("One", "Two", "Three")) == 1
    assert fake.posted[-1][1]["title"] == "Two"


LOCK = '[[package]]\nname = "pillow"\nversion = "{}"\n\n[[package]]\nname = "h2"\nversion = "4.4.0"\n'


def lock_flaw(name):
    return Finding("library", "high", "uv.lock", f"{name} has a known flaw (X)", "Fixed in 13.0.0")


def test_updates_all_libraries_of_uv_lock_together(monkeypatch, tmp_path):
    (tmp_path / "uv.lock").write_text(LOCK.format("12.3.0"))
    asked = []

    def attempt(folder, files, commands, keep):
        asked.extend(commands)
        return [True], LOCK.format("13.0.0")

    monkeypatch.setattr(prove, "attempt", attempt)
    fix = locks.lock_fix(
        tmp_path, [lock_flaw("pillow 12.3.0"), lock_flaw("pillow 12.3.0"), lock_flaw("h2 4.4.0")]
    )
    assert "--upgrade-package h2 --upgrade-package pillow" in asked[0]
    assert "pillow from 12.3.0 to 13.0.0" in fix.why and "h2" not in fix.why and "2 known" in fix.why
    assert work.branch(fix).startswith("caretaker/libraries-")
    monkeypatch.setattr(prove, "attempt", lambda *_, **__: ([False], ""))
    assert locks.lock_fix(tmp_path, [lock_flaw("pillow 12.3.0")]) is None


@pytest.mark.parametrize(
    ("before", "after", "builds", "good", "words"),
    [
        (True, False, True, False, "breaks the project"),
        (False, False, True, True, "already fail here without this change"),
        (False, False, False, False, "already fails without"),
    ],
)
def test_judges_a_library_update_when_tests_fail(monkeypatch, tmp_path, before, after, builds, good, words):
    monkeypatch.setattr(prove, "tool", lambda _: prove.Tool("x", "", "test", "build", None))

    def attempt(_, files, commands):
        works = builds if "build" in commands else after if files else before
        return [True, works], ""

    monkeypatch.setattr(prove, "attempt", attempt)
    result, reason = prove.prove(tmp_path, fixes.Fix("t", "w", "library", {"pom.xml": "new"}))
    assert result is good and words in reason
