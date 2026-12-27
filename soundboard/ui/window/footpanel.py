"""The window's foot: one panel under the player's row and the levels strip, a fine line
between the two. The Live controls header and the Now playing chips stand over it, on the
window itself."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QTimer
from PySide6.QtWidgets import QFrame, QVBoxLayout, QWidget
from shiboken6 import isValid as qt_valid

from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.padlook import EDGE
from soundboard.ui.kit.panels.panel import BAR_H

ROW_H = BAR_H + 4   # each of the two rows: a bar's height and a little more air
INSET = 16      # the line between the rows, in from the panel's sides
SEP_H = 20      # the lines between a row's groups
END_GAP = 12    # the foot ends level with the pads: their scroll bar is past it


class FootPanel(QWidget):
    """Holds the player (`player`, whose own row is `row`) over the levels `strip`, and
    keeps the panel behind whichever of them shows."""

    def __init__(self, player: QWidget, row: QWidget, strip: QWidget):
        super().__init__()
        self.setObjectName("footpanel")
        self.player, self.row, self.strip = player, row, strip
        self.back = QFrame(self)
        self.back.setObjectName("deck")   # the panels' look in every theme
        theme.vary_texture(self.back)
        self.line = QFrame(self)
        self.line.setObjectName("raildiv")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(EDGE, 0, END_GAP, 0)
        lay.setSpacing(0)
        for w in (player, strip):
            w.setProperty("flat", True)   # (no surface of its own: the panel's)
            lay.addWidget(w)
            w.installEventFilter(self)
        row.installEventFilter(self)
        self.back.lower()
        self._due = QTimer(self, singleShot=True, interval=0)
        self._due.timeout.connect(self.place)

    _MOVES = (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show, QEvent.Type.Hide)

    def eventFilter(self, obj, ev):   # noqa: N802 - Qt
        if ev.type() in self._MOVES:
            self.place()
            self._due.start()   # (again once everything in it has moved)
        return False

    def event(self, e):
        """A row came or went: the window makes room at once. Left to Qt, the levels strip
        filled the hidden player's place for a moment first."""
        done = super().event(e)
        if e.type() == QEvent.Type.LayoutRequest:
            page = self.parentWidget()
            layout = page.layout() if page is not None else None
            if layout is not None:
                layout.activate()
        return done

    def resizeEvent(self, e):   # noqa: N802 - Qt
        super().resizeEvent(e)
        self.place()

    def place(self):
        """The panel round what shows, the line between the two when both do."""
        if not all(qt_valid(w) for w in (self.player, self.row, self.strip, self.back, self.line)):
            return   # (the window is going: its parts are freed one by one)
        top_on, foot_on = not self.player.isHidden(), not self.strip.isHidden()
        self.back.setVisible(top_on or foot_on)
        self.line.setVisible(top_on and foot_on)
        if not (top_on or foot_on):
            return
        g = self.player.geometry() if top_on else self.strip.geometry()
        top = self.row.mapTo(self, QPoint(0, 0)).y() if top_on else g.top()
        end = (self.strip if foot_on else self.player).geometry().bottom() + 1
        self.back.setGeometry(g.left(), top, g.width(), max(0, end - top))
        self.line.setGeometry(g.left() + INSET, self.strip.geometry().top(),
                              max(0, g.width() - 2 * INSET), 1)
        self.line.raise_()
