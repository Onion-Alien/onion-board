"""The presets an empty Autoplay tab starts from: a tile for each, two by two."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QBoxLayout, QHBoxLayout, QVBoxLayout, QWidget

from soundboard.features.autoplay.parts import art
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.controls.titletext import TitleText
from soundboard.ui.kit.dialogs.modalframe import _MascotLabel
from soundboard.ui.kit.panels.panel import HoverCard, hint_label, icon_label

Align = Qt.AlignmentFlag
Dir = QBoxLayout.Direction


class SoundWave(QWidget):
    """Pair the mascot with a fading waveform on the preset picker."""

    def __init__(self):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(_MascotLabel("bun", self), 0, Align.AlignCenter)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        bars = (6, 12, 20, 10, 7, 18, 30, 42, 24, 14, 20, 10, 5, 10, 16, 22, 12, 8, 13, 6, 4)
        for side, token in ((-1, "accent"), (1, "accent2")):
            p.setBrush(QColor(theme.T[token]))
            for i, height in enumerate(bars):
                x = self.width() / 2 + side * (42 + 7 * i)
                p.setOpacity(0.85 - i * 0.038)
                p.drawRoundedRect(QRectF(x - 2, (self.height() - height) / 2, 4, height), 2, 2)


class PresetTile(HoverCard):
    picked = Signal(str)

    def __init__(self, key, icon, title, text):
        super().__init__()
        self.key = key
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(title)
        self.setAccessibleDescription(text)
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 14, 14, 14)
        h.setSpacing(12)
        h.addWidget(art(icon), 0, Align.AlignVCenter)
        v = QVBoxLayout()
        v.setSpacing(4)
        v.addStretch(1)
        heading = TitleText(title)
        heading.setObjectName("tabcardtitle")
        heading.setWordWrap(True)
        v.addWidget(heading)
        v.addWidget(hint_label(text))
        v.addStretch(1)
        h.addLayout(v, 1)
        h.addWidget(icon_label("fold"))

    def focusInEvent(self, e):
        super().focusInEvent(e)
        self._hover(True)

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self._hover(self.underMouse())

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            e.accept()
        else:
            super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.picked.emit(self.key)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Space):
            self.picked.emit(self.key)
        else:
            super().keyPressEvent(e)


class Tiles(QWidget):
    """The presets: two by two, one under the other, or (wide) all in a row."""

    def __init__(self, tiles):
        super().__init__()
        self.rows = []
        v = self.pairs = QBoxLayout(Dir.TopToBottom, self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        for i in range(0, len(tiles), 2):
            r = QBoxLayout(Dir.LeftToRight)
            r.setSpacing(12)
            for t in tiles[i:i + 2]:
                r.addWidget(t, 1)
            v.addLayout(r, 1)
            self.rows.append(r)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.pairs.setDirection(Dir.LeftToRight if self.width() >= 1200 else Dir.TopToBottom)
        for r in self.rows:
            r.setDirection(Dir.TopToBottom if self.width() < 560 else Dir.LeftToRight)
