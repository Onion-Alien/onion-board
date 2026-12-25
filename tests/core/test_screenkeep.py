"""win/screenkeep: Windows without any monitor for a moment mustn't take Qt's screens
(the next window made then ended the app: "Cannot create window: no screens available")."""
import os
import platform
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent

# A hidden app (nothing is ever shown): Windows' list of monitors is made empty for this
# process, and the message Windows sends at a monitor change goes to Qt's window.
APP = r'''
import ctypes, sys, time
from ctypes import wintypes as wt
from PySide6.QtWidgets import QApplication, QWidget
app = QApplication([])
from soundboard.win import screenkeep
if "keep" in sys.argv:
    assert screenkeep.install()
before = [s.name() for s in app.screens()]
assert before
w = QWidget(); w.winId()
u, k = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
k.VirtualProtect.argtypes = (ctypes.c_void_p, ctypes.c_size_t, wt.DWORD, ctypes.c_void_p)
addr = ctypes.cast(u.EnumDisplayMonitors, ctypes.c_void_p).value
old = wt.DWORD()
assert k.VirtualProtect(addr, 8, 0x40, ctypes.byref(old))
real = ctypes.string_at(addr, 6)
hwnd = screenkeep._observer(screenkeep._user32())
assert hwnd
def change():
    if "setting" in sys.argv:
        u.SendMessageW(wt.HWND(int(w.winId())), 0x1A, 0, 0)
    else:
        for msg in (0x7E, 0x1A):
            u.SendMessageW(wt.HWND(hwnd), msg, 32, 0)
    app.processEvents()
ctypes.memmove(addr, b"\xb8\x01\x00\x00\x00\xc3", 6)   # mov eax, 1; ret
change()
if "keep" in sys.argv:   # (each change of the screens is counted once, for freeze reports)
    assert screenkeep.changes_within(30) == (0 if "setting" in sys.argv else 1)
print("screens", len(app.screens()), flush=True)
x = QWidget(); x.winId()
print("made", flush=True)
assert w.screen() is not None and [s.name() for s in app.screens()] == before
ctypes.memmove(addr, real, 6)
assert screenkeep._kept["timer"].isActive()
end = time.monotonic() + 10
while screenkeep._kept["timer"].isActive() and time.monotonic() < end:
    app.processEvents()
    time.sleep(0.02)
assert not screenkeep._kept["timer"].isActive()          # it saw the monitor come back
change()
assert [s.name() for s in app.screens()] == before
screenkeep.uninstall()
assert not screenkeep._kept
change()
assert [s.name() for s in app.screens()] == before       # Qt's own again
print("done", flush=True)
'''


# The monitors go between screenkeep's look and Qt's own count: its look still finds one,
# so the message reaches Qt, and Qt's count finds none. Qt gets Windows' "WinDisc"
# stand-in for its count instead, keeps its screens, and drops the stand-in once a
# monitor is back.
RACE = r'''
import ctypes, sys
from ctypes import wintypes as wt
from PySide6.QtWidgets import QApplication, QWidget
app = QApplication([])
from soundboard.win import screenkeep
assert screenkeep.install()
before = [s.name() for s in app.screens()]
assert before
w = QWidget(); w.winId()
u, k = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
k.VirtualProtect.argtypes = (ctypes.c_void_p, ctypes.c_size_t, wt.DWORD, ctypes.c_void_p)
addr = ctypes.cast(u.EnumDisplayMonitors, ctypes.c_void_p).value
old = wt.DWORD()
assert k.VirtualProtect(addr, 8, 0x40, ctypes.byref(old))
real = ctypes.string_at(addr, 6)
hwnd = screenkeep._observer(screenkeep._user32())
screenkeep._monitors = lambda _u: 1   # its look was a moment too early
def change():
    target = int(w.winId()) if "setting" in sys.argv else hwnd
    u.SendMessageW(wt.HWND(target), 0x1A if "setting" in sys.argv else 0x7E, 32, 0)
    app.processEvents()
ctypes.memmove(addr, b"\xb8\x01\x00\x00\x00\xc3", 6)   # mov eax, 1; ret: no monitor
change()
print("screens", len(app.screens()), flush=True)
x = QWidget(); x.winId()
print("made", flush=True)
names = [s.name() for s in app.screens()]
assert names == [*before, "WinDisc"], names
assert app.primaryScreen().name() == before[0] and w.screen().name() in before
assert screenkeep.status()["stood_in"] == 1
ctypes.memmove(addr, real, 6)   # a monitor is back
change()
assert [s.name() for s in app.screens()] == before
screenkeep.uninstall()
change()
assert [s.name() for s in app.screens()] == before       # Qt's own count again
print("done", flush=True)
'''


def run(*args, script=APP):
    env = {**os.environ, "QT_QPA_PLATFORM": "windows", "PYTHONPATH": str(ROOT)}
    return subprocess.run([sys.executable, "-c", script, *args], env=env, cwd=ROOT,
                          timeout=60, capture_output=True, text=True,
                          creationflags=0x08000000)


windows_only = pytest.mark.skipif(
    sys.platform != "win32" or platform.machine().upper() != "AMD64", reason="Windows x64 only")


@windows_only
def test_no_monitor_for_a_moment_keeps_qts_screens():
    r = run("keep")
    assert "done" in r.stdout and r.returncode == 0, r.stdout + r.stderr[-2000:]


@windows_only
def test_settingchange_on_a_window_also_keeps_qts_screens():
    """WM_SETTINGCHANGE goes to every top-level Qt window (QWindowsContext::windowsProc),
    not just Qt's hidden observer window."""
    r = run("keep", "setting")
    assert "done" in r.stdout and r.returncode == 0, r.stdout + r.stderr[-2000:]


@windows_only
@pytest.mark.parametrize("message", ["display", "setting"])
def test_monitors_gone_after_its_look_still_keep_qts_screens(message):
    """Users' 2.11 crash reports: "Cannot create window: no screens available" with the
    messages already held back. Qt's own count is what must never come back empty."""
    r = run(message, script=RACE)
    assert "done" in r.stdout and r.returncode == 0, r.stdout + r.stderr[-2000:]


@windows_only
def test_without_it_qt_loses_them():
    """What the tests above are for: Qt on its own drops every screen and dies at the
    next window on either WM_DISPLAYCHANGE or WM_SETTINGCHANGE."""
    for extra in ((), ("setting",)):
        r = run(*extra)
        assert "screens 0" in r.stdout and "made" not in r.stdout, r.stdout + r.stderr[-2000:]


def test_offscreen_it_does_nothing(qapp):
    from soundboard.win import screenkeep
    assert screenkeep.install() is False
