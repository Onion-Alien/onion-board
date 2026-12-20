"""Which test files a branch's changes need (CI runs only those on a pull request).

A test file runs when:
- it changed, or a test file it imports (the `window` fixture in test_mainwindow…)
- it imports a changed module (engine/, soundboard/, tools/, main.py), straight,
  through a test file it imports, or through a package that imports its own modules
  (`from engine.dsp import voicefx` gets `voicefx.builtin`'s presets). A module no
  test imports picks the tests of the nearest modules that import it.
- it reads every source file (`rglob("*.py")`: the static checks) and an app module
  changed
- it names a changed file that isn't one of those (`build.ps1`, `DESIGN.md`,
  `module.json`, "lang" for assets/lang/…)

A change to what every test runs on (conftest.py, pyproject.toml, the requirements,
the workflow, this script) runs them all, and so does one to a hub (HUBS: the main
window, the engine, the library, the settings): so much reaches those through signals
and lazy imports no import line names that the picked tests can miss a break. A
change no test is about (the README, the changelog, the website) runs none. main runs
the whole suite after every merge and every night, and so does a manual run of the
workflow.

Usage: python tools/pick_tests.py [BASE] [--local] [--matrix [--quick]] [--shards=N]
(BASE: origin/main)
Prints the test files, one per line: `tests` alone for all of them, nothing for none.
--local also counts uncommitted and new files. Locally, tools/precommit.ps1 runs
ruff and the other quick checks; with -Tests these tests too.

--matrix prints CI's test jobs as JSON instead (BASE "all": the whole suite): the
picked files split into jobs of about the same length by test_times.json (each
file's seconds in a full run): one per JOB_S of tests, SHARDS at most (--shards=N: N),
or none. main's run after a merge takes fewer: nobody waits on it, and every job it
holds is a Windows machine a pull request's run queues for.

--quick: a pull request's run, which leaves out the slow tests (slow_tests.json: each
test of SLOW_S or more in a full run, about 93% of the suite's time in a few hundred
tests). The jobs are split by what's left of each file; the tests run with
`pytest --quick` (tests/conftest.py). main's run after the merge, the nightly and a
release have them all; a PR labelled `full-tests` does too.

--refresh-times DIR [DIR...] rewrites test_times.json and slow_tests.json from the JUnit
reports in each DIR (every test job keeps one: `gh run download <run> -p "times-*" -D
DIR`, one DIR a run of the whole suite). With a few runs each file and test gets its
average: one file took 418 s in one run and 164 s in the next, so one run's times split
the jobs unevenly.
"""
from __future__ import annotations

import ast
import json
import math
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
# Python whose imports are followed; tools/ is on sys.path in the tests that use it
CODE_DIRS = ("engine", "soundboard", "tools", "tests")
RUN_ALL = {
    "tests/conftest.py", "pyproject.toml",
    "tools/requirements/requirements.txt", "tools/requirements/requirements-dev.txt",
    ".github/workflows/checks.yml", "tools/pick_tests.py",
}
# what most of the app reaches through signals, callbacks and lazy imports: a change
# to one runs the whole suite rather than trust the imports to find every test
HUBS = {
    "soundboard/ui/window/mainwindow.py", "engine/playback/engine.py",
    # MainWindow's mixins: the window itself
    "soundboard/ui/window/windowparts.py", "soundboard/ui/window/notices/windowtoasts.py",
    "soundboard/ui/window/tabs/windowtabs.py", "soundboard/ui/window/windowlife.py",
    "soundboard/ui/window/windowoptions.py", "soundboard/ui/window/hearcheck.py",
    "soundboard/sounds/library.py", "soundboard/features/settings/settings.py",
    # library.py's code, which the tests reach through library
    *(f"soundboard/sounds/{m}.py" for m in ("paths", "decode/levels", "saving", "boards/tags",
                                            "config", "storage/cachefiles", "decode/decoding",
                                            "soundfiles/files")),
    # engine.py's code, which the tests reach through engine
    *(f"engine/playback/{m}.py" for m in ("devicelist", "enginebus")),
    # the native engine every Engine in the tests plays on (tests/conftest.py)
    "engine/native/engine/obengine.cpp", "engine/native/engine/obvoice.cpp",
    "engine/native/dsp/obdsp.cpp",
    "tools/buildtools/build_engine.py",
}
# too common to say which test is about it
VAGUE_NAMES = {"__init__.py", "README.md", "LICENSE", ".gitignore", "requirements.txt"}


def module_name(rel: str) -> str:
    """panel.py → soundboard.ui.kit.panels.panel; tests/ and tools/ files go by
    their bare name, as the tests import them (tests/ui/test_mainwindow.py →
    test_mainwindow: every folder of tests/ is put on sys.path; tools/voicetests/
    game_roundtrip.py → game_roundtrip: its folder is). tools/perf is a package:
    tools.perf.runner."""
    parts = list(Path(rel).with_suffix("").parts)
    if parts[0] == "tests":
        parts = parts[-1:]
    elif parts[0] == "tools" and parts[1] != "perf":
        parts = parts[-1:]
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def imported_names(path: Path) -> set[str]:
    """Every module name the file imports anywhere (inside functions too, and by a
    plain string to importlib.import_module or __import__), with each package above
    it. For example, `from soundboard.ui.kit.panels import panel` includes
    soundboard.ui.kit.panels.panel and every parent package."""
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    own = module_name(path.relative_to(ROOT).as_posix()).split(".")
    if path.name != "__init__.py":
        own = own[:-1]   # the package a relative import starts from
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                pkg = own[:len(own) - (node.level - 1)]
                base = ".".join(pkg + ([base] if base else []))
            names.add(base)
            names.update(f"{base}.{a.name}" for a in node.names)
        elif (isinstance(node, ast.Call) and node.args
              and isinstance(node.args[0], ast.Constant)
              and isinstance(node.args[0].value, str)
              and not node.args[0].value.startswith(".")
              and (isinstance(node.func, ast.Name) and node.func.id == "__import__"
                   or isinstance(node.func, ast.Attribute)
                   and node.func.attr == "import_module")):
            names.add(node.args[0].value)
    out = set()
    for name in names:
        while name:
            out.add(name)
            name = name.rpartition(".")[0]
    return out


def code_files() -> dict[str, Path]:
    files = {"main": ROOT / "main.py"}
    for d in CODE_DIRS:
        for p in (ROOT / d).rglob("*.py"):
            if "__pycache__" not in p.parts:
                files[module_name(p.relative_to(ROOT).as_posix())] = p
    return files


def _git(*args: str) -> list[str]:
    out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True,
                         check=True).stdout
    return [line for line in out.splitlines() if line]


def changed_files(base: str, local: bool = False) -> list[str]:
    """What the branch changed since it left `base`. `local` adds what isn't committed
    yet (edited, staged and new files), for running the right tests before a commit."""
    if not local:
        return _git("diff", "--name-only", "--no-renames", f"{base}...HEAD")
    since = _git("merge-base", base, "HEAD")[0]
    files = _git("diff", "--name-only", "--no-renames", since)   # to the working tree
    files += _git("ls-files", "--others", "--exclude-standard")
    return sorted(set(files))


def pick(changed: list[str]) -> list[str]:
    if any(f in RUN_ALL or f in HUBS for f in changed):
        return ["tests"]
    files = code_files()
    imports = {m: imported_names(p) for m, p in files.items()}
    tests = {m: p for m, p in files.items()
             if TESTS in p.parents and p.name.startswith("test_")}
    # a package that imports its own modules hands them on: a test of the package
    # tests them too (voicefx/__init__.py re-exports voicefx.builtin's PRESETS)
    hands_on = {m: {n for n in imports[m] if n.startswith(m + ".") and n in files}
                for m, p in files.items() if p.name == "__init__.py"}

    def with_parts(names: set[str]) -> set[str]:
        todo = [n for n in names if n in hands_on]
        while todo:
            for n in hands_on[todo.pop()] - names:
                names.add(n)
                todo += [n] if n in hands_on else []
        return names

    # a test file "uses" what it imports and what the test files it imports do; not
    # conftest's: a test taking process_events from it doesn't use the dozens of
    # modules its fixtures patch (a conftest change runs everything anyway)
    uses = {}
    for t in tests:
        u = set(imports[t])
        for m in imports[t]:
            if m in files and TESTS in files[m].parents and m != "conftest":
                u |= imports[m]
        uses[t] = with_parts(u)
    # test_pick_tests names files of every kind as examples: it's about this script
    texts = {t: p.read_text(encoding="utf-8") for t, p in tests.items()
             if t != "test_pick_tests"}

    # a test that reads every source file (a static check) imports none of them
    sweeps = {t for t, text in texts.items() if 'rglob("*.py")' in text}

    def users(mod: str) -> set[str]:
        return {t for t in tests if t == mod or mod in uses[t]}

    picked: set[str] = set()
    for rel in changed:
        top = rel.split("/")[0]
        if rel.endswith(".py") and (top in CODE_DIRS or rel == "main.py"):
            mod = module_name(rel)
            found = users(mod)
            # nothing imports it straight: the tests of the nearest modules that do
            seen, level = {mod}, {mod}
            while not found and level:
                level = {m for m in files if m not in seen and level & imports[m]}
                seen |= level
                found = set().union(*(users(m) for m in level)) if level else set()
            picked |= found
            if top in ("engine", "soundboard"):
                picked |= sweeps
        if top not in ("engine", "soundboard", "tests") or rel.startswith("engine/native/"):
            # a file the tests read or check: by its name, its folder's, or its path
            p = Path(rel)
            words = [] if p.name in VAGUE_NAMES else [p.name]
            # (not the changelog's folder: a test of another file in docs/ isn't about it)
            if len(p.parts) > 1 and rel != "docs/CHANGELOG.md":
                words += [f'"{p.parent.name}"', p.parent.as_posix()]
            picked |= {t for t, text in texts.items() if any(w in text for w in words)}
    return sorted(tests[t].relative_to(ROOT).as_posix() for t in picked)


TIMES = Path(__file__).with_name("test_times.json")
SLOW = Path(__file__).with_name("slow_tests.json")
SLOW_S = 1.0           # a test this long (setup + call + teardown) or longer is slow
SHARDS = 6             # the most jobs a run is split into (on Windows and on Linux):
                       # the whole suite, ~9200 s over 4 workers
JOB_S = 600            # seconds of tests (summed over workers) worth another job, about
                       # 2.5 min on its 4 workers: each job spends ~35 s starting
                       # (checkout, venv cache, Python), so a small run gets few


def all_tests() -> list[str]:
    return sorted(p.relative_to(ROOT).as_posix() for p in TESTS.rglob("test_*.py"))


def shards(files: list[str], most: int = SHARDS, quick: bool = False) -> list[list[str]]:
    """`files` in jobs of about the same length (longest first, each into the job with
    the least so far): one job per JOB_S of tests, `most` at most. A file not timed yet
    counts as an average one. `quick`: each file without its slow tests."""
    times = json.loads(TIMES.read_text(encoding="utf-8"))
    if quick:
        for test, t in json.loads(SLOW.read_text(encoding="utf-8")).items():
            f = test.split("::")[0]
            if f in times:
                times[f] -= t
    avg = sum(times.values()) / max(len(times), 1)
    cost = {f: max(times.get(f, avg), 0.5) for f in files}
    if not files:
        return []
    n = max(1, min(most, math.ceil(sum(cost.values()) / JOB_S)))
    jobs: list[tuple[float, list[str]]] = [(0.0, []) for _ in range(n)]
    for f in sorted(files, key=lambda f: -cost[f]):
        i = min(range(n), key=lambda i: jobs[i][0])
        jobs[i] = (jobs[i][0] + cost[f], jobs[i][1] + [f])
    return [sorted(fs) for _t, fs in jobs if fs]


def matrix(picked: list[str], most: int = SHARDS, quick: bool = False) -> list[dict]:
    files = all_tests() if picked == ["tests"] else picked
    jobs = shards(files, most, quick)
    return [{"shard": f"{i}/{len(jobs)}", "tests": " ".join(fs)}
            for i, fs in enumerate(jobs, 1)]


def case_times(reports: list[Path]) -> dict[str, float]:
    """Each test's seconds (setup + call + teardown) by its pytest id
    (tests/<area>/test_x.py::TestClass::test_y[1]), from the JUnit reports of a full run
    (pytest --junitxml, one per test job)."""
    import xml.etree.ElementTree as ET
    out: dict[str, float] = {}
    for report in reports:
        for case in ET.parse(report).iter("testcase"):
            # classname "tests.<area>.test_x" or "tests.<area>.test_x.TestClass"
            parts = case.get("classname", "").split(".")
            i = next((i for i, x in enumerate(parts) if i and x.startswith("test_")), 0)
            if not i:
                continue
            test = "::".join(["/".join(parts[:i + 1]) + ".py", *parts[i + 1:],
                              case.get("name", "")])
            out[test] = out.get(test, 0.0) + float(case.get("time") or 0)
    return out


def refresh_times(reports: list[Path]) -> dict[str, float]:
    """Each test file's seconds (all its tests), from a full run's JUnit reports."""
    out: dict[str, float] = {}
    for test, t in case_times(reports).items():
        f = test.split("::")[0]
        out[f] = out.get(f, 0.0) + t
    return {f: round(t, 1) for f, t in sorted(out.items())}


def _average(runs: list[dict[str, float]]) -> dict[str, float]:
    keys = sorted(set().union(*runs))
    return {k: round(sum(run[k] for run in runs if k in run)
                     / sum(k in run for run in runs), 1) for k in keys}


def main(argv: list[str]) -> int:
    most = SHARDS
    for a in argv[1:]:
        if a.startswith("--shards="):
            most = max(1, int(a.split("=", 1)[1]))
    flags = {a.split("=", 1)[0] for a in argv[1:] if a.startswith("--")}
    args = [a for a in argv[1:] if not a.startswith("--")]
    if "--refresh-times" in flags:
        reports = [r for a in args if (r := sorted(Path(a).rglob("*.xml")))]
        if not reports:
            print("usage: pick_tests.py --refresh-times DIR [DIR...] (DIR: a run's JUnit "
                  "reports)")
            return 2
        times = _average([refresh_times(r) for r in reports])
        TIMES.write_text(json.dumps(times, indent=0) + "\n", encoding="utf-8")
        cases = _average([case_times(r) for r in reports])
        slow = {t: s for t, s in cases.items() if s >= SLOW_S}
        SLOW.write_text(json.dumps(slow, indent=0) + "\n", encoding="utf-8")
        print(f"{len(times)} files, {sum(times.values()):.0f} s in all, the average of "
              f"{len(reports)} run(s); {len(slow)} slow tests, {sum(slow.values()):.0f} s")
        return 0
    base = args[0] if args else "origin/main"
    picked = ["tests"] if base == "all" else pick(changed_files(base, "--local" in flags))
    if "--matrix" in flags:
        print(json.dumps(matrix(picked, most, "--quick" in flags)))
        return 0
    for line in picked:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
