"""Copy buttons say "Copied" only once it's on the clipboard (soundboard/ui/kit/copying.py)."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QPushButton, QVBoxLayout, QWidget
from shiboken6 import delete

from soundboard.ui.kit import busy, copying, toast
from tests.conftest import process_events

ROOT = Path(__file__).resolve().parents[2]

# Run on its own, in a window station of its own: that has a clipboard of its own, so the
# one of whoever runs the tests is never touched. A thread holds it as another program does.
HELD = r'''
import ctypes, json, os, sys, threading, time
from ctypes import c_void_p, wintypes
u = ctypes.WinDLL("user32", use_last_error=True)
u.CreateWindowStationW.restype = u.CreateDesktopW.restype = u.CreateWindowExW.restype = c_void_p
u.CreateWindowStationW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, c_void_p)
u.SetProcessWindowStation.argtypes = u.SetThreadDesktop.argtypes = (c_void_p,)
u.CreateDesktopW.argtypes = (wintypes.LPCWSTR, c_void_p, c_void_p, wintypes.DWORD,
                             wintypes.DWORD, c_void_p)
u.OpenClipboard.argtypes = (c_void_p,)
# (a name of its own takes an admin; without one Windows names it after the log-on)
station = (u.CreateWindowStationW("ob-copy-%d" % os.getpid(), 0, 0x10000000, None)
           or u.CreateWindowStationW(None, 0, 0x10000000, None))
if not station or not u.SetProcessWindowStation(station):
    print(json.dumps({"skip": "no window station: %d" % ctypes.get_last_error()})); sys.exit()
desk = u.CreateDesktopW("t", None, None, 0, 0x10000000, None)
if not desk or not u.SetThreadDesktop(desk):
    print(json.dumps({"skip": "no desktop: %d" % ctypes.get_last_error()})); sys.exit()
from PySide6.QtWidgets import QApplication, QWidget
app = QApplication(["t", "-platform", "windows"])
from soundboard.ui.kit import toast

def hold(seconds):
    ready = threading.Event()
    def run():
        u.SetThreadDesktop(desk)
        w = u.CreateWindowExW(0, "STATIC", "x", 0, 0, 0, 0, 0, None, None, None, None)
        assert u.OpenClipboard(w)
        ready.set()
        time.sleep(seconds)
        u.CloseClipboard()
    t = threading.Thread(target=run)
    t.start()
    assert ready.wait(5)
    return t

def wait(seconds, until=lambda: False):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not until():
        app.processEvents()
        time.sleep(0.005)

win = QWidget()
win.resize(500, 300)
card = toast.show(win, "Couldn't open x.wav", "error")
btn = card.card.btn_copy
out = {}
for name, seconds in (("short", 0.6), ("long", 3.5)):
    app.clipboard().setText("before")
    t = hold(seconds)
    start = time.monotonic()
    card.copy()
    held_up = time.monotonic() - start
    first = btn.accessibleName()
    wait(3, lambda: btn.accessibleName() != "Copy")
    said = btn.accessibleName()
    t.join()
    out[name] = {"first": first, "said": said, "has": app.clipboard().text(),
                 "held_up": held_up}
    wait(2)
print(json.dumps(out))
'''


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows' clipboard can be held")
def test_a_clipboard_another_program_holds(tmp_path):
    env = {**os.environ, "APPDATA": str(tmp_path), "LOCALAPPDATA": str(tmp_path),
           "ONIONBOARD_NO_STATS": "1", "PYTHONPATH": str(ROOT)}
    r = subprocess.run([sys.executable, "-c", HELD], env=env, cwd=ROOT, text=True,
                       capture_output=True, timeout=90)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout.splitlines()[-1])
    if "skip" in got:
        pytest.skip(got["skip"])
    short, long = got["short"], got["long"]
    assert short["first"] == "Copy" and short["said"] == "✓ Copied"   # once it was let go
    assert short["has"] == "Couldn't open x.wav"
    assert long["said"].startswith("Couldn't copy") and long["has"] == "before"
    assert max(short["held_up"], long["held_up"]) < 0.2   # the window never waits for it


@pytest.fixture
def held(monkeypatch):
    """A clipboard that's held until `held["on"]` is False."""
    state = {"on": True}
    monkeypatch.setattr(copying, "_free", lambda: not state["on"])
    monkeypatch.setattr(copying, "RETRY_MS", 5)
    QApplication.clipboard().setText("before")
    return state


@pytest.fixture
def page(qapp):
    w = QWidget()
    w.resize(600, 300)
    btn = QPushButton("Copy the mic name")
    QVBoxLayout(w).addWidget(btn)
    w.show()
    yield w, btn
    w.close()


def test_the_button_says_it_did_not_copy(qapp, page, held):
    w, btn = page
    said = []
    copying.copy_text("x", w, lambda: said.append("copied"), btn=btn)
    assert btn.text() == "Copy the mic name" and not said   # nothing claimed yet
    assert process_events(qapp, lambda: btn.text() == "✗ Couldn't copy")
    assert [t.words() for t in toast.shown(w)] == [copying.why_not()]
    assert not said and QApplication.clipboard().text() == "before"


def test_it_copies_once_the_clipboard_is_free(qapp, page, held):
    w, btn = page
    copying.copy_text("x", w, lambda: busy.flash(btn, "✓ Copied"), btn=btn)
    held["on"] = False
    assert process_events(qapp, lambda: btn.text() == "✓ Copied")
    assert QApplication.clipboard().text() == "x" and not toast.shown(w)


def test_a_notices_own_copy_button_says_so_too(qapp, page, held):
    w, _btn = page
    t = toast.show(w, "Couldn't open x.wav", "error")
    t.copy()
    assert process_events(qapp, lambda: len(toast.shown(w)) == 2)
    assert toast.shown(w)[1].words() == copying.why_not() == t.card.btn_copy.accessibleName()


def test_the_newest_copy_wins(qapp, page, held):
    w, _btn = page
    said = []
    copying.copy_text("old", w, lambda: said.append("old"))
    held["on"] = False
    copying.copy_text("new", w, lambda: said.append("new"))
    process_events(qapp, lambda: False, timeout=0.1)
    assert said == ["new"] and QApplication.clipboard().text() == "new"


def test_a_window_closed_meanwhile_is_left_alone(qapp, held):
    w, said = QWidget(), []
    copying.copy_text("x", w, lambda: said.append(1))
    delete(w)
    held["on"] = False
    assert process_events(qapp, lambda: QApplication.clipboard().text() == "x")
    assert not said


def test_nothing_else_puts_things_on_the_clipboard_itself():
    """A new Copy button goes through copying.py too, or it can say Copied when it isn't."""
    found = [f"{p.relative_to(ROOT).as_posix()}"
             for p in (ROOT / "soundboard").rglob("*.py")
             if re.search(r"clipboard\(\)\s*\.\s*set", p.read_text(encoding="utf-8"))]
    assert not found
