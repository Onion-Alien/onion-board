"""A sound card's words in every alphabet: letters the app's own font hasn't got come from
another, taller one. They were cut off at the bottom (an accent beside them at the top)
and sat lower than other cards' words."""
import numpy as np
import pytest
from PySide6.QtCore import QPoint, QPointF, QRectF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QWidget

from soundboard.sounds.config import PAD_WIDTH_RANGE
from soundboard.sounds.library import SoundMeta
from soundboard.ui.kit import lite, padlook
from soundboard.ui.kit.pad import MINI_PAD_MIN_W, _pad_fonts
from soundboard.ui.kit.widgets import Pad, pad_height
from uicheck import run_with_windows_fonts

SCALE = 2
WIDTHS = [w + 2 * padlook.EDGE for w in (MINI_PAD_MIN_W, PAD_WIDTH_RANGE[0], 150,
                                         PAD_WIDTH_RANGE[1])]
NAMES = {"Japanese": "名前", "Korean": "안녕", "Thai": "ปู่ ที่", "emoji": "😂 lol",
         "mixed": "É 名前", "Vietnamese": "Ế ậ", "Latin": "Égyp"}


def pixels(size, draw):
    img = QImage(size[0] * SCALE, size[1] * SCALE, QImage.Format.Format_RGB32)
    img.setDevicePixelRatio(SCALE)
    img.fill(QColor("black"))
    draw(img)
    return np.frombuffer(img.constBits(), np.uint8).reshape(
        img.height(), img.width(), 4)[:, :, :3].astype(int)


def card(width, name, **state):
    """The card's pixels, and the pad."""
    pad = Pad(SoundMeta(id="a", name=name, file="", duration=2.0), width)
    pad.setFixedSize(width, pad_height(width))
    pad.state = "ready"
    for key, value in state.items():
        setattr(pad, key, value)
    return pixels((width, pad.height()), lambda img: pad.render(
        img, QPoint(), renderFlags=QWidget.RenderFlag.DrawChildren)), pad


def rows(ink):
    """The first and last row with ink in it, whatever its colour."""
    found = np.flatnonzero((ink > ink.max() * .3).any(axis=(1, 2)))
    return int(found[0]), int(found[-1])


def free_rows(font, text):
    """The same for `text` with all the room it wants, from its baseline."""
    def draw(img):
        p = QPainter(img)
        p.setFont(font)
        p.setPen(QColor("white"))
        p.drawText(QPointF(20, 60), text)
        p.end()
    top, bottom = rows(pixels((400, 120), draw))
    return top - 60 * SCALE, bottom - 60 * SCALE


@pytest.fixture
def plain(monkeypatch):
    monkeypatch.setattr(lite, "on", lambda: True)   # a flat card: only the words differ


def test_a_name_is_whole_and_on_one_baseline_in_any_alphabet(request, qapp, plain):
    if run_with_windows_fonts(request):
        return
    wrong = []
    for width in WIDTHS:
        empty, pad = card(width, "")
        font = _pad_fonts(pad.font())[0]
        base = rows(abs(card(width, "H")[0] - empty))[1] - free_rows(font, "H")[1]
        for kind, name in NAMES.items():
            got = rows(abs(card(width, name)[0] - empty))
            want = tuple(base + y for y in free_rows(font, name))
            if max(abs(got[0] - want[0]), abs(got[1] - want[1])) > 1:
                wrong.append(f"{kind} at {width}: rows {got}, not {want}")
    assert not wrong, "\n".join(wrong)


def test_the_last_line_is_whole_and_on_one_baseline_too(request, qapp, plain):
    """"Paused" in Thai lost its lowest marks, and a ⟳ moved the length down."""
    if run_with_windows_fonts(request):
        return
    font = _pad_fonts(card(154, "")[1].font())[2]

    def last_line(words):
        return card(154, "", _footer=lambda: (font, words, None))[0]
    empty = last_line("")
    base = rows(abs(last_line("H") - empty))[1] - free_rows(font, "H")[1]
    wrong = []
    for words in ("1:05", "⟳ 1:05", "หยุดชั่วคราว", "一時停止中", "일시 정지"):
        got = rows(abs(last_line(words) - empty))
        want = tuple(base + y for y in free_rows(font, words))
        if got != want:
            wrong.append(f"{words!a}: rows {got}, not {want}")
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize("width", WIDTHS)
def test_piled_up_accents_stay_off_the_picture_and_the_last_line(qapp, plain, width):
    empty, pad = card(width, "")
    top, bottom = rows(abs(card(width, "Z" + "\u030d\u0329" * 12)[0] - empty))
    edge = padlook.EDGE
    at = padlook.parts(QRectF(pad.rect()).adjusted(edge, edge, -edge, -edge))
    assert top >= at.well.bottom() * SCALE - 1
    assert bottom < at.foot_y * SCALE
