"""A hidden goose: click the ⓘ of Settings → Hotkeys → Play by number a few times fast and
a goose hugging a slice of bread waddles across the card, stops, looks at you, gets its
"deal with it" glasses, takes a bite of the bread and waddles off. A nod to the user who
asked for Play by number."""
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
)
from PySide6.QtWidgets import QPushButton, QWidget

from soundboard.core.reports import usage
from soundboard.ui.kit import toast

log = logging.getLogger(__name__)

CLICKS, WITHIN_S = 5, 3.0
WALK_IN, STOP, WALK_OFF = 2.0, 4.4, 1.5   # seconds
TOTAL = WALK_IN + STOP + WALK_OFF
# seconds into the stop: looks at you, the glasses come down, looks away, bites, chews
LOOK, GLASSES, AWAY, DIP, BITE, UP, CHEW = 0.1, 1.0, 2.5, 2.75, 3.15, 3.25, 3.55
SCALE = 0.86          # pixels per unit: the goose is drawn 104 units tall
STEPS = 3.2           # steps a second
ROOM = 40             # px above the card for its head and the glasses
STOP_AT = 0.72        # how far along the card it stops
HEAD = QPointF(14, -89)   # the middle of its head, from between its feet

INK, WHITE, SHADE = QColor("#26323b"), QColor("#ffffff"), QColor("#dbe6ee")
ORANGE, ORANGE_DARK = QColor("#ff9a3d"), QColor("#e07a1f")
CRUST, CRUMB, CRUST_DARK = QColor("#a9673a"), QColor("#e9bd84"), QColor("#7f4a26")
GLASS, GLINT = QColor("#0b0d10"), QColor("#ffffff")
PIXEL = 1.9           # the glasses are pixel art: # black, o a glint
FRONT = ("################",
         ".#o#o##..#o#o##.",
         ".##o###..##o###.",
         "..####....####..")
SIDE = ("############",
        ".....#o#o##.",
        ".....##o###.",
        "......####..")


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
        self.t = WALK_IN + AWAY - 0.2   # (looking at you, glasses on)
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
        box = QRect(at.left(), at.top() - ROOM, at.width(), at.height() + ROOM)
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
            draw(p, self.width(), self.height() - 5, self.t)
        except Exception:  # noqa: BLE001 - never raise from a Qt override
            log.exception("goose")
        finally:
            p.end()


# ---------------------------------------------------------------- drawing
def _ease(k: float) -> float:
    k = min(max(k, 0.0), 1.0)
    return k * k * (3 - 2 * k)


def _span(t: float, start: float, long: float) -> float:
    """0..1, eased: how far `t` is through the `long` seconds from `start`."""
    return _ease((t - start) / long)


def draw(p: QPainter, width: float, ground: float, t: float) -> None:
    """The goose `t` seconds into its walk, its feet on `ground`."""
    out, stop = 80 * SCALE, width * STOP_AT
    if t < WALK_IN:
        x, walk = -out + (stop + out) * t / WALK_IN, 1.0
    elif t <= WALK_IN + STOP:
        x, walk = stop, 0.0
    else:
        x, walk = stop + (width + out - stop) * (t - WALK_IN - STOP) / WALK_OFF, 1.0
    step = t * STEPS * math.pi * walk
    p.save()
    p.translate(x, ground)
    p.scale(SCALE, SCALE)
    _legs(p, step, walk)
    p.translate(0, -abs(math.sin(step)) * 3 * walk)
    p.rotate(math.sin(step) * 4 * walk)   # the waddle, round the feet
    _body(p, t - WALK_IN)
    p.restore()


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


@lru_cache(maxsize=64)
def _shape(dx: int, dy: int) -> QPainterPath:
    """Body, neck and head as one outline, the head moved by (dx, dy)."""
    body = QPainterPath(QPointF(-42, -56))   # the tail's tip
    body.cubicTo(-30, -52, -22, -56, -8, -56)
    body.cubicTo(12, -56, 24, -48, 23, -35)
    body.cubicTo(22, -22, 6, -17, -8, -18)
    body.cubicTo(-26, -19, -35, -36, -42, -56)
    spine = QPainterPath(QPointF(9, -38))
    spine.cubicTo(20, -54, 5 + dx, -66 + dy / 2, 11 + dx, -87 + dy)
    pen = QPainterPathStroker()
    pen.setWidth(15)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    head = QPainterPath()
    head.addEllipse(HEAD + QPointF(dx, dy), 11.5, 10)
    return body.united(pen.createStroke(spine)).united(head).simplified()


def _body(p: QPainter, t: float) -> None:
    """All but the legs, `t` seconds after it stopped (below 0: still walking in)."""
    line = QPen(INK, 2.4)
    line.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    line.setCapStyle(Qt.PenCapStyle.RoundCap)
    dip = _span(t, DIP, BITE - DIP) - _span(t, UP, CHEW - UP)
    dx, dy = round(-3 * dip), round(11 * dip)
    shape = _shape(dx, dy)
    p.setPen(line)
    p.setBrush(WHITE)
    p.drawPath(shape)
    p.save()   # a soft shade along the belly
    p.setClipPath(shape)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(SHADE)
    p.drawEllipse(QRectF(-40, -26, 62, 22))
    p.restore()
    _bread(p, line, 5 * dip, t >= BITE)
    # its wing, round the bread
    wing = QPainterPath(QPointF(-20, -46))
    wing.cubicTo(-8, -54, 6, -50, 12, -43)
    wing.cubicTo(18, -38, 25, -37, 30, -36)
    wing.cubicTo(28, -29, 20, -27, 12, -27)
    wing.cubicTo(-4, -26, -18, -30, -20, -46)
    p.setPen(line)
    p.setBrush(WHITE)
    p.drawPath(wing)
    p.drawLine(QPointF(17, -32), QPointF(23, -33))   # a feather
    p.save()
    p.translate(HEAD + QPointF(dx, dy))
    p.rotate(44 * dip)
    _face(p, line, t)
    p.restore()
    _crumbs(p, t)


def _face(p: QPainter, line: QPen, t: float) -> None:
    """Beak, eyes and glasses, round the middle of the head."""
    front = _span(t, LOOK, 0.25) - _span(t, AWAY, 0.25)   # 1: it looks at you
    if front < 0.5:
        reach = 1 - front   # the beak gets shorter as it turns
        gape = 9 * (_span(t, DIP, 0.25) - _span(t, BITE - 0.05, 0.1))
        if CHEW < t < STOP:
            gape = 2.6 * abs(math.sin((t - CHEW) * 11))
        if BITE <= t < CHEW + 0.1:   # the bite, still in its beak
            p.setPen(QPen(INK, 1.6))
            p.setBrush(CRUMB)
            p.drawEllipse(QPointF(26, 5), 4.5, 4)
        p.setPen(line)
        for turn, colour in ((gape, ORANGE_DARK), (-gape * 0.6, ORANGE)):
            top = colour is ORANGE
            tip = QPointF(9 + 20 * reach, turn + 3)
            beak = QPainterPath(QPointF(9, -4 if top else 1))
            beak.quadTo(QPointF(9 + 11 * reach, -4 + turn * 0.5), tip)
            beak.quadTo(QPointF(9 + 9 * reach, 6 + turn * 0.4), QPointF(9, 6))
            beak.closeSubpath()
            p.setBrush(colour)
            p.drawPath(beak)
        eyes = [4 - 10 * front]
    else:
        side = (1 - front) * 12   # still on its way round
        beak = QPainterPath(QPointF(side - 5.5, 4.5))
        beak.cubicTo(side - 4, 0.5, side + 4, 0.5, side + 5.5, 4.5)
        beak.cubicTo(side + 5, 10.5, side - 5, 10.5, side - 5.5, 4.5)
        p.setPen(QPen(INK, 2))
        p.setBrush(ORANGE)
        p.drawPath(beak)
        mouth = QPainterPath(QPointF(side - 4.5, 6))
        mouth.quadTo(side, 8.2, side + 4.5, 6)
        p.setPen(QPen(ORANGE_DARK, 1.4))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(mouth)
        eyes = [side * 0.6 - 5, side * 0.6 + 5]
    shut = 0.15 if 0.62 < t < 0.74 else 1.0   # one blink before the glasses
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(INK)
    for x in eyes:
        p.drawEllipse(QPointF(x, -2.5), 2.3, 2.6 * shut)
    if t >= GLASSES:
        down = min((t - GLASSES) / 0.7, 1.0)   # (at one steady pace, like the meme)
        p.setOpacity(min(down * 5, 1.0))
        if front < 0.5:
            _glasses(p, SIDE, QPointF(-11.5, -6.5))
        else:
            _glasses(p, FRONT, QPointF(-8 * PIXEL + (1 - front) * 8, -6.5 - 34 * (1 - down)))
        p.setOpacity(1.0)


def _glasses(p: QPainter, rows: tuple[str, ...], at: QPointF) -> None:
    black, glint = QPainterPath(), QPainterPath()
    for y, row in enumerate(rows):
        for x, dot in enumerate(row):
            if dot != ".":
                box = QRectF(at.x() + x * PIXEL, at.y() + y * PIXEL, PIXEL, PIXEL)
                black.addRect(box)
                if dot == "o":
                    glint.addRect(box)
    black = black.simplified()
    p.setBrush(GLASS)
    p.setPen(QPen(QColor(255, 255, 255, 150), 1.6))   # (seen on a dark card too)
    p.drawPath(black)
    p.fillPath(black, GLASS)
    p.fillPath(glint, GLINT)


def _bread(p: QPainter, line: QPen, up: float, bitten: bool) -> None:
    """The slice, against its chest."""
    p.save()
    p.translate(25, -42 - up)
    p.rotate(8)
    crust = QPainterPath(QPointF(-12, 17))
    crust.lineTo(-12, -8)
    crust.cubicTo(-19, -20, -6, -23, 0, -21)
    crust.cubicTo(6, -23, 19, -20, 12, -8)
    crust.lineTo(12, 17)
    crust.closeSubpath()
    if bitten:
        for x, y, r in ((1, -22, 5.5), (8, -19, 6.5), (14, -14, 5)):
            hole = QPainterPath()
            hole.addEllipse(QPointF(x, y), r, r)
            crust = crust.subtracted(hole)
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


def _crumbs(p: QPainter, t: float) -> None:
    """A few crumbs falling from the bite to the ground."""
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(CRUST)
    for i in range(6):
        fell = t - BITE - i * 0.12
        if 0 < fell < 0.6:
            y = -62 - 14 * fell + 190 * fell * fell
            if y < 0:
                p.drawEllipse(QPointF(33 + (i % 3 - 0.6) * 12 * fell, y), 1.7, 1.5)
