"""Paint a fixed number of lines, eliding the last one when needed."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QPainter, QTextLayout
from PySide6.QtWidgets import QLabel, QSizePolicy

from soundboard.ui.kit.visuals.pixels import snap_to_pixels
from soundboard.ui.kit.plaintext import plain_tip


class ClampLabel(QLabel):
    """Text (bold by default) wrapped onto at most `lines` lines, the last ending in "…" when it
    doesn't fit (the full text in the tooltip). Always that tall, so cards in a row
    line up."""

    def __init__(self, text: str, lines: int = 2, bold: bool = True):
        super().__init__()
        self.full, self.lines = text, lines
        self._wrap: tuple = (None, [])   # (key, lines) from _wrapped()
        f = self.font()
        f.setBold(bold)
        self.setFont(f)
        self.setToolTip(plain_tip(text))
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._fit()

    def set_full(self, text: str, tip: str = ""):
        self.full = text
        self.setToolTip(plain_tip(tip or text))
        self.update()

    def _fit(self):
        self.setFixedHeight(self.fontMetrics().lineSpacing() * self.lines + 2)

    def changeEvent(self, e):
        # the theme's font comes with its style sheet, after __init__ (and changes with
        # the theme): sized by the font it had then, the last line lost its descenders
        super().changeEvent(e)
        if e.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._fit()

    def _wrapped(self) -> list[tuple[str, float]]:
        """The lines to draw and their tops. Kept by (text, width, font): a page of
        cards repaints on every hover and scroll, and wrapping is the slow part."""
        key = (self.full, self.width(), self.font().key(), self.lines)
        if self._wrap[0] == key:
            return self._wrap[1]
        fm = self.fontMetrics()
        if self.lines == 1:   # (one long word was a whole line to QTextLayout: cut, no "…")
            self._wrap = (key, [(fm.elidedText(self.full, Qt.TextElideMode.ElideRight,
                                               self.width()), 0.0)])
            return self._wrap[1]
        layout = QTextLayout(self.full, self.font())
        layout.beginLayout()
        y, shown = 0.0, []
        while len(shown) < self.lines:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(self.width())
            shown.append((line.textStart(), line.textLength(), y))
            y += fm.lineSpacing()
        layout.endLayout()
        out = []
        for i, (start, length, ly) in enumerate(shown):
            text = self.full[start:start + length].rstrip()
            if i == len(shown) - 1 and start + length < len(self.full):
                text = fm.elidedText(self.full[start:], Qt.TextElideMode.ElideRight, self.width())
            out.append((text, ly))
        self._wrap = (key, out)
        return out

    def _x(self, x: float, w: float) -> float:
        """Where something `w` wide, `x` in from where reading starts, is drawn."""
        return self.width() - x - w if self.isRightToLeft() else x

    def paintEvent(self, e):
        p = QPainter(self)
        snap_to_pixels(p)
        # (a name is read the way its own letters are: "Boo!", not "!Boo")
        p.setLayoutDirection(Qt.LayoutDirection.LayoutDirectionAuto)
        p.setPen(self.palette().color(self.foregroundRole()))
        p.setFont(self.font())
        fm = self.fontMetrics()
        for text, ly in self._wrapped():
            p.drawText(QPointF(self._x(0, fm.horizontalAdvance(text)), ly + fm.ascent()), text)
        p.end()
