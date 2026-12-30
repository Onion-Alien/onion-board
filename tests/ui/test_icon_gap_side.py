"""A button's icon sits as far from its words in a right-to-left app (Arabic) as in a
left-to-right one: the empty pixels are on the words' side, and nothing gets wider."""
import pytest
from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QPushButton, QToolButton

from soundboard.features.sounds.overlays.presetparts import _swatch
from soundboard.ui.kit.appearance.langpick import coin_icon
from soundboard.ui.kit.visuals import icons

LTR, RTL = Qt.LayoutDirection.LeftToRight, Qt.LayoutDirection.RightToLeft
SHEET = "{ background: white; color: #0000ff; border: none; padding: 7px 12px; }"


@pytest.fixture
def side(qapp):
    was = qapp.layoutDirection()
    yield qapp.setLayoutDirection
    qapp.setLayoutDirection(was)


def _icon_at(kind, way, room, turned):
    """(the button's width, its icon's first and last column), from the side `way` reads
    from. Qt mirrors the words' place by itself, so the icon's place says the gap (the
    words' own ink isn't measured: a letter's blank edges differ left and right)."""
    b = kind()
    b.setText("Join")
    b.setStyleSheet(kind.__name__ + SHEET)
    if kind is QToolButton:
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    if turned:   # its icon after its words
        b.setLayoutDirection(LTR if way == RTL else RTL)
    icons.set_icon(b, "stop", "#ff0000")
    b.resize(b.sizeHint().width() + room, b.sizeHint().height())
    img = b.grab().toImage()
    xs = [x for x in range(img.width()) for y in range(img.height())
          if img.pixelColor(x, y).red() - img.pixelColor(x, y).blue() > 100]
    assert xs, "no icon drawn"
    first, last = min(xs), max(xs)
    if way == RTL:
        first, last = img.width() - 1 - last, img.width() - 1 - first
    return img.width(), first, last


@pytest.mark.parametrize("room", [0, 60], ids=["snug", "roomy"])
@pytest.mark.parametrize("turned", [False, True], ids=["icon first", "icon last"])
@pytest.mark.parametrize("kind", [QPushButton, QToolButton])
def test_the_same_button_in_a_mirror(side, kind, turned, room):
    drawn = []
    for way in (LTR, RTL):
        side(way)
        drawn.append(_icon_at(kind, way, room, turned))
    assert drawn[0][0] == drawn[1][0]
    assert all(abs(a - b) <= 1 for a, b in zip(*drawn)), drawn   # (an odd pixel, centred)


def test_a_picture_drawn_with_its_own_gap(side, qapp):
    """The Language button's coin and the overlay's colour dots."""
    pictures = (lambda: coin_icon("A", qapp.font(), 26, gap=6).pixmap(QSize(32, 26)),
                lambda: _swatch("#ff0000", gap=4).pixmap(QSize(20, 16)))
    for make in pictures:
        drawn = []
        for way in (LTR, RTL):
            side(way)
            img = make().toImage()
            xs = [x for x in range(img.width()) for y in range(img.height())
                  if img.pixelColor(x, y).alpha() > 128]
            drawn.append((min(xs), img.width() - 1 - max(xs)))
        (near, far), (left, right) = drawn
        assert far > near and abs(left - far) <= 1 and abs(right - near) <= 1, drawn
