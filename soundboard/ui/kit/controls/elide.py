"""One-line labels and clickable names that fit their available width."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QPainter, QPalette
from PySide6.QtWidgets import QLabel, QPushButton, QSizePolicy, QStyle, QStyleOptionButton

from soundboard.ui.kit.visuals.pixels import snap_to_pixels
from soundboard.ui.kit.plaintext import plain_tip


class NameButton(QPushButton):
    """A row's name: the whole name, cut with "…" once, at the width the row really
    gives it (it was cut to a width worked out ahead, ~50 px short of the room there
    was). Its whole name is its tooltip."""

    def __init__(self, text: str):
        super().__init__()
        self.full = text
        self.setObjectName("chipname")
        self.setToolTip(plain_tip(text))   # a sound's name: web / board text
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._fit()

    def set_name(self, text: str):
        """Another name (the sound was renamed)."""
        if text != self.full:
            self.full = text
            self.setToolTip(plain_tip(text))
            self._fit()

    def sizeHint(self) -> QSize:
        return QSize(0, super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())

    def _fit(self):
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        # inside the style sheet's padding
        room = self.style().subElementRect(QStyle.SubElement.SE_PushButtonContents,
                                           opt, self).width()
        fm = self.fontMetrics()
        text = fm.elidedText(self.full, Qt.TextElideMode.ElideRight, max(room, 0))
        # Some fonts reserve more space for the ellipsis than its actual advance.
        # Ask Qt for the next grapheme and keep it only when it still fits.
        if text != self.full and fm.horizontalAdvance(text) < room:
            longer = fm.elidedText(self.full, Qt.TextElideMode.ElideRight, room + 2)
            if fm.horizontalAdvance(longer) <= room:
                text = longer
        self.setText(text.replace("&", "&&"))   # "R&B", not "RB"

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()


class ElideLabel(QLabel):
    """A one-line label that shrinks with its box and ends in … when the text doesn't fit."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())

    def sizeHint(self) -> QSize:
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 2,
                     super().sizeHint().height())

    def paintEvent(self, _e):
        p = QPainter(self)
        snap_to_pixels(p)
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width())
        self.style().drawItemText(p, self.rect(),
                                  int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                                  self.palette(), self.isEnabled(), text,
                                  QPalette.ColorRole.WindowText)
        p.end()
