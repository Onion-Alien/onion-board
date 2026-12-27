"""Painted gauges: the level meter, the EQ curve, the loading bar and the "now playing"
equalizer."""
from __future__ import annotations

import math
import time

import numpy as np
from PySide6.QtCore import (QRectF, QSize, Qt, QTimer, Signal)
from PySide6.QtGui import (QColor, QLinearGradient, QPainter, QPainterPath, QPen)
from PySide6.QtWidgets import QWidget

from soundboard.ui.kit import appstate
from soundboard.ui.kit.appearance import theme
from engine.dsp.eq import MAX_DB as EQ_MAX_DB
from engine.dsp.eq import response_db as eq_response
from soundboard.ui.kit import lite
from soundboard.i18n import _
from soundboard.ui.kit.visuals.pixels import snap_to_pixels


class Meter(QWidget):
    segmented = False   # drawn as a row of small bars (SEGMENT px each), not one
    SEGMENT = 5

    def __init__(self, parent=None):
        super().__init__(parent)
        self.level = 0.0
        self._hot = False
        self._drawn = None        # (bar width in px, colour) as last painted
        self._col = "#13ce66"
        # the loudest the level can get: full bar and the red zone sit under it (the
        # send limiter holds what others hear at sendfx.CEILING_DB, under 0 dB)
        self.top_db = 0.0
        self.setFixedHeight(8)
        self.setAccessibleName(_("Level meter"))

    @property
    def hot(self) -> bool:
        return self._hot

    @hot.setter
    def hot(self, on: bool):
        self._hot = bool(on)
        self.update()

    def _bar(self) -> tuple[float, str]:
        db = 20 * np.log10(max(self.level, 1e-5)) - self.top_db
        frac = float(np.clip((db + 50) / 50, 0, 1))
        # Hysteresis keeps levels near the thresholds from flashing between colours.
        if self._col == "#ff4d4f":
            if db < -3.5:
                self._col = "#ffb020" if db >= -11.0 else "#13ce66"
        elif self._col == "#ffb020":
            if db >= -2.0:
                self._col = "#ff4d4f"
            elif db < -11.0:
                self._col = "#13ce66"
        else:
            if db >= -2.0:
                self._col = "#ff4d4f"
            elif db >= -9.0:
                self._col = "#ffb020"
        return frac, "#ff4d4f" if self._hot else self._col

    def _look(self, frac: float, col: str):
        """What the meter's picture depends on: the bar's end in px and its colour.
        A subclass that paints the level some other way says what its picture depends
        on instead (it's then repainted whole when that changes)."""
        if self.segmented:   # (only when another bar lights up or goes out)
            steps, lit = self._segments(frac)
            return (round(self.width() * lit / steps), col if lit else "")
        return (round(self.width() * frac), col if frac > 0 else "")

    def _segments(self, frac: float) -> tuple[int, int]:
        """(how many small bars fit, how many of them are lit)"""
        steps = max(1, self.width() // self.SEGMENT)
        return steps, round(steps * frac)

    def set_level(self, v):
        self.level = v
        # fed 20-30 times a second: repaint only when the bar would look different
        drawn = self._look(*self._bar())
        was, self._drawn = self._drawn, drawn
        if drawn == was:
            return
        # a new colour: all of the bar ("" is no bar at all, so any colour fits it)
        if (was is None or type(self)._look is not Meter._look
                or (was[1] and drawn[1] and was[1] != drawn[1])):
            self.update()
            return
        # only the strip the bar's end moved over, plus its rounded end each side: the
        # meter isn't opaque, so all of it meant the window behind it repainted too
        a, b = was[0], drawn[0]
        self.update(min(a, b) - 4, 0, abs(a - b) + 8, self.height())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._drawn = None

    def paintEvent(self, e):
        p = QPainter(self)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.rect()
        p.setPen(Qt.PenStyle.NoPen)
        if self.segmented:
            frac, col = self._bar()
            lit, idle = QColor(col), QColor(theme.T["off"])
            steps, count = self._segments(frac)
            for i in range(steps):
                left = round(i * r.width() / steps)
                right = round((i + 1) * r.width() / steps)
                p.fillRect(left, 0, max(1, right - left - 2), r.height(),
                           lit if i < count else idle)
            return
        p.setBrush(QColor(theme.T["groove"]))
        rad = min(4.0, r.height() / 2)
        p.drawRoundedRect(r, rad, rad)
        frac, col = self._bar()
        if frac > 0:
            p.setBrush(QColor(col))
            p.drawRoundedRect(QRectF(0, 0, r.width() * frac, r.height()), rad, rad)


class EqCurve(QWidget):
    """Draws the EQ's actual frequency response. Double-click resets to flat."""
    reset = Signal()

    def __init__(self):
        super().__init__()
        self.setFixedHeight(70)
        self.gains = [0.0] * 7
        self.on = False
        self.setToolTip(_("Double-click to reset"))
        self.setAccessibleName(_("EQ curve"))
        self._freqs = np.geomspace(30, 18000, 160)

    def set_gains(self, gains, on):
        self.gains, self.on = list(gains), on
        self.update()

    def mouseDoubleClickEvent(self, e):
        self.reset.emit()

    def paintEvent(self, e):
        p = QPainter(self)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.T["bg"]))
        p.drawRoundedRect(r, 8, 8)
        mid = r.center().y()
        p.setPen(QPen(QColor(theme.T["groove"]), 1))
        p.drawLine(int(r.left() + 6), int(mid), int(r.right() - 6), int(mid))
        db = np.clip(eq_response(self.gains, self._freqs), -EQ_MAX_DB - 3, EQ_MAX_DB + 3)
        scale = (r.height() / 2 - 6) / EQ_MAX_DB
        path = QPainterPath()
        n = len(db)
        for i, d in enumerate(db.tolist()):
            x = r.left() + 6 + (r.width() - 12) * i / (n - 1)
            y = mid - d * scale
            path.moveTo(x, y) if i == 0 else path.lineTo(x, y)
        col = QColor(theme.T["accent"] if self.on else theme.T["off"])
        p.setPen(QPen(col, 2.2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        if not self.on:   # on a little plate, so the flat line doesn't strike it through
            fm = p.fontMetrics()
            off = _("EQ off")
            plate = QRectF(0, 0, fm.horizontalAdvance(off) + 14, fm.height() + 4)
            plate.moveCenter(r.center())
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.T["bg"]))
            p.drawRoundedRect(plate, plate.height() / 2, plate.height() / 2)
            p.setPen(QColor(theme.T["muted"]))
            p.drawText(plate, Qt.AlignmentFlag.AlignCenter, off)


class LoadingBar(QWidget):
    """An indeterminate progress bar: an accent pill gliding back and forth along a
    rounded groove. Theme colours are read on every paint, and the timer only runs
    while it's started, on screen and the app is in front (behind a game it holds still)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(6)
        self._t0 = time.monotonic()
        self._on = False
        self._timer = QTimer(self)
        self._timer.setInterval(1000 // 24)
        self._timer.timeout.connect(self.update)
        appstate.pause_in_background(self, self._resume, self._timer.stop)

    def _resume(self):
        if self._on and self.isVisible() and appstate.active():
            self._timer.start()

    def start(self):
        self._on = True
        self._t0 = time.monotonic()
        self._resume()

    def stop(self):
        self._on = False
        self._timer.stop()

    def running(self) -> bool:
        return self._on

    def ticking(self) -> bool:
        return self._timer.isActive()

    def showEvent(self, ev):
        super().showEvent(ev)
        self._resume()

    def hideEvent(self, ev):
        self._timer.stop()
        super().hideEvent(ev)

    def sizeHint(self) -> QSize:
        return QSize(240, 6)

    def paintEvent(self, _e):
        p = QPainter(self)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        rad = r.height() / 2
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.T.get("groove", "#343849")))
        p.drawRoundedRect(r, rad, rad)
        # the pill eases from one end to the other and back, stretching mid-glide
        k = 0.5 - 0.5 * math.cos((time.monotonic() - self._t0) * math.pi / 0.9)
        w = r.width() * (0.28 + 0.14 * math.sin(k * math.pi))
        x = r.left() + (r.width() - w) * k
        g = QLinearGradient(x, 0, x + w, 0)
        g.setColorAt(0, QColor(theme.T.get("accent", "#7c5cff")))
        g.setColorAt(1, QColor(theme.T.get("accent2", theme.T.get("accent_hi", "#8d71ff"))))
        p.setBrush(g)
        p.drawRoundedRect(QRectF(x, r.top(), w, r.height()), rad, rad)
        p.end()


def paint_now_playing(p: QPainter, rect: QRectF, color: QColor, paused: bool = False,
                      n: int = 4, t: float | None = None):
    """A small "now playing" equalizer in `rect`: `n` bars bouncing with the clock (`t`,
    seconds; now if None), or low and still while paused. Used wherever something
    playing has to stand out at a glance: a web result's picture, the playing radio
    station."""
    t = time.monotonic() if t is None else t
    paused = paused or lite.on()   # (lite mode: low and still)
    gap = rect.width() / (n * 3 - 1)   # a bar is two gaps wide
    bw = gap * 2
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    for i in range(n):
        f = 0.3 if paused else 0.25 + 0.75 * abs(math.sin(t * (2.3 + i * 0.9) + i * 1.7))
        h = max(bw, rect.height() * f)
        p.drawRoundedRect(QRectF(rect.left() + i * (bw + gap), rect.bottom() - h, bw, h),
                          bw / 2, bw / 2)
    p.restore()
