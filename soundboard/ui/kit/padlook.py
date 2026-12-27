"""How a pad's card looks: its colours (worked out once per theme and sound colour, each
readable on the surface it ends up on), where its parts go at any size, and the record
drawn in the picture's place for a sound without one."""
from __future__ import annotations

from functools import lru_cache
from typing import NamedTuple

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QConicalGradient, QPainter, QPen, QPixmap

from soundboard.style.palettes import _mix, ensure
from soundboard.ui.kit.appearance import theme

EDGE = 2             # a pad's spare room round its card: the hover's lift and shadow
CARD_H = 120         # a card's height at the size it's drawn for...
CARD_RATIO = 0.8     # ...and how tall a card is for its width
WELL = 48            # the picture's square at that height
DISC = 44            # the square the record is drawn for (scaled to the picture's)
WELL_R = 10          # its corners
MAX_WELL = 96        # the largest cards keep some space around the artwork
BADGE_H = 21
_KEYS = ("bg", "card", "card_hi", "border_hi", "accent", "on_accent", "text_hi", "muted",
         "error_text")


class PadLook(NamedTuple):
    fill: QColor         # the card at rest...
    sheen: QColor        # a wash of the sound colour around the artwork
    fill_hi: QColor      # ...with the mouse over it...
    fill_on: QColor      # ...and while it plays
    edge: QColor         # its outline
    edge_picked: QColor  # the sound in the player: a stronger one
    active: QColor       # playing / picked: the accent, readable on the card
    on_active: QColor    # a mark on that
    name: QColor
    sub: QColor          # the length
    error: QColor
    badge: QColor
    badge_text: QColor
    well: QColor         # behind the picture
    tone: QColor         # the record in it


def look(colour: str) -> PadLook:
    t = theme.T
    return _look(tuple(t[k] for k in _KEYS), colour)


@lru_cache(maxsize=512)
def _look(key: tuple[str, ...], colour: str) -> PadLook:
    # (#rrggbb whatever way the theme or the sound spells it)
    bg, card, card_hi, border_hi, accent, on_accent, text_hi, muted, error = (
        QColor(k).name() for k in key)
    c = QColor(colour)
    hue = c.name() if c.isValid() else accent
    fill, fill_hi = _mix(card, hue, .025), _mix(card_hi, hue, .065)
    sheen = _mix(card, hue, .14)
    fill_on = _mix(card, accent, .21)
    fills = (fill, sheen, fill_hi, fill_on)
    name = ensure(text_hi, fills)
    badge = _mix(fill, name, .09)
    well = _mix(fill, hue, .14)
    edge = ensure(border_hi, (fill, sheen, bg, fill_hi), 3.18)
    active = ensure(accent, (fill_on, fill, bg, sheen), 3.18)
    values = (fill, sheen, fill_hi, fill_on, edge, _mix(edge, name, .6), active,
              ensure(on_accent, (active,)), name, ensure(muted, fills), ensure(error, fills),
              badge, ensure(text_hi, (badge,)), well, ensure(_mix(hue, name, .14), (well,), 3.08))
    return PadLook(*(QColor(v) for v in values))


class PadParts(NamedTuple):
    """Where a card's parts go: its margin, the picture's square, and the middles of the
    name's and the length's lines."""
    margin: int
    well: QRectF
    name_y: float
    foot_y: float


def parts(card: QRectF) -> PadParts:
    h = card.height()
    k = min(1.0, h / CARD_H)
    margin = 12 if k > .75 else 8
    # Reserve both text lines first, even when artwork reaches its cap.
    foot_y = card.bottom() - 17 * k
    name_y = foot_y - max(18, 22 * k)
    side = round(min(MAX_WELL, WELL * h / CARD_H + max(0, h - CARD_H) * .25,
                     card.width() - 2 * margin, name_y - card.top() - margin - 14))
    side = max(1, side)
    box = QRectF(round(card.left()) + margin, round(card.top()) + margin, side, side)
    return PadParts(margin, box, name_y, foot_y)


def record(tone: QColor, well: QColor, side: float, dpr: float) -> QPixmap:
    """A vinyl record in the sound's colour, `side` across with its room round it."""
    return _record(tone.name(), well.name(), round(side * dpr), dpr)


@lru_cache(maxsize=96)   # (dragging Card size makes one per size and colour)
def _record(tone: str, well: str, px: int, dpr: float) -> QPixmap:
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(px / 2, px / 2)
    p.scale(px / DISC, px / DISC)
    mid = QPointF(0, 0)

    def disc(r: float, c: str):
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(c))
        p.drawEllipse(mid, r, r)
    # Two reflected bands run across the grooves. The label stays solid.
    disc(21, _mix(well, tone, .62))
    gloss = QConicalGradient(mid, 35)
    for at, amount in ((0, .06), (.12, .14), (.20, .55), (.26, .16), (.35, .06),
                       (.5, .06), (.62, .14), (.70, .55), (.76, .16), (.85, .06), (1, .06)):
        gloss.setColorAt(at, QColor(_mix(well, tone, amount)))
    p.setBrush(gloss)
    p.drawEllipse(mid, 20, 20)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor(_mix(well, tone, .32)), .7))
    for r in (17, 14, 11):
        p.drawEllipse(mid, r, r)
    disc(8, tone)
    disc(2, well)
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm
