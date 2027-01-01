"""One window size turning into another in one screen frame.

Windows shows a window at its new size at once, with the old picture in its corner (or
twice, going to Full size) over a black or white hole, until Qt has laid out and painted
the new one: 2 to 5 frames of a broken window. So a picture of the window as it was stays
on screen, exactly over it, while the real one changes size and paints hidden (cloaked,
which leaves it the focus); then the two are swapped.

Windows' own ways too (a double-click on the title bar, its Maximise button, Win+arrows,
snapping): MainWindow.nativeEvent passes every message to `coming`, which hears of the new
size just before the window takes it (WM_WINDOWPOSCHANGING). WindowSizes and
FitControl.grow_to_board change it themselves, with `run`. Dragging an edge is
livesize.py's. Everything here runs on the UI thread."""
from __future__ import annotations

import ctypes
import logging
import sys
from collections.abc import Callable
from ctypes import wintypes
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer

from soundboard.ui.window.appearance.livesize import _user32
from soundboard.win import screenkeep, shellicon, stillwindow

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

log = logging.getLogger(__name__)

TURNS = 2       # event loop turns for Windows' messages about the new size, before the swap
MAX_MS = 500    # the real window is back by then, whatever happened
STEP_PX = 40    # a size this much bigger or smaller at once isn't an edge being dragged
WM_WINDOWPOSCHANGING = 0x0046
_NO_SIZE, _HIDES = 0x0001, 0x0080   # SWP_NOSIZE, SWP_HIDEWINDOW
_MSG_ID = wintypes.MSG.message.offset if sys.platform == "win32" else 0


class _WindowPos(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("after", wintypes.HWND), ("x", ctypes.c_int),
                ("y", ctypes.c_int), ("cx", ctypes.c_int), ("cy", ctypes.c_int),
                ("flags", wintypes.UINT)]


def _new_size(message) -> bool:
    """From nativeEvent: Windows is about to give the window quite another size (not
    minimise it, bring it back from there, or show or hide it). Every Windows message
    passes here: one read of its id."""
    if (sys.platform != "win32" or ctypes.c_uint.from_address(int(message) + _MSG_ID).value
            != WM_WINDOWPOSCHANGING):
        return False
    msg = wintypes.MSG.from_address(int(message))
    pos = _WindowPos.from_address(msg.lParam)
    if pos.flags & (_NO_SIZE | _HIDES):
        return False
    user, now = _user32(), wintypes.RECT()
    hwnd = wintypes.HWND(msg.hWnd)
    if (pos.x <= -32000 or not user.IsWindowVisible(hwnd) or user.IsIconic(hwnd)
            or not user.GetWindowRect(hwnd, ctypes.byref(now))):
        return False
    if now.left <= -32000:   # (back from minimised)
        return False
    return (abs(pos.cx - (now.right - now.left)) >= STEP_PX
            or abs(pos.cy - (now.bottom - now.top)) >= STEP_PX)


class SizeSwap(QObject):
    """The size changes of one MainWindow."""

    def __init__(self, mw: MainWindow):
        super().__init__(mw)
        self.mw = mw
        self._still: stillwindow.StillWindow | None = None
        self._turns = 0
        self._late = QTimer(self, singleShot=True, interval=MAX_MS)
        self._late.timeout.connect(self._swap)
        self._changing = False   # `run` is at it: `coming` hears of its size too

    def coming(self, message) -> None:
        """From nativeEvent: a size Windows gives the window by itself goes unseen too."""
        if (not _new_size(message) or self._changing or self._still is not None
                or self.mw.liveresize.sized or not shellicon._native()):
            return
        # held by its title bar and dragged off maximised or snapped: no edge is moving,
        # so it's laid out for its new size at once, not when it's let go
        self.mw.liveresize.drag(False)
        # Windows can resize us while it is switching displays. Even asking the
        # compositor for the old frame can block before the safety timer starts.
        if screenkeep.changes_within(1.0):
            return
        try:
            self._hide_behind_picture()
        except (OSError, AttributeError):
            log.debug("no picture to change size behind", exc_info=True)
            return
        self._turns = TURNS
        QTimer.singleShot(0, self, self._turn)

    def run(self, change: Callable[[], None]) -> None:
        """Do `change` (it gives the window another size) behind the picture."""
        self._swap()   # (one still going: picked twice)
        mw = self.mw
        if shellicon._native() and mw.isVisible() and not mw.isMinimized():
            try:
                stillwindow.next_frame()   # (the menu it was picked from is off the screen)
                self._hide_behind_picture()
            except (OSError, AttributeError):   # the size still changes, less smoothly
                log.debug("no picture to change size behind", exc_info=True)
        self._changing = True
        try:
            change()
        except BaseException:
            self._swap()
            raise
        finally:
            self._changing = False
        if self._still is not None:
            self._turns = TURNS
            QTimer.singleShot(0, self, self._turn)

    def _hide_behind_picture(self) -> None:
        hwnd = int(self.mw.winId())
        self._still = stillwindow.StillWindow(hwnd)
        self._late.start()
        # Windows' own grow / shrink animation off meanwhile: it played on after the swap
        stillwindow.set_attribute(hwnd, stillwindow.NO_TRANSITIONS, True)
        stillwindow.next_frame()
        stillwindow.next_frame()   # the picture is on screen: now the window can go
        shellicon.cloak(self.mw, True)

    def _turn(self) -> None:
        if self._still is None:
            return
        self._turns -= 1
        if self._turns > 0:
            QTimer.singleShot(0, self, self._turn)
            return
        self.mw.repaint()
        self._swap()

    def _swap(self) -> None:
        """The real window back, the picture gone, both in the same frame."""
        still, self._still = self._still, None
        if still is None:
            return
        self._late.stop()
        stillwindow.next_frame()   # (a whole frame's time for the two calls below)
        shellicon.cloak(self.mw, False)
        still.close()
        stillwindow.set_attribute(int(self.mw.winId()), stillwindow.NO_TRANSITIONS, False)
