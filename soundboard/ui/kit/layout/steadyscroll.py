"""A page that scrolls, its content the same width with or without its scroll bar."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QMargins
from PySide6.QtWidgets import QScrollArea, QWidget


def sided(w: QWidget, start: int, top: int, end: int, bottom: int) -> QMargins:
    """Margins by reading side: a layout's own are the real left and right, and the scroll
    bar is at the reading end (on the left in Arabic)."""
    if w.isRightToLeft():
        start, end = end, start
    return QMargins(start, top, end, bottom)


class SteadyScroll(QScrollArea):
    """Keeps the scroll bar's room free while everything fits, in its page's margin on the
    bar's side (`gap` px, and the bar's width while that's hidden), so nothing moves
    sideways as the bar comes or goes. The page needs a layout, its margins given as for
    left to right; the two at the sides are this class's to set."""

    def __init__(self, gap: int = 8):
        super().__init__()
        self._gap = gap
        self._start = 0   # the page's margin on the other side

    def setWidget(self, widget: QWidget):
        super().setWidget(widget)
        if (lay := widget.layout()) is not None:
            self._start = lay.contentsMargins().left()
        self._keep_room(0)

    def kept(self) -> int:
        """The room kept for the bar now (0 while it shows)."""
        page = self.widget()
        lay = page.layout() if page is not None else None
        if lay is None:
            return 0
        m = lay.contentsMargins()
        return (m.left() if self.isRightToLeft() else m.right()) - self._gap

    def _keep_room(self, taken: int):
        """`taken`: what the bar has of the area's width."""
        page = self.widget()
        lay = page.layout() if page is not None else None
        if lay is None:
            return
        was = lay.contentsMargins()
        room = self._gap + max(0, self.verticalScrollBar().sizeHint().width() - taken)
        m = sided(self, self._start, was.top(), room, was.bottom())
        if m != was:
            lay.setContentsMargins(m)

    def resizeEvent(self, event):
        # Qt sends this for the viewport, so also as the bar comes and goes: the margin
        # changes before the page is laid out at its new width
        self._keep_room(self.width() - event.size().width())
        super().resizeEvent(event)
        # As the bar goes, Qt has widened the page before this: its size stays, and the new
        # margin waited for the next event. A paint before that drew it all 10 px too wide.
        page = self.widget()
        lay = page.layout() if page is not None else None
        if lay is not None:
            lay.activate()

    def changeEvent(self, event):
        super().changeEvent(event)
        # (the bar's width can be another, or its side)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.LayoutDirectionChange):
            self._keep_room(self.width() - self.viewport().width())
