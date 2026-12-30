"""The sounds an autoplay plays next: Up next's list (ui/player/upnext.py) for it, opened
from its card. The row over the player shows them too (PlaybackControl._up_next_items)."""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import QWidget
from shiboken6 import isValid as qt_valid

from soundboard.core.reports import usage
from soundboard.features.autoplay.model import Autoplay
from soundboard.features.autoplay.runner import Runner
from soundboard.ui.player.upnext import UpNextPopup, Waiting


def coming_items(run: Runner, a: Autoplay, q: tuple[str, ...], again: Callable[[], object],
                 group: str = "") -> list[Waiting]:
    """The rows of `q`, what `a` plays next, the first one first. `again`: a row was
    dragged on a list that has changed since, so it's shown as it is."""
    meta = run.mw.meta
    return [Waiting(
        m.name if (m := meta(sid)) else sid,
        lambda __=False, s=sid: run.mw.playctl.select(s),
        lambda __=False, i=i: run.drop_coming(a, i, q),
        lambda __=False, i=i: run.play_coming(a, i, q),
        lambda to, i=i: run.move_coming(a, i, to, q) or again(),
        group) for i, sid in enumerate(q)]


class ComingList:
    """One pop-up for all of them: it shows one autoplay's sounds at a time."""

    def __init__(self, run: Runner):
        self.run = run
        self.popup: UpNextPopup | None = None
        self.a: Autoplay | None = None
        self._shown: tuple[str, ...] = ()
        run.changed.connect(self.refresh)

    def open(self, a: Autoplay, anchor: QWidget):
        if not self.run.coming(a):
            return
        usage.used("autoplay-upnext-opened")
        if self.popup is None:
            self.popup = UpNextPopup(self.run.mw)
        self.a = a
        self.popup.open_at(anchor, self._items(a), a.name)

    def refresh(self):
        pop, a = self.popup, self.a
        if pop is None or a is None or not qt_valid(pop) or not pop.isVisible():
            return
        now = tuple(self.run.coming(a))
        if not now:
            pop.close()
        elif now != self._shown:   # (a row being dragged stays in the hand)
            pop.show_items(self._items(a), a.name)

    def _again(self):
        if self.popup is not None and self.a is not None:
            self.popup.show_items(self._items(self.a), self.a.name)

    def _items(self, a: Autoplay) -> list[Waiting]:
        self._shown = tuple(self.run.coming(a))
        return coming_items(self.run, a, self._shown, self._again)
