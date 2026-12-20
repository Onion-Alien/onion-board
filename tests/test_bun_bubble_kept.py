"""Bun's speech bubble keeps its font and lines between frames (bunpaint._bubble): the
same words come out the same pixels as a bubble measured fresh, and new words, a new
size or a new font are measured again."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QImage, QPainter

from soundboard.ui.bun.alive.bunnywidget import BunnyWidget

LINES = ("play something?", "so quiet…",
         "music, please? a much longer line, to wrap it onto more than one")


def _bubble(b: BunnyWidget, text: str, dx: float = 0.0) -> QImage:
    img = QImage(b.width(), b.height(), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    b._bubble(p, text, b._bun_rect().translated(dx, 0))
    p.end()
    return img


def _bun() -> BunnyWidget:
    b = BunnyWidget(height=130, pad=18, sad=0.6, lines=LINES)
    b.resize(502, 192)
    return b


def test_kept_bubble_draws_like_a_fresh_one(qapp):
    b = _bun()
    for text in LINES:
        for dx in (0.0, 0.3, 7.6, -40.0):   # (his sway, then a bigger move)
            b._bubble_kept = None
            fresh = _bubble(b, text, dx)
            assert _bubble(b, text, dx) == fresh   # (the second from what's kept)


def test_same_words_are_measured_once(qapp):
    b = _bun()
    _bubble(b, LINES[0])
    kept = b._bubble_kept
    _bubble(b, LINES[0], 0.4)   # (a sway of under a pixel)
    assert b._bubble_kept is kept


def test_new_words_size_or_font_measure_again(qapp):
    b = _bun()
    _bubble(b, LINES[0])
    kept = b._bubble_kept
    _bubble(b, LINES[1])
    assert b._bubble_kept is not kept and b._bubble_kept[2] == [LINES[1]]
    kept = b._bubble_kept
    b.resize(400, 192)
    _bubble(b, LINES[1])
    assert b._bubble_kept is not kept
    kept = b._bubble_kept
    f = QFont(b.font())
    f.setPointSizeF(f.pointSizeF() + 3)
    b.setFont(f)
    _bubble(b, LINES[1])
    assert b._bubble_kept is not kept
