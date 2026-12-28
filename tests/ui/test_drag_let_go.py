"""A quick press, pull and release the app only gets round to later (busy starting): the
drag begins with the button already up, and nothing ended it. The window was frozen until
the user killed the app.

Run for real in a process of its own: Windows' own drag, a real pad, on a desktop nobody
sees, with posted messages in place of the mouse."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows' own drags")

CHILD = r"""
import ctypes, os, sys, threading, time
from ctypes import wintypes
user32 = ctypes.WinDLL("user32")
user32.CreateDesktopW.restype = wintypes.HANDLE
user32.CreateDesktopW.argtypes = (wintypes.LPCWSTR, wintypes.LPVOID, wintypes.LPVOID,
                                  wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID)
user32.SetThreadDesktop.argtypes = (wintypes.HANDLE,)
desk = user32.CreateDesktopW(f"ob-drag-test-{os.getpid()}", None, None, 0, 0x10000000, None)
if not desk or not user32.SetThreadDesktop(desk):
    print("no desktop")
    os._exit(5)
user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                wintypes.LPARAM)
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget
from soundboard.core.diagnostics import hangwatch
from soundboard.sounds.library import SoundMeta
from soundboard.ui.kit import dragging
from soundboard.ui.kit.pad import Pad

pulls, held_s, close = int(sys.argv[1]), float(sys.argv[2]), sys.argv[3] == "close"
app = QApplication([])
window = QWidget()
pad = Pad(SoundMeta(id="s1", name="Beep", file="beep.wav"), 140)
QVBoxLayout(window).addWidget(pad)
window.show()
began = []
hangwatch.mouse_held = lambda: bool(began) and time.monotonic() - began[0] < held_s
real = dragging.run

def run(drag, source):
    began.append(time.monotonic())
    real(drag, source)
    print(f"over {time.monotonic() - began[0]:.2f}", flush=True)
    QTimer.singleShot(50, lambda: os._exit(0 if not close or not window.isVisible() else 4))
dragging.run = run
hwnd = int(window.winId())
at = pad.mapTo(window, pad.rect().center())
dpr = window.devicePixelRatioF()

def flick():
    def post(message, buttons, dx):
        user32.PostMessageW(hwnd, message, buttons,
                            round(at.y() * dpr) << 16 | round((at.x() + dx) * dpr))
    post(0x201, 1, 0)                    # pressed
    for i in range(pulls):
        post(0x200, 1, 40 + i)           # pulled
    post(0x202, 0, 45)                   # let go
    if close:
        post(0x10, 0, 0)                 # WM_CLOSE: "End task", Alt+F4
QTimer.singleShot(300, flick)

def give_up():
    time.sleep(12)
    print("still dragging" if began else "no drag began", flush=True)
    os._exit(3)
threading.Thread(target=give_up, daemon=True).start()
app.exec()
"""


def _flick(tmp_path, pulls, held_s=0.0, close=False):
    env = {**os.environ, "QT_QPA_PLATFORM": "windows",
           "APPDATA": str(tmp_path), "LOCALAPPDATA": str(tmp_path),
           "ONIONBOARD_NO_STATS": "1", "PYTHONPATH": str(ROOT)}
    out = subprocess.run([sys.executable, "-c", CHILD, str(pulls), str(held_s),
                          "close" if close else ""], cwd=ROOT, env=env, timeout=60,
                         capture_output=True, text=True, creationflags=0x08000000)
    if out.returncode == 5:
        pytest.skip("this session can't make a desktop")
    assert out.returncode == 0, out.stdout + out.stderr
    return float(out.stdout.split("over ")[1].split()[0])


@pytest.mark.parametrize("pulls", [1, 2], ids=["qt-waits", "windows-waits"])
def test_a_drag_begun_with_the_button_up_ends(tmp_path, pulls):
    """One pull: Qt waits for another mouse move. Two: Windows' drag began, and waits for
    a button to change."""
    assert _flick(tmp_path, pulls) < 5


def test_a_drag_held_still_goes_on_until_the_button_is_let_go(tmp_path):
    assert _flick(tmp_path, 2, held_s=2.0) >= 2.0


def test_a_window_asked_to_close_in_such_a_drag_closes(tmp_path):
    assert _flick(tmp_path, 1, close=True) < 5
