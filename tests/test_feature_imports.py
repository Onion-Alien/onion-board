"""Guard the boundaries between tabs, shared widgets and headless audio code."""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from graphlib import TopologicalSorter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "soundboard"


def imports(path):
    """Runtime imports, including delayed imports inside methods."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and isinstance(node.test, ast.Name):
            if node.test.id == "TYPE_CHECKING":
                node.body = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                yield item.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for item in node.names:
                yield f"{node.module}.{item.name}"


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


def test_shared_widgets_do_not_import_features():
    for folder in ("kit", "bun"):
        for path in (SRC / "ui" / folder).rglob("*.py"):
            for name in imports(path):
                assert not name.startswith("soundboard.features."), (path.name, name)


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
