"""The tray icon, its notifications and changes, that never wait for a hung Explorer.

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
UI_ANSWER_MS = 200     # asked on the window's own thread, as the app starts and closes
#                        (End task leaves about 0.4 s for all of the closing)
WM_NULL, SMTO_ABORTIFHUNG = 0x0000, 0x0002


class _Back(QObject):
    answered = Signal(object)

    def __init__(self):
        super().__init__()
        # (queued: emitted on the asking thread, run on this one, the UI's)
        self.answered.connect(lambda fn: fn(), Qt.ConnectionType.QueuedConnection)


_asker = PollThread("tray-asker")
_back: _Back | None = None
_coming: list[QSystemTrayIcon] = []   # show() waits for Explorer (the UI thread's)


def explorer_answers(timeout_ms: int = ANSWER_MS) -> bool:
    """Explorer's tray handles its messages (or there's none: nothing to wait for).
    Waits up to timeout_ms without Python's lock: not on the UI thread (bar UI_ANSWER_MS)."""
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


def _native() -> bool:
    return (QGuiApplication.instance() is not None
            and QGuiApplication.platformName() == "windows")


def run(tray: QSystemTrayIcon, change: Callable[[], object],
        give_up: Callable[[], bool] | None = None) -> None:
    """change() on the UI thread once Explorer answers, if `tray` is still there then.
    Asked until give_up() says so (without it: for GIVE_UP_S). Call it on the UI thread.
    Without Windows' tray (another system, tests): right away."""
    global _back
    if not _native():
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
            if give_up() if give_up is not None else time.monotonic() >= until:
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


def _waits(tray: QSystemTrayIcon) -> bool:
    return any(t is tray for t in _coming)


def show(tray: QSystemTrayIcon, look: Callable[[], object]) -> None:
    """look(), which gives the tray its picture and tooltip, and tray.show(), as the app
    starts. With Explorer hung these held the start for up to 28 s (Qt tells it of the first two
    as well, for an icon never shown): then they wait until it answers, however long that
    takes, as the icon is the way back to a hidden window."""
    if not _native() or explorer_answers(UI_ANSWER_MS):
        look()
        tray.show()
        return
    log.info("Explorer doesn't answer: the tray icon comes once it does")
    _coming.append(tray)

    def up():
        if _waits(tray):   # (the app isn't closing)
            _forget(tray)
            look()
            tray.show()
    run(tray, up, give_up=lambda: not (_waits(tray) and qt_valid(tray)))


def shown(tray: QSystemTrayIcon) -> bool:
    """Its icon is up, or on its way."""
    return _waits(tray) or tray.isVisible()


def _forget(tray: QSystemTrayIcon) -> None:
    _coming[:] = [t for t in _coming if t is not tray]


def hide_to_quit(tray: QSystemTrayIcon) -> None:
    """tray.hide() as the app closes, unless Explorer is hung: that held the quit for
    7-21 s with nothing saved yet. The icon of an app that has ended goes by itself, once
    Explorer is back and the mouse passes over it."""
    _forget(tray)
    if not _native() or explorer_answers(UI_ANSWER_MS):
        tray.hide()
    else:
        log.info("Explorer doesn't answer: closing without taking the tray icon down")
