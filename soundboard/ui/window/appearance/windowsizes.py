"""App size in Bun's menu: the window's ready-made sizes. Its top left corner stays where
it is, so one size turns into another in place. Where a bigger size has to move to stay on
the screen, the corner it came from is kept for the next one, until the window is moved.

AboutControl makes one ``WindowSizes``; everything here runs on the UI thread."""
from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import wintypes
from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint, QRect, QSize

from soundboard.i18n import _
from soundboard.ui.kit.layout import fit, responsive
from soundboard.ui.window.appearance.sizeswap import SizeSwap

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

log = logging.getLogger(__name__)

FULL = "full"
SIZES = {   # besides Full size (this screen, maximized); "normal" is the window's first size
    "small": QSize(800, 600),
    "mini": QSize(380, 260),    # the mini player with a row or two of pads
    "phone": QSize(390, 760),   # the mini player, tall
}
NEAR_PX = 2   # a size this close is that size (rounding at 125 %, 150 %)


class WindowSizes:
    """The ready-made sizes of one MainWindow."""

    def __init__(self, mw: MainWindow):
        self.mw = mw
        self._corner: QPoint | None = None   # where the user had the window's corner...
        self._put: QPoint | None = None      # ...and where the last size put it
        self.swap = SizeSwap(mw)

    def names(self) -> list[tuple[str, str]]:
        return [(FULL, _("Full size")), ("normal", _("Normal size")), ("small", _("Small size")),
                ("mini", _("Mini size")), ("phone", _("Phone size"))]

    def size(self, key: str) -> QSize:
        """`key`'s size, no bigger than the window's screen has room for."""
        from soundboard.ui.window.mainwindow import FRAME_ROOM, FRAME_SIDES, start_size
        screen = fit.screen_of(self.mw)
        if key == "normal":
            return QSize(*start_size(screen))
        room = fit.screen_room(self.mw).size() - QSize(FRAME_SIDES, FRAME_ROOM)
        return SIZES[key].boundedTo(room).expandedTo(responsive.MIN_SIZE)

    def current(self) -> str:
        """The size the window has now, "" for one of the user's own."""
        mw = self.mw
        if mw.isMaximized() or mw.isFullScreen():
            return FULL
        for key in ("normal", *SIZES):
            off = self.size(key) - mw.size()
            if abs(off.width()) <= NEAR_PX and abs(off.height()) <= NEAR_PX:
                return key
        return ""

    def _normal(self) -> QRect:
        mw = self.mw
        return mw.normalGeometry() if mw.isMaximized() or mw.isFullScreen() else mw.geometry()

    def point(self) -> QPoint:
        """The corner the next size starts from: the window's, or the one it had before
        a size had to move it, if it hasn't been moved since."""
        at = self._normal().topLeft()
        return self._corner if self._corner is not None and at == self._put else at

    def keep_point(self, corner: QPoint) -> None:
        """The window was just given a size: `corner` is where it came from."""
        self._corner, self._put = corner, self._normal().topLeft()

    def use(self, key: str) -> None:
        self.swap.run(lambda: self._use(key))

    def _use(self, key: str) -> None:
        mw = self.mw
        corner = self.point()
        if key == FULL:
            if not mw.isMaximized():
                mw.showMaximized()
        else:
            self._place(self._rect(corner, self.size(key)))
        self.keep_point(corner)

    def _rect(self, corner: QPoint, size: QSize) -> QRect:
        from soundboard.ui.window.mainwindow import _center_on_room, _clamp_window_to_room
        mw = self.mw
        room = fit.screen_room(mw)
        top = (mw.cfg.window_bounds or {}).get("top") or mw._window_frame_top()
        rect = QRect(corner, size)
        # maximized on another screen than the corner's: the middle of the one it's on
        place = _clamp_window_to_room if room.contains(corner) or not mw.isMaximized() \
            else _center_on_room
        return place(rect, room, responsive.MIN_SIZE, top)

    def _place(self, rect: QRect) -> None:
        mw = self.mw
        if mw.isMaximized() and _restore_to(mw, rect):
            return
        if mw.isMaximized() or mw.isFullScreen():
            mw.showNormal()
        mw.setGeometry(rect)


def _restore_to(mw: MainWindow, rect: QRect) -> bool:
    """Out of maximized straight to `rect`, in one step: showNormal and then a size showed
    the window at its old size in between. False: not done (not Windows, another screen)."""
    if sys.platform != "win32":
        return False
    old, screen = mw.normalGeometry(), fit.screen_of(mw)
    if screen is None or not screen.geometry().contains(old.topLeft()):
        return False
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetWindowPlacement.argtypes = (wintypes.HWND, ctypes.POINTER(_Placement))
    user.SetWindowPlacement.argtypes = (wintypes.HWND, ctypes.POINTER(_Placement))
    hwnd, p = wintypes.HWND(int(mw.winId())), _Placement()
    p.length = ctypes.sizeof(p)
    if not user.GetWindowPlacement(hwnd, ctypes.byref(p)):
        return False
    # moved and resized by the difference: its frame and the task bar's offset stay as
    # Windows has them
    k, r = screen.devicePixelRatio(), p.rcNormalPosition
    dx, dy = round((rect.x() - old.x()) * k), round((rect.y() - old.y()) * k)
    r.right += dx + round((rect.width() - old.width()) * k)
    r.bottom += dy + round((rect.height() - old.height()) * k)
    r.left += dx
    r.top += dy
    p.showCmd = 1   # SW_SHOWNORMAL
    if not user.SetWindowPlacement(hwnd, ctypes.byref(p)):
        log.info("App size: SetWindowPlacement failed (%d)", ctypes.get_last_error())
        return False
    return True


class _Placement(ctypes.Structure):
    _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT),
                ("showCmd", wintypes.UINT), ("ptMinPosition", wintypes.POINT),
                ("ptMaxPosition", wintypes.POINT), ("rcNormalPosition", wintypes.RECT)]
