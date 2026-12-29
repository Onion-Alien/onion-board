"""A page that scrolls, its content the same width with or without its scroll bar."""
from __future__ import annotations

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QScrollArea, QWidget


class SteadyScroll(QScrollArea):
    """Keeps the scroll bar's room free while everything fits, in its page's right margin
    (`gap` px, and the bar's width while that's hidden), so nothing moves sideways as the
    bar comes or goes. The page needs a layout; that margin is this class's to set."""

    def __init__(self, gap: int = 8):
        super().__init__()
        self._gap = gap

    def setWidget(self, widget: QWidget):
        super().setWidget(widget)
        self._keep_room(0)

    def kept(self) -> int:
        """The room kept for the bar now (0 while it shows)."""
        page = self.widget()
        lay = page.layout() if page is not None else None
        return lay.contentsMargins().right() - self._gap if lay is not None else 0

    def _keep_room(self, taken: int):
        """`taken`: what the bar has of the area's width."""
        page = self.widget()
        lay = page.layout() if page is not None else None
        if lay is None:
            return
        m = lay.contentsMargins()
        m.setRight(self._gap + max(0, self.verticalScrollBar().sizeHint().width() - taken))
        if m != lay.contentsMargins():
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
        if event.type() == QEvent.Type.StyleChange:   # the bar's width can be another
            self._keep_room(self.width() - self.viewport().width())
