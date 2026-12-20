"""A window that's freed mustn't take Qt's screen with it (fit.screen_of).

`w.screen()` makes the QScreen a child of `w` for PySide. With `w` in a reference cycle,
the garbage collector could unlink the two first; PySide then took the screen for Python's
own and deleted it under Qt: "Cannot create window: no screens available" with every
monitor on, or a crash in Qt6Gui."""
import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest
from PySide6.QtCore import QRect
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QPushButton, QWidget

from soundboard.ui.kit.layout import fit

ROOT = Path(__file__).resolve().parent.parent.parent

# a process of its own: where it goes wrong, Qt ends it
APP = r'''
import gc, sys
gc.disable()
from PySide6.QtGui import QWindow
from PySide6.QtWidgets import QApplication, QWidget
app = QApplication([])
from soundboard.core.runtime import uigc
from soundboard.ui.kit.layout import fit
main = QWidget()
main.create()
kind = sys.argv[1]
ask = fit.screen_room
ask(main)                    # the screen's Python side is older than the window below
gone = []
app.primaryScreen().destroyed.connect(lambda *_: gone.append(1))
w = QWindow() if kind == "window" else QWidget()
w.create()
w.me = w                     # only the garbage collector can free it
ask(w)
del w
uigc.collect_all()
print("screen gone" if gone else "screen kept", flush=True)
x = QWidget()
x.create()
print("made", flush=True)
'''


def run(kind):
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONPATH": str(ROOT)}
    return subprocess.run([sys.executable, "-c", APP, kind], env=env, cwd=ROOT, timeout=60,
                          capture_output=True, text=True,
                          creationflags=0x08000000 if sys.platform == "win32" else 0)


@pytest.mark.parametrize("kind", ["widget", "window"])
def test_a_collected_window_leaves_qts_screen_alone(kind):
    r = run(kind)
    assert "screen kept" in r.stdout and "made" in r.stdout, r.stdout + r.stderr[-2000:]
    assert r.returncode == 0, r.stderr[-2000:]


def test_nothing_asks_a_window_for_its_screen_directly():
    """Any `x.screen()` in the app can bring the crash back: fit.screen_of(x) instead."""
    found = []
    for path in (ROOT / "soundboard").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "screen" and not node.args and not node.keywords):
                found.append(f"{path.relative_to(ROOT).as_posix()}:{node.lineno}")
    assert not found, found


class _Screen:
    def __init__(self, *rect):
        self.rect = QRect(*rect)

    def geometry(self):
        return self.rect


@pytest.fixture
def two_screens(monkeypatch):
    left, right = _Screen(-1920, 0, 1920, 1080), _Screen(0, 0, 1920, 1080)
    monkeypatch.setattr(QGuiApplication, "screens", lambda: [right, left])
    monkeypatch.setattr(QGuiApplication, "primaryScreen", lambda: right)
    monkeypatch.setattr(QGuiApplication, "screenAt", lambda p: next(
        (s for s in (right, left) if s.rect.contains(p)), None))
    return left, right


def test_the_screen_is_the_one_the_window_is_on(qapp, two_screens):
    left, right = two_screens
    w = QWidget()
    button = QPushButton(w)
    assert fit.screen_of(w) is right          # no place of its own yet: the main one
    w.setGeometry(-900, 100, 400, 300)
    assert fit.screen_of(w) is left
    assert fit.screen_of(button) is left      # a control: its window's
    popup = QWidget(w)
    popup.setWindowFlag(fit.Qt.WindowType.Popup)
    assert fit.screen_of(popup) is left       # not placed yet: where it opens from
    w.setGeometry(-800, 1000, 400, 300)       # its middle is under the screen's bottom
    assert fit.screen_of(w) is left
    w.setGeometry(5000, 5000, 400, 300)       # on none
    assert fit.screen_of(w) is right


def test_no_screen_at_all(qapp, monkeypatch):
    monkeypatch.setattr(QGuiApplication, "screens", lambda: [])
    monkeypatch.setattr(QGuiApplication, "primaryScreen", lambda: None)
    monkeypatch.setattr(QGuiApplication, "screenAt", lambda p: None)
    w = QWidget()
    w.setGeometry(10, 10, 100, 100)
    assert fit.screen_of(w) is None
    assert fit.screen_room(w) == fit.NO_SCREEN
