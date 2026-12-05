"""Python's block mixers and mic pump (soundboard/audio/reference) are only the reference the
native engine is tested against: the app never imports them, so every sound it plays is the
native engine's."""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REF = "soundboard.audio.reference"


def _imports(path: Path, module: str) -> list[str]:
    """Every module `path` imports (`module`: its own dotted name, for relative imports),
    and every string naming the reference (importlib.import_module and the like)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    pkg = module.rsplit(".", 1)[0] if path.name != "__init__.py" else module
    got = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            got += [a.name for a in n.names]
        elif isinstance(n, ast.ImportFrom):
            if n.level:
                base = pkg.split(".")
                base = base[:len(base) - (n.level - 1)]
                mod = ".".join(base + ([n.module] if n.module else []))
            else:
                mod = n.module or ""
            got.append(mod)
            got += [f"{mod}.{a.name}" for a in n.names]
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and REF in n.value:
            got.append(n.value)
    return got


def test_no_app_code_imports_the_reference():
    found = []
    files = [p for p in (ROOT / "soundboard").rglob("*.py")
             if p.relative_to(ROOT / "soundboard").parts[:2] != ("audio", "reference")]
    files += list(ROOT.glob("*.py"))   # main.py and the other entry points
    assert len(files) > 100
    for p in files:
        rel = p.relative_to(ROOT).with_suffix("")
        module = ".".join(rel.parts)
        for m in _imports(p, module):
            if m == REF or m.startswith(REF + "."):
                found.append(f"{p.relative_to(ROOT)}: {m}")
    assert not found, found


def test_the_app_as_it_starts_never_loads_the_reference():
    """The engine, the main window and everything they pull in, imported the way the app
    does (no tests/conftest.py): the reference isn't among them."""
    code = ("import sys\n"
            "import soundboard.audio.engine, soundboard.ui.window.mainwindow\n"
            f"bad = [m for m in sys.modules if m == {REF!r} or m.startswith({REF + '.'!r})]\n"
            "print(len(sys.modules), bad)\n"
            "sys.exit(1 if bad else 0)\n")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", ONIONBOARD_NO_STATS="1")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True,
                       text=True, timeout=120)
    assert r.returncode == 0, (r.stdout, r.stderr[-2000:])
    assert int(r.stdout.split()[0]) > 300   # (it did import the app)


def test_engine_plays_on_the_native_engine_unless_a_test_asks_for_the_reference():
    """An Engine in a test is the app's own (its lanes play it), and only a test that
    takes reference_mixers has Python's block mixers on it, for that test alone."""
    from soundboard.audio.engine import Engine
    assert not hasattr(Engine, "_main")
    assert Engine().native is not None


def test_the_reference_plugs_into_engine_for_one_test(reference_mixers):
    from soundboard.audio.engine import Engine
    assert Engine._main is reference_mixers.ReferenceMix._main
    assert reference_mixers.APP_CB_OUT is not None
    assert Engine._cb_out is not reference_mixers.APP_CB_OUT
