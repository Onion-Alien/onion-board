"""Guard the boundaries between tabs, shared widgets and headless audio code."""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from graphlib import TopologicalSorter
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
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


def test_audio_and_voice_effects_are_headless():
    assert_no_imports(("audio", "voicefx"), (
        "PySide6.", "shiboken6.", "soundboard.ui.", "soundboard.features.",
    ))


def test_replay_audio_without_qt(tmp_path):
    code = """
import sys
sys.modules["PySide6"] = None
from soundboard.audio.replay import ReplayBuffer, retry_delay
assert not len(ReplayBuffer(1).clip())
assert retry_delay(1) == 3
"""
    env = dict(os.environ, APPDATA=str(tmp_path), LOCALAPPDATA=str(tmp_path),
               ONIONBOARD_NO_STATS="1")
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, check=True, timeout=60)
