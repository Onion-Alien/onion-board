"""A title's label: room above its letters for the accents of capitals."""
from __future__ import annotations

import math

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QFontMetricsF, QTextLayout
from PySide6.QtWidgets import QLabel

PLAIN = "Hfl(|"   # as high as a title without accents gets
ROOM = ("<div style='font-size:1px; line-height:{}px; -qt-line-height-type:fixed'>&nbsp;</div>"
        "<div>{}</div>")   # an empty line as high as the room (it keeps the title's alignment)


class TitleText(QLabel):
    """A title, with the room its letters need above them. Bahnschrift draws the accents
    of capitals higher than the height it gives (at 13 pt the dots of Ä 3 px, the marks
    of a Vietnamese Ế 6), and a label just as tall as its text cut them off
    ("Anderungen"). A title without any has no room added."""

    def __init__(self, text: str = "", rich: bool = False):
        super().__init__()
        self._said, self._room = "", 0
        if rich:
            self.setTextFormat(Qt.TextFormat.RichText)
        self.setText(text)

    def text(self) -> str:
        return self._said   # (as given: a rich title's own is wrapped, _make_room)

    def setText(self, text: str) -> None:   # noqa: N802 - Qt API
        self._said, self._room = text, 0
        super().setText(text)
        self._make_room()

    def changeEvent(self, ev):   # noqa: N802 - Qt API
        super().changeEvent(ev)
        if ev.type() == QEvent.Type.FontChange:   # (the style sheet's, or a theme's own)
            self._make_room()

    def _over(self) -> int:
        """How far its letters stick out of the top of their line, in px."""
        fm = QFontMetricsF(self.font(), self)   # (whole px hide the grave of an ò)
        top = -fm.tightBoundingRect(self._said).top()
        if top <= -fm.tightBoundingRect(PLAIN).top():
            return 0
        # the line as it's laid out: another alphabet's font (Arabic, Korean) already
        # makes it taller than Bahnschrift's
        layout = QTextLayout(self._said, self.font())
        layout.beginLayout()
        line = layout.createLine()
        layout.endLayout()
        return max(0, math.ceil(top - line.ascent()) + 1)   # (+ 1: an accent's faint edge)

    def _make_room(self) -> None:
        over = self._over() if self._said else 0
        if self.textFormat() != Qt.TextFormat.RichText:
            self.setContentsMargins(0, over, 0, 0)
        elif over != self._room:
            # Qt cuts rich text off at the margins too, so the room is in the text (Qt
            # leaves out a margin above its first paragraph)
            self._room = over
            super().setText(ROOM.format(over, self._said) if over else self._said)
