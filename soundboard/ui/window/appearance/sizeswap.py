"""One window size turning into another in one screen frame.

Windows shows a window at its new size at once, with the old picture in its corner (or
twice, going to Full size) over a black or white hole, until Qt has laid out and painted
the new one: 2 to 5 frames of a broken window. So a picture of the window as it was stays
on screen, exactly over it, while the real one changes size and paints hidden (cloaked,
which leaves it the focus); then the two are swapped.

WindowSizes and FitControl.grow_to_board use it; everything here runs on the UI thread."""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer

from soundboard.win import shellicon, stillwindow

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

log = logging.getLogger(__name__)

TURNS = 2       # event loop turns for Windows' messages about the new size, before the swap
MAX_MS = 500    # the real window is back by then, whatever happened


class SizeSwap(QObject):
    """The size changes of one MainWindow."""

    def __init__(self, mw: MainWindow):
        super().__init__(mw)
        self.mw = mw
        self._still: stillwindow.StillWindow | None = None
        self._turns = 0
        self._late = QTimer(self, singleShot=True, interval=MAX_MS)
        self._late.timeout.connect(self._swap)

    def run(self, change: Callable[[], None]) -> None:
        """Do `change` (it gives the window another size) behind the picture."""
        self._swap()   # (one still going: picked twice)
        mw = self.mw
        if shellicon._native() and mw.isVisible() and not mw.isMinimized():
            try:
                self._hide_behind_picture()
            except (OSError, AttributeError):   # the size still changes, less smoothly
                log.debug("no picture to change size behind", exc_info=True)
        try:
            change()
        except BaseException:
            self._swap()
            raise
        if self._still is not None:
            self._turns = TURNS
            QTimer.singleShot(0, self, self._turn)

    def _hide_behind_picture(self) -> None:
        hwnd = int(self.mw.winId())
        stillwindow.next_frame()   # (the menu it was picked from is off the screen by now)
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
