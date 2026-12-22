"""A round knob for one setting: a QSlider drawn as a dial, so whatever drove a slider
(range, value, valueChanged, the arrow keys, Page Up/Down, Home/End) drives it the same.

Drag up or right to turn it up, down or left to turn it down (the whole range is
`DRAG_PX` of mouse travel); the wheel over it turns it a step a notch; a double-click
puts it back on "no change" (`notch`, or the bottom of the range). The arc lights from
"no change" to the value in the accent, so a centred setting (bass, ±dB) lights to
either side of the top."""
from __future__ import annotations

import math
from collections.abc import Callable

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QSlider

from soundboard.core.community import achievements
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.visuals.pixels import snap_to_pixels

SIZE = 52          # the knob's square
SWEEP = 270.0      # degrees from the lowest to the highest value
DRAG_PX = 160      # mouse travel for the whole range


class Knob(QSlider):
    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.notch: int | None = None   # the "no change" position (a centred range)
        self._press: tuple[QPointF, int] | None = None
        self._ring = False   # the focus ring: only when the keyboard brought the focus
        self._wheel = 0      # a touchpad's part-notches, kept until they add up to one
        # what a wheel notch does (+1 up, -1 down): None = one position of the knob
        self.wheel_step: Callable[[int], None] | None = None
        # (its wheelEvent: the wheel over the knob turns it, not the page)
        self.setProperty("noWheel", True)
        self.setFixedSize(SIZE, SIZE)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.SizeVerCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def sizeHint(self) -> QSize:
        return QSize(SIZE, SIZE)

    def minimumSizeHint(self) -> QSize:
        return QSize(SIZE, SIZE)

    def rest(self) -> int:
        """The "no change" position."""
        return self.minimum() if self.notch is None else self.notch

    # ------------------------------------------------------------------ mouse
    def mousePressEvent(self, e):
        # the app's slider filter (wheelguard) hands a slider's left press on as a middle
        # one (Qt's jump-to-the-click): both start a turn here
        if e.button() not in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            e.ignore()
            return
        self._press = (e.position(), self.value())
        self.setSliderDown(True)
        e.accept()

    def mouseMoveEvent(self, e):
        if self._press is None:
            e.ignore()
            return
        start, was = self._press
        d = e.position() - start
        travel = d.x() - d.y()   # up and right both turn it up
        span = self.maximum() - self.minimum()
        self.setValue(round(was + travel * span / DRAG_PX))
        e.accept()

    def mouseReleaseEvent(self, e):
        if self._press is not None:
            if self.value() != self._press[1]:   # turned by dragging (Knob Twiddler)
                achievements.bump("knob_turns")
            self._press = None
            self.setSliderDown(False)
        e.accept()

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.setValue(self.rest())
        e.accept()

    def wheelEvent(self, e):
        """The wheel over the knob: a step a notch, up = more (the page scrolls only
        when the mouse isn't on it)."""
        if not self.isEnabled():
            e.ignore()
            return
        self._wheel += e.angleDelta().y()
        notches = int(self._wheel / 120)
        if notches:
            self._wheel -= notches * 120
            achievements.bump("knob_turns")
            if self.wheel_step is not None:
                self.wheel_step(notches)
            else:
                self.setValue(self.value() + notches * self.singleStep())
        e.accept()

    def focusInEvent(self, e):
        self._ring = e.reason() in (Qt.FocusReason.TabFocusReason,
                                    Qt.FocusReason.BacktabFocusReason,
                                    Qt.FocusReason.ShortcutFocusReason)
        super().focusInEvent(e)

    def focusOutEvent(self, e):
        self._ring = False
        super().focusOutEvent(e)

    # ------------------------------------------------------------------ paint
    def _frac(self, pos: int) -> float:
        span = self.maximum() - self.minimum()
        return (pos - self.minimum()) / span if span else 0.0

    def paintEvent(self, _e):
        t = theme.T
        p = QPainter(self)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        on = self.isEnabled()
        w = 4.0                                     # the arc's width
        r = self.width() / 2 - w / 2 - 1
        c = QPointF(self.width() / 2, self.height() / 2)
        box = QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r)
        top = 90 + SWEEP / 2                        # Qt angles: the lowest value's

        def arc(f0: float, f1: float, color: str):
            p.setPen(QPen(QColor(color), w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(box, round((top - SWEEP * f0) * 16), round(-SWEEP * (f1 - f0) * 16))

        arc(0.0, 1.0, t["groove"])
        f, f_rest = self._frac(self.value()), self._frac(self.rest())
        lo, hi = min(f, f_rest), max(f, f_rest)
        if hi - lo > 1e-6:
            arc(lo, hi, t["accent"] if on else t["muted"])
        # the cap, a little in from the arc, and its pointer
        cap = r - w - 3
        hot = self.underMouse() or self.isSliderDown()
        p.setPen(QPen(QColor(t["border_hi"] if hot else t["groove"]), 1))
        p.setBrush(QColor(t["inset"]))
        p.drawEllipse(c, cap, cap)
        a = math.radians(top - SWEEP * f)
        tip = QPointF(c.x() + (cap - 4) * math.cos(a), c.y() - (cap - 4) * math.sin(a))
        base = QPointF(c.x() + cap * 0.3 * math.cos(a), c.y() - cap * 0.3 * math.sin(a))
        p.setPen(QPen(QColor(t["text_hi"] if on else t["muted"]), 3, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap))
        p.drawLine(base, tip)
        if self.hasFocus() and self._ring:   # the keyboard's spot (the accent edge)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(t["accent"]), 1.5))
            p.drawEllipse(c, cap + 1.5, cap + 1.5)
        p.end()
