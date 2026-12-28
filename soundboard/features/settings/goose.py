"""A hidden goose: click the ⓘ of Settings → Hotkeys → Play by number a few times fast and
a goose hugging a loaf of bread waddles across the card, stops, honks in a ring of blue
flames and waddles off. A nod to the user who asked for Play by number."""
from __future__ import annotations

import logging
import math
import time
from functools import lru_cache

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import (
    QColor,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QPushButton, QWidget

from soundboard.core.reports import usage
from soundboard.ui.kit import toast

log = logging.getLogger(__name__)

CLICKS, WITHIN_S = 5, 3.0
WALK_IN, HONK, WALK_OFF = 2.0, 1.9, 1.5   # seconds
TOTAL = WALK_IN + HONK + WALK_OFF
SCALE = 0.86          # pixels per unit: the goose is drawn 104 units tall
STEPS = 3.2           # steps a second
ROOM, UNDER = 40, 16   # px above and below the card for the flames
STOP_AT = 0.72        # how far along the card it stops

INK, WHITE, SHADE = QColor("#26323b"), QColor("#ffffff"), QColor("#dbe6ee")
ORANGE, ORANGE_DARK = QColor("#ff9a3d"), QColor("#e07a1f")
CRUST, CRUMB, CRUST_DARK = QColor("#a9673a"), QColor("#e9bd84"), QColor("#7f4a26")
FLAMES = ((1.0, QColor(24, 118, 190, 150)), (0.72, QColor(52, 190, 228, 190)),
          (0.42, QColor(186, 246, 255, 220)))   # (how long the tongues are, their colour)


def watch(card: QWidget) -> None:
    """Let the goose out when `card`'s ⓘ is clicked CLICKS times within WITHIN_S."""
    button = next((b for b in card.findChildren(QPushButton)
                   if b.property("folds") is not None), None)
    if button is None:
        return
    clicks: list[float] = []

    def clicked(*__):
        now = time.monotonic()
        clicks[:] = [t for t in clicks if now - t < WITHIN_S] + [now]
        page = card.parentWidget()
        if len(clicks) >= CLICKS and page is not None:
            clicks.clear()
            if page.findChild(Goose) is None:   # (one at a time)
                usage.used("number-goose")
                Goose(card, page)
    button.clicked.connect(clicked)


class Goose(QWidget):
    """One walk across `card`, drawn over the page; it goes away by itself. Clicks go
    through it. With animations off it only stands there for a moment."""

    def __init__(self, card: QWidget, page: QWidget):
        super().__init__(page)
        self.card = card
        self.t = WALK_IN + HONK / 2
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._run = QVariantAnimation(self)
        moves = toast.animations_on()
        self._run.setStartValue(0.0 if moves else self.t)
        self._run.setEndValue(TOTAL if moves else self.t)
        self._run.setDuration(int((TOTAL if moves else 2.0) * 1000))
        self._run.valueChanged.connect(self._at)
        self._run.finished.connect(self.deleteLater)
        self._follow()
        self.show()
        self.raise_()
        self._run.start()

    def _follow(self):
        """Over the card, wherever the fold's text opening and closing has moved it."""
        at = self.card.geometry()
        box = QRect(at.left(), at.top() - ROOM, at.width(),
                    at.height() + ROOM + UNDER)
        if self.geometry() != box:
            self.setGeometry(box)

    def _at(self, t):
        self.t = float(t)
        self._follow()
        self.update()

    def hideEvent(self, e):   # noqa: N802 - Qt
        super().hideEvent(e)
        self.deleteLater()   # (another page: it doesn't walk on unseen)

    def paintEvent(self, _e):   # noqa: N802 - Qt
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            draw(p, self.width(), self.height() - UNDER - 5, self.t)
        except Exception:  # noqa: BLE001 - never raise from a Qt override
            log.exception("goose")
        finally:
            p.end()


# ---------------------------------------------------------------- drawing
def _ease(k: float) -> float:
    k = min(max(k, 0.0), 1.0)
    return k * k * (3 - 2 * k)


def draw(p: QPainter, width: float, ground: float, t: float) -> None:
    """The goose `t` seconds into its walk, its feet on `ground`."""
    out, stop = 80 * SCALE, width * STOP_AT
    honk = 0.0
    if t < WALK_IN:
        x, walk = -out + (stop + out) * t / WALK_IN, 1.0
    elif t <= WALK_IN + HONK:
        x, walk, h = stop, 0.0, (t - WALK_IN) / HONK
        honk = _ease(h / 0.2) * _ease((1 - h) / 0.2)
    else:
        x, walk = stop + (width + out - stop) * (t - WALK_IN - HONK) / WALK_OFF, 1.0
    step = t * STEPS * math.pi * walk
    p.save()
    p.translate(x, ground)
    p.scale(SCALE, SCALE)
    if honk > 0:
        _flames(p, honk, t)
    _legs(p, step, walk)
    p.translate(0, -abs(math.sin(step)) * 3 * walk)
    p.rotate(math.sin(step) * 4 * walk)   # the waddle, round the feet
    _body(p, honk, t)
    p.restore()


def _flames(p: QPainter, k: float, t: float) -> None:
    """A ring of blue flames behind it, `k` 0..1 grown: curling tongues that all lean the
    same way round, long and short by turns, over a glow that fades towards the middle."""
    c, r, n = QPointF(2, -54), 47 * (0.7 + 0.3 * k), 15

    def at(angle: float, radius: float) -> QPointF:
        return QPointF(c.x() + math.cos(angle) * radius, c.y() - math.sin(angle) * radius)

    p.setPen(Qt.PenStyle.NoPen)
    for long, colour in FLAMES:
        shade = QColor(colour)
        shade.setAlphaF(colour.alphaF() * k)
        clear = QColor(shade)
        clear.setAlpha(0)
        fill = QRadialGradient(c, r + 26)
        fill.setColorAt(0.0, clear)
        fill.setColorAt(0.45, clear)
        fill.setColorAt(0.64, shade)
        fill.setColorAt(1.0, shade)
        ring = QPainterPath()
        ring.addEllipse(c, r, r)
        path = ring.toReversed()   # (the way round the tongues go: one filled shape)
        path.setFillRule(Qt.FillRule.WindingFill)
        half = math.pi / n * 1.25
        for i in range(n):
            a = 2 * math.pi * i / n + t * 0.5
            flick = 0.8 + 0.2 * math.sin(t * 11 + i * 2.4)
            size = (24 if i % 2 else 15) * long * k * flick
            path.moveTo(at(a - half, r - 1))
            path.quadTo(at(a - half * 0.1, r + size * 0.35), at(a + half * 1.3, r + size))
            path.quadTo(at(a + half * 0.75, r + size * 0.4), at(a + half, r - 1))
            path.closeSubpath()
        p.fillPath(path, fill)


def _legs(p: QPainter, step: float, walk: float) -> None:
    """Two orange legs with webbed feet; each lifts as it swings forward."""
    for hip, phase, colour in ((6.0, math.pi, ORANGE_DARK), (-6.0, 0.0, ORANGE)):
        swing = math.sin(step + phase) * 11 * walk
        lift = max(0.0, math.cos(step + phase)) * 7 * walk
        foot = QPointF(hip + swing, -3 - lift)
        for pen in (QPen(INK, 7.5), QPen(colour, 4)):
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawLine(QPointF(hip, -24), foot)
        web = QPainterPath(foot + QPointF(-4, -4))
        web.quadTo(foot + QPointF(6, -5), foot + QPointF(16, 2.5))
        web.lineTo(foot + QPointF(-6, 2.5))
        web.closeSubpath()
        pen = QPen(INK, 2)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(colour)
        p.drawPath(web)


@lru_cache(maxsize=32)
def _shape(stretch: int) -> QPainterPath:
    """Body, neck and head as one outline, the head `stretch` units higher."""
    body = QPainterPath(QPointF(-42, -56))   # the tail's tip
    body.cubicTo(-30, -52, -22, -56, -8, -56)
    body.cubicTo(12, -56, 24, -48, 23, -35)
    body.cubicTo(22, -22, 6, -17, -8, -18)
    body.cubicTo(-26, -19, -35, -36, -42, -56)
    spine = QPainterPath(QPointF(9, -38))
    spine.cubicTo(20, -54, 5, -66, 11, -87 - stretch)
    pen = QPainterPathStroker()
    pen.setWidth(15)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    head = QPainterPath()
    head.addEllipse(QPointF(14, -89 - stretch), 11.5, 10)
    return body.united(pen.createStroke(spine)).united(head).simplified()


def _body(p: QPainter, honk: float, t: float) -> None:
    line = QPen(INK, 2.4)
    line.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    line.setCapStyle(Qt.PenCapStyle.RoundCap)
    up = round(honk * 7)
    head = QPointF(14, -89 - up)
    # the beak, open while it honks (two honks)
    gape = honk * max(0.0, math.sin((t - WALK_IN) / HONK * 4 * math.pi)) * 8
    p.setPen(line)
    for turn, colour in ((gape, ORANGE_DARK), (-gape * 0.8, ORANGE)):
        beak = QPainterPath()
        tip = QPointF(29, turn + 3)
        beak.moveTo(head + QPointF(8, -4 if colour is ORANGE else 1))
        beak.quadTo(head + QPointF(20, -4 + turn * 0.5), head + tip)
        beak.quadTo(head + QPointF(18, 6 + turn * 0.4), head + QPointF(8, 6))
        beak.closeSubpath()
        p.setBrush(colour)
        p.drawPath(beak)
    shape = _shape(up)
    p.setBrush(WHITE)
    p.drawPath(shape)
    p.save()   # a soft shade along the belly
    p.setClipPath(shape)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(SHADE)
    p.drawEllipse(QRectF(-40, -26, 62, 22))
    p.restore()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(INK)
    p.drawEllipse(head + QPointF(4, -2.5), 2.3, 2.6)
    if gape > 2:   # the honk: three little arcs off the beak
        for i in range(3):
            arc = QPen(QColor(52, 190, 228, int(230 * gape / 8)), 2.6)
            arc.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(arc)
            r = 7.0 + i * 6
            p.drawArc(QRectF(head.x() + 30 - r, head.y() + 3 - r, 2 * r, 2 * r),
                      -38 * 16, 76 * 16)
    _loaf(p, line, honk)
    # its wing, round the loaf
    wing = QPainterPath(QPointF(-20, -46))
    wing.cubicTo(-8, -54, 6, -50, 12, -43)
    wing.cubicTo(18, -38, 25, -37, 30, -36)
    wing.cubicTo(28, -29, 20, -27, 12, -27)
    wing.cubicTo(-4, -26, -18, -30, -20, -46)
    p.setPen(line)
    p.setBrush(WHITE)
    p.drawPath(wing)
    p.drawLine(QPointF(17, -32), QPointF(23, -33))   # a feather


def _loaf(p: QPainter, line: QPen, honk: float) -> None:
    """The bread, against its chest, a bite out of the top."""
    p.save()
    p.translate(25, -42 - honk * 3)
    p.rotate(8)
    crust = QPainterPath(QPointF(-12, 17))
    crust.lineTo(-12, -8)
    crust.cubicTo(-19, -20, -6, -23, 0, -21)
    crust.cubicTo(6, -23, 19, -20, 12, -8)
    crust.lineTo(12, 17)
    crust.closeSubpath()
    bite = QPainterPath()
    for x, y, r in ((5, -23, 5.5), (12, -19, 5.5)):
        hole = QPainterPath()
        hole.addEllipse(QPointF(x, y), r, r)
        bite = bite.united(hole)
    crust = crust.subtracted(bite)
    p.setPen(line)
    p.setBrush(CRUST)
    p.drawPath(crust)
    p.setClipPath(crust)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(CRUMB)
    p.drawRoundedRect(QRectF(-8, -15, 16, 28), 5, 5)
    p.setBrush(CRUST_DARK)
    for x, y in ((-3, -7), (3, 0), (-2, 7)):
        p.drawEllipse(QPointF(x, y), 1.1, 1.1)
    p.restore()
