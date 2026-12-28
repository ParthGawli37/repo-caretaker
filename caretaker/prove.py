"""Runs a project's tests before and after a change. This is the only place where project code runs.

It runs with an empty environment, so it can't read any key. On GitHub it also runs as another user, so it
can't look into the caretaker's own process or files.
"""

import os
import re
import shlex
import shutil
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path

from caretaker.fixes import Fix, inside

TIMEOUT = 900


@dataclass(frozen=True)
class Proof:
    good: bool  # the fix may be sent
    reason: str  # what was checked, in plain words
    full: bool = False  # the project has tests, and they pass before and after
    crash: bool = False  # the old code crashed in the changed file, so it was wrong for sure


@dataclass(frozen=True)
class Tool:
    name: str
    prepare: str
    test: str
    build: str
    new_test: str | None  # where a new test goes; {n} is replaced to keep the name free
    place: str = ""  # the folder it works in, such as "backend/", if that is not the project itself


def has_tests(folder: Path, *patterns: str) -> bool:
    return any(".git" not in p.parts for pattern in patterns for p in folder.rglob(pattern))


def wanted_names(file: Path) -> tuple[list[str], list[str]]:
    """Return the extras and the groups that hold the libraries for the tests."""
    try:
        settings = tomllib.loads(file.read_text())
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        return [], []
    names = ("dev", "test", "tests")
    extras = [n for n in names if n in settings.get("project", {}).get("optional-dependencies", {})]
    return extras, [n for n in names if n in settings.get("dependency-groups", {})]


def python_project(file: Path) -> str:
    """Return what pip must install: the project and the libraries that its tests need."""
    extras, groups = wanted_names(file)
    project = f" '.[{','.join(extras)}]'" if extras else " ."
    return project + "".join(f" --group {n}" for n in groups)


def uv_project(folder: Path, place: str, tested: bool) -> Tool:
    """Install exactly what uv.lock says, so an update of that file is really tested."""
    extras, groups = wanted_names(folder / "pyproject.toml")
    chosen = "".join(f" --extra {n}" for n in extras) + "".join(f" --group {n}" for n in groups)
    uv = "../venv/bin/uv"
    prepare = f"python3 -m venv ../venv && ../venv/bin/pip install -q uv && {uv} sync -q --locked{chosen}"
    test = f"{uv} run --no-sync python -m pytest -q" if tested else ""
    return Tool("pytest", prepare, test, f"{uv} run --no-sync python -m compileall -q -x [.]venv .", place)


def tool(folder: Path) -> Tool | None:
    if (folder / "pom.xml").exists():
        maven = "sh ./mvnw" if (folder / "mvnw").exists() else "mvn"
        tests = has_tests(folder / "src" / "test", "*.java") if (folder / "src" / "test").exists() else False
        return Tool("Maven", "", f"{maven} -B -q test" if tests else "", f"{maven} -B -q test-compile", None)
    if (
        (folder / "requirements.txt").exists()
        or (folder / "pyproject.toml").exists()
        or [*folder.glob("*.py")]
    ):
        place = "tests/test_caretaker_{n}.py" if (folder / "tests").is_dir() else "test_caretaker_{n}.py"
        tested = has_tests(folder, "test_*.py", "*_test.py")
        if (folder / "uv.lock").exists() and (folder / "pyproject.toml").exists():
            return uv_project(folder, place, tested)
        prepare = "python3 -m venv ../venv && . ../venv/bin/activate && pip install -q pytest"
        if (folder / "requirements.txt").exists():
            prepare += " -r requirements.txt"
        elif (folder / "pyproject.toml").exists():
            prepare += python_project(folder / "pyproject.toml")
        test = ". ../venv/bin/activate && python -m pytest -q" if tested else ""
        return Tool("pytest", prepare, test, "python3 -m compileall -q .", place)
    if (folder / "package.json").exists():
        install = "npm ci" if (folder / "package-lock.json").exists() else "npm install"
        tests = '"test"' in (folder / "package.json").read_text()
        return Tool("npm", install, "npm test" if tests else "", "npm run --if-present build", None)
    return None


def tool_for(folder: Path, name: str) -> Tool | None:
    """Return the tool for one file: some projects have their parts in folders, such as a backend."""
    place = name.split("/")[0]
    if (kit := tool(folder)) or place == name or not (kit := tool(folder / place)):
        return kit
    prepare, test, build = (
        f"cd {shlex.quote(place)} && {command}" if command else ""
        for command in (kit.prepare, kit.test, kit.build)
    )
    new_test = f"{place}/{kit.new_test}" if kit.new_test else None
    return replace(kit, prepare=prepare, test=test, build=build, new_test=new_test, place=f"{place}/")


def run(command: str, folder: Path, keep: int | None = 2000) -> tuple[bool, str]:
    """Return whether the command worked, and the end of what it printed."""
    environment = {"PATH": os.environ["PATH"], "HOME": str(folder.parent), "LANG": "C.UTF-8", "CI": "true"}
    for name in ("JAVA_HOME", "HTTPS_PROXY", "SSL_CERT_FILE", "PIP_CERT", "JAVA_TOOL_OPTIONS"):
        if name in os.environ:
            environment[name] = os.environ[name]
    full = ["bash", "-c", command]
    user = os.environ.get("SANDBOX_USER")
    if user:
        # That user can't open these folders, so a missing program there would look like a forbidden one.
        folders = environment["PATH"].split(":")
        environment["PATH"] = ":".join(p for p in folders if not p.startswith(("/home/", "/root/")))
        settings = [f"{key}={value}" for key, value in environment.items()]
        # Only that user may open the folder, so the command goes there itself.
        full = [
            "sudo",
            "-n",
            "-u",
            user,
            "env",
            "-i",
            *settings,
            "bash",
            "-c",
            f"cd {shlex.quote(str(folder))} && {command}",
        ]
    try:
        done = subprocess.run(  # noqa: S603
            full,
            cwd="/" if user else folder,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=TIMEOUT,
            stdin=subprocess.DEVNULL,
        )
        return done.returncode == 0, done.stdout.decode(errors="replace")[-(keep or 0) :]
    except subprocess.TimeoutExpired:
        return False, "It took too long."
    finally:
        if user:  # nothing the project started may stay behind
            subprocess.run(["sudo", "-n", "pkill", "-KILL", "-u", user], capture_output=True)  # noqa: S603, S607


def attempt(
    project: Path, files: dict[str, str | None], commands: list[str], keep: int | None = 2000
) -> tuple[list[bool], str]:
    """Run commands in a fresh copy of the project with some files replaced, until one fails."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
        folder = Path(temporary) / "project"
        shutil.copytree(project, folder, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        for name, text in files.items():
            path = inside(folder, name)
            if not path:  # a link that leads out of the project
                return [False] * len(commands), ""
            if text is None:
                path.unlink(missing_ok=True)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        if user := os.environ.get("SANDBOX_USER"):
            subprocess.run(["sudo", "-n", "chown", "-R", user, temporary], check=True)  # noqa: S603, S607
        results, output = [], ""
        try:
            for command in commands:
                worked, output = run(command, folder, keep) if command else (True, "")
                results.append(worked)
                if not worked:
                    break
        finally:
            if user:
                me = str(os.getuid())
                subprocess.run(["sudo", "-n", "chown", "-R", me, temporary], check=True)  # noqa: S603, S607
        return results + [False] * (len(commands) - len(results)), output


def crashed(project: Path, output: str, fix: Fix, place: str = "") -> bool:
    """Say whether the changed code itself crashed. A test that only expects another answer proves less.

    An error that the code raises itself is no crash: it may refuse something on purpose.
    """
    places = re.findall(r"(?m)^(\S+?):(\d+): (\w+)", output)
    if not places or place + places[-1][0] not in fix.files or places[-1][2] == "AssertionError":
        return False
    lines = (project / (place + places[-1][0])).read_text(errors="replace").splitlines()
    return not lines[int(places[-1][1]) - 1].lstrip().startswith("raise")


def prove(project: Path, fix: Fix) -> Proof:
    kit = tool_for(project, next(iter(fix.files), ""))
    if fix.kind == "private":
        return prove_private(project, fix, kit)
    if not kit:
        return Proof(False, "I don't know how to run this kind of project")
    if fix.kind == "code":
        return prove_code(project, fix, kit)
    return prove_library(project, fix, kit)


def prove_code(project: Path, fix: Fix, kit: Tool) -> Proof:
    if not (fix.test and kit.test):
        return Proof(False, "there is no test that proves the problem")
    name, text = fix.test
    one = f"{kit.test} {shlex.quote(name.removeprefix(kit.place))}"
    (ready, old), failure = attempt(project, {name: text}, [kit.prepare, one])
    if not ready:
        return Proof(False, "the project could not be set up")
    if old:
        fix.failure = "Your new test also passes on the old code."
        return Proof(False, "its test also passes on the old code, so the problem is not proven")
    results, output = attempt(project, fix.files | {name: text}, [kit.prepare, one, kit.test])
    if all(results):
        # The other tests pass now, and the fix changed none of them. So they are good on both sides if they
        # also pass without it.
        before = all(attempt(project, {}, [kit.prepare, kit.test])[0])
        return Proof(
            True,
            "A new test fails on the old code and passes on the new code. All other tests pass too.",
            before,
            crashed(project, failure, fix, kit.place),
        )
    fix.failure = f"With your change the tests fail:\n{output}"
    return Proof(False, "the tests fail after the change")


def prove_private(project: Path, fix: Fix, kit: Tool | None) -> Proof:
    """The owner always decides about private data, so this says what was tested and rarely says no."""
    if not kit:
        return Proof(True, "Not tested: I don't know how to run this kind of project.")
    commands = [kit.prepare, kit.test or kit.build]
    what = "All tests pass" if kit.test else "This project has no tests. It still builds"
    if all(attempt(project, fix.files, commands)[0]):
        return Proof(True, f"{what} with the change.")
    if all(attempt(project, {}, commands)[0]):
        return Proof(False, "it breaks the project")
    return Proof(True, "Not tested: the project already fails here without this change.")


def prove_library(project: Path, fix: Fix, kit: Tool) -> Proof:
    command = kit.test or kit.build
    results, output = attempt(project, fix.files, [kit.prepare, command])
    before = all(attempt(project, {}, [kit.prepare, command])[0])
    if all(results):
        if not kit.test:
            return Proof(
                True, "Not fully tested: this project has no tests. I only checked that it still builds."
            )
        if before:
            return Proof(True, "All tests pass before and after the change.", True)
        return Proof(True, "All tests pass with the change. They failed before it.")
    fix.failure = output
    if before:
        return Proof(False, "it breaks the project")
    # The tests may need a website or a key that is not there, so they can't judge this change.
    if kit.test and all(attempt(project, fix.files, [kit.prepare, kit.build])[0]):
        return Proof(
            True,
            "Not fully tested: the project's tests already fail here without this change. "
            "I only checked that it builds.",
        )
    return Proof(False, "the project already fails without the change")
