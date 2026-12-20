"""Guard the boundaries between tabs, shared widgets and headless audio code."""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from graphlib import TopologicalSorter
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "soundboard"


def runtime_nodes(node):
    """Skip type-only bodies and still visit their runtime else branches."""
    if isinstance(node, ast.If) and ast.unparse(node.test) in {
        "TYPE_CHECKING", "typing.TYPE_CHECKING",
    }:
        children = node.orelse
    else:
        yield node
        children = ast.iter_child_nodes(node)
    for child in children:
        yield from runtime_nodes(child)


def imports(path):
    """Runtime imports, including delayed imports inside methods."""
    package = ".".join(path.parent.relative_to(ROOT).parts)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in runtime_nodes(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                yield item.name
        elif isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package)
            for item in node.names:
                yield f"{module}.{item.name}"


def test_features_have_no_runtime_import_cycles():
    graph = TopologicalSorter()
    for path in (SRC / "features").rglob("*.py"):
        owner = path.relative_to(SRC / "features").parts[0]
        for name in imports(path):
            if name.startswith("soundboard.features."):
                other = name.split(".")[2]
                if other != owner:
                    graph.add(owner, other)
    graph.prepare()  # CycleError gives the chain of feature names


def assert_no_imports(folders, forbidden):
    for folder in folders:
        for path in (SRC / folder).rglob("*.py"):
            for name in imports(path):
                assert not (name + ".").startswith(forbidden), (path.relative_to(SRC), name)


def test_features_only_use_shared_window_interfaces():
    for path in (SRC / "features").rglob("*.py"):
        for name in imports(path):
            if name.startswith("soundboard.ui.window."):
                assert name.split(".")[3] in {"controller", "taboff", "mouseback"}, (
                    path.relative_to(SRC), name,
                )


def test_shared_widgets_are_independent_of_features_and_shell():
    assert_no_imports(("ui/kit", "ui/bun"), (
        "soundboard.features.", "soundboard.ui.window.", "soundboard.ui.player.",
        "soundboard.ui.rail.",
    ))


# What the engine still takes from the app around it. This list may only get shorter: the
# engine is meant to stand on its own, so hand it what it needs instead of adding a line.
ENGINE_STILL_IMPORTS = {
    "engine/capture/appaudio.py": {
        "soundboard.core.diagnostics.applog", "soundboard.core.diagnostics.errors",
        "soundboard.i18n"},
    "engine/capture/recorder.py": {"soundboard.sounds.library"},
    "engine/capture/replay.py": {"soundboard.sounds.library"},
    "engine/dsp/renderworker.py": {
        "soundboard.core.diagnostics.errors", "soundboard.core.runtime.helperexe",
        "soundboard.sounds.library"},
    "engine/dsp/soundfx.py": {"soundboard.speech.ai.soundvoice"},
    "engine/dsp/voicefx/__init__.py": {"soundboard.core.diagnostics.errors", "soundboard.i18n"},
    "engine/dsp/voicefx/backdrop.py": {"soundboard.core.assets"},
    "engine/dsp/voicefx/builtin/texts.py": {"soundboard.i18n"},
    "engine/dsp/voicefx/critters.py": {
        "soundboard.core.diagnostics.errors", "soundboard.online.network.net",
        "soundboard.sounds.paths"},
    "engine/dsp/voicefx/deepfilter.py": {
        "soundboard.core.upkeep.updates", "soundboard.i18n", "soundboard.sounds.library"},
    "engine/dsp/voicefx/linehelper.py": {
        "soundboard.core.diagnostics.errors", "soundboard.core.runtime.helperexe"},
    "engine/mic/cableremove.py": {"soundboard.i18n", "soundboard.sounds.library"},
    "engine/mic/destination.py": {"soundboard.i18n"},
    "engine/mic/directmic.py": {"soundboard.core.reports.usage", "soundboard.i18n"},
    "engine/mic/micadmin.py": {"soundboard.win.systools"},
    "engine/mic/micdiag.py": {"soundboard", "soundboard.win.systools"},
    "engine/mic/michelper.py": {"soundboard.win.systools"},
    "engine/mic/micring.py": {"soundboard.i18n"},
    "engine/mic/micstate.py": {"soundboard.core.runtime.pollthread"},
    "engine/mic/profiles.py": {"soundboard.i18n"},
    "engine/mic/voicesdk.py": {"soundboard.core.runtime.threadnames", "soundboard.i18n"},
    "engine/playback/devicelist.py": {"soundboard.core.runtime.pollthread"},
    "engine/playback/engine.py": {
        "soundboard.core.diagnostics.debugrun", "soundboard.core.runtime.pollthread"},
    "engine/playback/enginebus.py": {"soundboard.core.diagnostics.errors"},
    "engine/playback/enginedevices.py": {
        "soundboard.core.diagnostics.errors", "soundboard.core.startup.bootmark",
        "soundboard.i18n"},
    "engine/playback/engineparts.py": {
        "soundboard.core.diagnostics.debugrun", "soundboard.core.runtime.pollthread"},
    "engine/playback/mapped.py": {"soundboard.core.runtime.pollthread"},
    "engine/playback/sharestore.py": {"soundboard.sounds.library", "soundboard.sounds.paths"},
    "engine/playback/soundcache.py": {
        "soundboard.core.runtime.pollthread", "soundboard.sounds.library"},
    "engine/sim/codecsim.py": {"soundboard.sounds.library"},
}


def app_modules(path):
    """The modules outside engine/ a file imports, without the names taken from them."""
    for name in imports(path):
        if name.split(".")[0] == "soundboard":
            place = ROOT.joinpath(*name.split("."))
            if not (place.is_dir() or place.with_suffix(".py").is_file()):
                name = name.rpartition(".")[0]
            yield name


def test_the_engine_is_headless_and_knows_no_screen():
    """The engine plays, records and changes sound: no Qt, no widgets, no tabs."""
    for path in (ROOT / "engine").rglob("*.py"):
        for name in imports(path):
            assert not (name + ".").startswith((
                "PySide6.", "shiboken6.", "soundboard.ui.", "soundboard.features.",
            )), (path.relative_to(ROOT), name)


def test_the_engines_imports_from_the_app_only_shrink():
    now = {}
    for path in (ROOT / "engine").rglob("*.py"):
        if taken := set(app_modules(path)):
            now[path.relative_to(ROOT).as_posix()] = taken
    new = {f: got for f, mods in now.items() if (got := mods - ENGINE_STILL_IMPORTS.get(f, set()))}
    assert not new, f"the engine may not import more of the app: {new}"
    gone = {f: got for f, mods in ENGINE_STILL_IMPORTS.items() if (got := mods - now.get(f, set()))}
    assert not gone, f"no longer imported, take it off ENGINE_STILL_IMPORTS: {gone}"


def test_the_whole_engine_loads_without_qt_or_any_window_code():
    """Nothing it imports may bring the window in by a detour either."""
    code = """
import importlib, pkgutil, sys
sys.modules["PySide6"] = None
import engine
for m in pkgutil.walk_packages(engine.__path__, "engine."):
    importlib.import_module(m.name)
print(*[m for m in sys.modules if m.startswith(("soundboard.ui", "soundboard.features"))])
"""
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True,
                       text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == []


def test_replay_audio_without_qt(tmp_path):
    code = """
import sys
sys.modules["PySide6"] = None
from engine.capture.replay import ReplayBuffer, retry_delay
assert not len(ReplayBuffer(1).clip())
assert retry_delay(1) == 3
"""
    env = dict(os.environ, APPDATA=str(tmp_path), LOCALAPPDATA=str(tmp_path),
               ONIONBOARD_NO_STATS="1")
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, check=True, timeout=60)
