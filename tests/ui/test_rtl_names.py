"""In a right-to-left app (Arabic) a name somebody typed is still read its own way in a
dropdown and on a sound pad ("Boo (loud)!", not "!Boo (loud)"), and a pad keeps its
arrangement."""
import gc

import pytest
from PySide6.QtCore import QEvent, QPointF, QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QComboBox
from test_label_side import NAMES, real_letters, rtl  # noqa: F401

from soundboard.sounds.library import SoundMeta
from soundboard.ui.kit.controls.cutcombo import CutCombo
from soundboard.ui.kit.pad import SLIM_PAD_H, Pad, _pad_fonts, pad_height

LONG = "A very long name for a sound that has to be cut (yes)!"


def _drawn(text, font, way):
    """`text`'s ink when the whole line is read `way`."""
    img = QImage(600, 60, QImage.Format.Format_RGB32)
    img.fill(QColor("white"))
    p = QPainter(img)
    p.setLayoutDirection(way)
    p.setFont(font)
    p.drawText(QPointF(20, 40), text)
    p.end()
    ink = [sum(255 - img.pixelColor(x, y).lightness() for y in range(60)) for x in range(600)]
    return _trim(ink)


def _trim(ink):
    at = [x for x, v in enumerate(ink) if v]
    return ink[at[0]:at[-1] + 1]


def _columns(img, back):
    return _trim([sum(abs(back - img.pixelColor(x, y).lightness()) for y in range(img.height()))
                  for x in range(img.width())])


def _off(a, b):
    """How different two lines of words are, 0 to 1, whatever their colour."""
    n = max(len(a), len(b))
    a, b = ([v / sum(c) for v in c] + [0] * (n - len(c)) for c in (a, b))
    return sum(abs(x - y) for x, y in zip(a, b)) / 2


def _reads_its_own_way(got, name, font):
    ways = Qt.LayoutDirection.LeftToRight, Qt.LayoutDirection.RightToLeft
    own, other = ways if name.isascii() else ways[::-1]
    return _off(got, _drawn(name, font, own)) < _off(got, _drawn(name, font, other)) / 2


def _box(kind, names, font):
    box = kind()
    for name in names:
        box.addItem(name, name)
    box.setStyleSheet("QComboBox { background: white; color: black; border: none }"
                      "QComboBox::drop-down { border: none; width: 20px }"
                      "QComboBox::down-arrow { image: none }"
                      "QComboBox QAbstractItemView { background: white; color: black;"
                      " border: none }")
    box.setFont(font)
    box.resize(400, 40)
    box.show()
    return box


@pytest.mark.fonts
@pytest.mark.parametrize("name", NAMES.values(), ids=NAMES)
@pytest.mark.parametrize("kind", [QComboBox, CutCombo])
def test_a_dropdown(qapp, rtl, real_letters, kind, name):  # noqa: F811
    if not rtl and name == NAMES["arabic"]:
        pytest.skip("Qt's own way in an English app")
    box = _box(kind, ["x", name], real_letters)
    box.setCurrentIndex(1)
    words = QRect(30 if rtl else 0, 0, 370, box.height())   # (not its arrow)
    assert _reads_its_own_way(_columns(box.grab(words).toImage(), 255), name, box.font())
    box.setCurrentIndex(0)   # (the row looked at isn't lit up)
    box.showPopup()
    view = box.view()
    row = view.visualRect(box.model().index(1, 0))
    assert _reads_its_own_way(_columns(view.viewport().grab(row).toImage(), 255), name,
                              view.font())
    box.hidePopup()
    box.setCurrentIndex(1)
    assert box.currentText() == box.itemText(1) == name   # (only what's painted changes)
    assert box.findText(name) == 1
    box.close()


def test_a_dropdowns_hint_and_lines_between_groups(qapp, rtl):  # noqa: F811
    box = QComboBox()
    box.setPlaceholderText("Pick one")
    box.addItem("Boo!")
    box.insertSeparator(1)
    box.addItem("Yes")
    box.setCurrentIndex(-1)
    box.resize(300, 34)
    box.show()
    empty = QComboBox()
    empty.resize(300, 34)
    empty.show()
    assert box.grab().toImage() != empty.grab().toImage()
    box.showPopup()
    view, model = box.view(), box.model()
    assert view.sizeHintForRow(1) < view.sizeHintForRow(0) / 2
    QApplication.sendEvent(view, QEvent(QEvent.Type.StyleChange))   # (a new theme)
    assert view.sizeHintForRow(1) < view.sizeHintForRow(0) / 2
    assert view.visualRect(model.index(2, 0)).top() > view.visualRect(model.index(0, 0)).bottom()
    box.hidePopup()
    box.close()
    empty.close()


@pytest.mark.parametrize("make", [QComboBox, CutCombo, lambda: CutCombo(whole_names=True)],
                         ids=["plain", "cut", "whole names"])
def test_a_dropdowns_list_through_new_themes(qapp, rtl, make):  # noqa: F811
    """Right from the first time it's opened, and with each new theme: its rows' painter
    isn't lost to Qt's own, or piled up."""
    from soundboard.ui.kit.layout import labelside
    box = make()
    box.addItems(["Boo!", "Yes"])
    box.show()
    was = qapp.styleSheet()
    try:
        for n in range(4):
            if n:
                qapp.setStyleSheet(f"QComboBox {{ padding: {n}px }}")
            box.showPopup()
            gc.collect()
            assert (type(box.itemDelegate()) is labelside._ListNames) == rtl
            assert len(box.findChildren(labelside._ListNames)) == rtl
            assert box.view().sizeHintForRow(0) > 5
            box.hidePopup()
    finally:
        qapp.setStyleSheet(was)
    box.close()


def _pad(name, high=None, **state):
    width = 420 if high else 190
    meta = SoundMeta(id="a", name=name, file="", duration=65.0, loop=state.pop("loop", False),
                     hotkey=state.pop("hotkey", ""))
    pad = Pad(meta, width)
    pad.setFixedSize(width, high or pad_height(width))
    pad.state = "ready"
    for key, value in state.items():
        setattr(pad, key, value)
    return pad


@pytest.mark.parametrize("state", [
    {}, {"hotkey": "ctrl+1", "number": 5, "loop": True}, {"progress": .3, "picked": True},
    {"progress": .3, "paused": True}, {"state": "loading"}, {"state": "error"}],
    ids=["ready", "marks", "picked", "paused", "loading", "error"])
@pytest.mark.parametrize("high", [None, SLIM_PAD_H], ids=["card", "row"])
@pytest.mark.parametrize("name", [NAMES["latin"], LONG], ids=["short", "long"])
def test_a_pad_is_arranged_the_same_in_every_language(qapp, rtl, high, name, state):  # noqa: F811
    """In a row the length was drawn over the coloured dot, on the left."""
    if not rtl:
        pytest.skip("compared with an English app's below")
    pics = []
    for way in (Qt.LayoutDirection.LeftToRight, Qt.LayoutDirection.RightToLeft):
        qapp.setLayoutDirection(way)   # (the fixture puts it back)
        pad = _pad(name, high, **state)
        assert pad.layoutDirection() == way
        pics.append(pad.grab().toImage())
    assert pics[0] == pics[1]


@pytest.mark.fonts
@pytest.mark.parametrize("high", [None, SLIM_PAD_H], ids=["card", "row"])
def test_an_arabic_name_on_a_pad(qapp, rtl, real_letters, high):  # noqa: F811
    if not rtl:
        pytest.skip("Qt's own way in an English app")
    name = NAMES["arabic"]
    pad = _pad(name, high)
    pad.setFont(real_letters)
    bare = _pad("", high)
    bare.setFont(real_letters)
    a, b = (p.grab().toImage() for p in (pad, bare))
    ink = _trim([sum(abs(a.pixelColor(x, y).lightness() - b.pixelColor(x, y).lightness())
                     for y in range(a.height())) for x in range(a.width())])
    font = _pad_fonts(pad.font())[0]
    if high:
        font.setPointSizeF(8.5)
        font.setWeight(font.Weight.DemiBold)
    assert _reads_its_own_way(ink, name, font)
