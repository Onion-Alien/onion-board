"""Runs a drag (a pad, a program's card, a tile) so it can't take the app down.

QDrag.exec() only comes back once the mouse button is let go. The app goes on meanwhile:
a program that closes takes its card away, a board is filled again, the app is asked to
quit. Qt doesn't expect the dragged widget or its window to go in the middle of that: it
goes on using the QDrag that went with its widget, and tells a window that's gone that
the button was let go. Both ended the app with an access violation.

It can also never come back. A quick press, pull and release while the app is busy (just
started) is handled late, with the button already up: Qt then waits for the next mouse
move over the window, or Windows' drag for a button to change, and the window is frozen
meanwhile. _LetGo ends such a drag.
"""
from __future__ import annotations

import sys
import threading

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QDrag, QGuiApplication
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid as qt_valid

from soundboard.core.diagnostics import hangwatch

LET_GO_S = 0.5    # the button up this long and the drag still on: it won't end by itself
LOOK_S = 0.1      # how often it looks
WM_MOUSEMOVE = 0x0200


def _cancel(hwnd: int):
    """End the drag now (from any thread). QDrag.cancel() only sets a flag, read when the
    mouse next does something: a mouse that lies still needs the move posted too."""
    QDrag.cancel()
    if not hwnd or sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32")   # (its own: these argtypes are nobody else's)
    user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                    wintypes.LPARAM)
    user32.ScreenToClient.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
    at = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(at))   # where it really is: nothing lights up elsewhere
    user32.ScreenToClient(hwnd, ctypes.byref(at))
    user32.PostMessageW(hwnd, WM_MOUSEMOVE, 0, (at.y & 0xFFFF) << 16 | at.x & 0xFFFF)


class _LetGo:
    """Ends a drag that goes on although no mouse button is down (see above). On a thread:
    the window's own timers don't run while a drag waits for the mouse."""

    def __init__(self, hwnd: int):
        self._hwnd = hwnd
        self._over = threading.Event()

    def __enter__(self):
        if self._hwnd:
            try:
                threading.Thread(target=self._watch, name="drag-let-go", daemon=True).start()
            except (RuntimeError, MemoryError):   # Windows gives no thread: as without it
                pass

    def __exit__(self, *_exc):
        self._over.set()

    def _watch(self):
        up = 0.0
        while not self._over.wait(LOOK_S):
            up = 0.0 if hangwatch.mouse_held() else up + LOOK_S
            if up >= LET_GO_S:
                _cancel(self._hwnd)
                up = 0.0   # still on after as long again (a slow drop): once more


class _CloseLater(QObject):
    """The dragged widget's window asked to close: the drag ends first, then it closes."""

    def __init__(self, hwnd: int):
        super().__init__()
        self.asked = False
        self._hwnd = hwnd

    def eventFilter(self, _window, event):
        if event.type() != QEvent.Type.Close:
            return False
        self.asked = True
        event.ignore()
        _cancel(self._hwnd)
        return True


def run(drag: QDrag, source: QWidget) -> None:
    """Drag `drag` (made with `source`, which it's dragged from) to where it's dropped.
    `source` may be gone when this returns."""
    # not its widget's child any more: deleted with it, Windows' drag was left with nothing
    drag.setParent(QCoreApplication.instance())
    source.destroyed.connect(QDrag.cancel, Qt.ConnectionType.DirectConnection)
    window = source.window()
    # (its handle: only Windows' drags get stuck, and winId() makes one where there's none)
    hwnd = int(window.winId()) if QGuiApplication.platformName() == "windows" else 0
    later = _CloseLater(hwnd)
    window.installEventFilter(later)
    try:
        with hangwatch.dragging(), _LetGo(hwnd):   # a held drag isn't a freeze
            drag.exec(Qt.DropAction.MoveAction)
    finally:
        if qt_valid(source):
            source.destroyed.disconnect(QDrag.cancel)
        if qt_valid(window):
            window.removeEventFilter(later)
            if later.asked:
                QTimer.singleShot(0, window, window.close)
