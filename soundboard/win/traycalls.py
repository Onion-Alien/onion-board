"""Tray notifications and icon changes that never wait for a hung Explorer.

Every change to a tray icon is a message to Explorer that Windows waits for. With
Explorer hung, one tray.showMessage() took 21 s here, and as Qt keeps Python's lock over
it, every thread of the app stood still, the sound's too. So Explorer is asked first, on
a thread of its own, whether it answers; only then is the tray touched, on the UI thread.
While it doesn't answer it's asked again for a while, then the change is dropped."""
from __future__ import annotations

import logging
import sys
import time
from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QSystemTrayIcon
from shiboken6 import isValid as qt_valid

from soundboard.core.runtime.pollthread import PollThread

log = logging.getLogger(__name__)

ANSWER_MS = 1000    # Explorer's tray has this long to answer
RETRY_S = 2.0       # it didn't: asked again this much later...
GIVE_UP_S = 20.0    # ...until this long after the change was wanted
WM_NULL, SMTO_ABORTIFHUNG = 0x0000, 0x0002


class _Back(QObject):
    answered = Signal(object)

    def __init__(self):
        super().__init__()
        # (queued: emitted on the asking thread, run on this one, the UI's)
        self.answered.connect(lambda fn: fn(), Qt.ConnectionType.QueuedConnection)


_asker = PollThread("tray-asker")
_back: _Back | None = None


def explorer_answers(timeout_ms: int = ANSWER_MS) -> bool:
    """Explorer's tray handles its messages (or there's none: nothing to wait for).
    Waits up to timeout_ms without Python's lock: not on the UI thread."""
    if sys.platform != "win32":
        return True
    import ctypes
    from ctypes import wintypes
    u32 = ctypes.WinDLL("user32")
    u32.FindWindowW.restype = wintypes.HWND
    u32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
    u32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
    u32.SendMessageTimeoutW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                        wintypes.LPARAM, wintypes.UINT, wintypes.UINT,
                                        ctypes.c_void_p)
    tray = u32.FindWindowW("Shell_TrayWnd", None)
    if not tray:
        return True
    out = ctypes.c_size_t()
    return bool(u32.SendMessageTimeoutW(tray, WM_NULL, 0, 0, SMTO_ABORTIFHUNG, timeout_ms,
                                        ctypes.byref(out)))


def run(tray: QSystemTrayIcon, change: Callable[[], object]) -> None:
    """change() on the UI thread once Explorer answers, if `tray` is still there then.
    Call it on the UI thread. Without Windows' tray (another system, tests): right away."""
    global _back
    if QGuiApplication.instance() is None or QGuiApplication.platformName() != "windows":
        change()
        return
    if _back is None:
        _back = _Back()
    back, until = _back, time.monotonic() + GIVE_UP_S

    def still():
        if qt_valid(tray):
            change()

    def ask():
        while not explorer_answers():
            if time.monotonic() >= until:
                log.info("Explorer doesn't answer: a change to the tray icon was left out")
                return
            time.sleep(RETRY_S)
        back.answered.emit(still)
    _asker.run(ask)


def say(tray: QSystemTrayIcon, title: str, body: str,
        icon: QSystemTrayIcon.MessageIcon = QSystemTrayIcon.MessageIcon.Information,
        ms: int = 10_000) -> None:
    """tray.showMessage(), as run()."""
    run(tray, lambda: tray.showMessage(title, body, icon, ms))
