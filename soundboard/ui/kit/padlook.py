"""How a pad's card looks: its colours (worked out once per theme and sound colour, each
readable on the surface it ends up on) and its shape."""
from __future__ import annotations

from functools import lru_cache
from typing import NamedTuple

from PySide6.QtGui import QColor

from soundboard.style.palettes import _mix, ensure
from soundboard.ui.kit.appearance import theme

EDGE = 2             # a pad's spare room round its card: the hover's lift and shadow
CARD_RATIO = 0.62    # how tall a card is for its width
WASH = .125          # how much of the sound's colour a card without a picture has at its top
_KEYS = ("card", "card_hi", "accent", "text_hi", "muted", "error_text")


class PadLook(NamedTuple):
    fill_on: QColor      # a row while it plays
    active: QColor       # the sound's progress on it, readable there
    name: QColor         # the words on a card without a picture
    sub: QColor          # its length
    error: QColor


def look(colour: str) -> PadLook:
    t = theme.T
    return _look(tuple(t[k] for k in _KEYS), colour)


@lru_cache(maxsize=512)
def _look(key: tuple[str, ...], colour: str) -> PadLook:
    # (#rrggbb whatever way the theme or the sound spells it)
    card, card_hi, accent, text_hi, muted, error = (QColor(k).name() for k in key)
    c = QColor(colour)
    hue = c.name() if c.isValid() else accent
    fill_on = _mix(card, accent, .21)
    # the card, lit, and each with the sound's colour over it: at rest and while it plays
    fills = (card, card_hi, *(_mix(f, hue, k) for f in (card, card_hi) for k in (WASH, .24)),
             fill_on)
    values = (fill_on, ensure(accent, (fill_on, card), 3.18), ensure(text_hi, fills),
              ensure(muted, fills), ensure(error, fills))
    return PadLook(*(QColor(v) for v in values))
