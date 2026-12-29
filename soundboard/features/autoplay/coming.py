"""The sounds an autoplay plays next: Up next's list (ui/player/upnext.py) for it, opened
from its card and from its chip in the Now playing row."""
from __future__ import annotations

from PySide6.QtWidgets import QWidget
from shiboken6 import isValid as qt_valid

from soundboard.core.reports import usage
from soundboard.features.autoplay.model import Autoplay
from soundboard.features.autoplay.runner import Runner
from soundboard.ui.player.upnext import UpNextPopup, Waiting


class ComingList:
    """One pop-up for all of them: it shows one autoplay's sounds at a time."""

    def __init__(self, run: Runner):
        self.run = run
        self.popup: UpNextPopup | None = None
        self.a: Autoplay | None = None
        self.on_chip = False   # opened from the chip, which is remade as sounds come and go
        self._shown: tuple[str, ...] = ()
        run.changed.connect(self.refresh)

    def open(self, a: Autoplay, anchor: QWidget, on_chip: bool = False):
        if not self.run.coming(a):
            return
        usage.used("autoplay-upnext-opened")
        if self.popup is None:
            self.popup = UpNextPopup(self.run.mw)
        self.a, self.on_chip = a, on_chip
        self.popup.open_at(anchor, self._items(a), a.name)

    def chip_made(self, button: QWidget):
        """The chip was made again: an open list that hangs on it hangs on the new one."""
        if self.popup is not None and self.on_chip and self.popup.isVisible():
            self.popup._anchor = button

    def place(self):
        """The row its chip is in moved: an open list stays on it."""
        if self.popup is not None and self.popup.isVisible():
            self.popup._place()

    def refresh(self):
        pop, a = self.popup, self.a
        if pop is None or a is None or not qt_valid(pop) or not pop.isVisible():
            return
        now = tuple(self.run.coming(a))
        if not now:
            pop.close()
        elif now != self._shown:   # (a row being dragged stays in the hand)
            pop.show_items(self._items(a), a.name)

    def _again(self, done: bool):
        """A row was dragged on a list that has changed since: back as it is."""
        if not done and self.popup is not None and self.a is not None:
            self.popup.show_items(self._items(self.a), self.a.name)

    def _items(self, a: Autoplay) -> list[Waiting]:
        run, mw = self.run, self.run.mw
        q = self._shown = tuple(run.coming(a))
        out = []
        for i, sid in enumerate(q):
            m = mw.meta(sid)
            out.append(Waiting(
                m.name if m else sid,
                lambda __=False, s=sid: mw.playctl.select(s),
                lambda __=False, i=i: run.drop_coming(a, i, q),
                lambda __=False, i=i: run.play_coming(a, i, q),
                lambda to, i=i: self._again(run.move_coming(a, i, to, q))))
        return out
