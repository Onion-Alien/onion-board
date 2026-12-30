"""Arrows that mean "back" or "opens a page" point the way the app reads: the other way
round in Arabic. Undo, skip and play point the same way in every language."""
import pytest
from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QLabel, QPushButton
from test_mainwindow import window  # noqa: F401

from soundboard.ui.kit.visuals import icons

INK = "#ff4d4f"


@pytest.fixture(params=[False, True], ids=["ltr", "rtl"])
def rtl(qapp, request):
    was = qapp.layoutDirection()
    qapp.setLayoutDirection(Qt.LayoutDirection.RightToLeft if request.param
                            else Qt.LayoutDirection.LeftToRight)
    yield request.param
    qapp.setLayoutDirection(was)


def _plain(name):
    return icons.pixmap(name, 24, INK).toImage()


def _shown(icon):
    return icon.pixmap(QSize(24, 24), 1.0).toImage()


@pytest.mark.parametrize("name, other", [
    ("back", "forward"), ("forward", "back"), ("nav_back", "nav_next"),
    ("nav_next", "nav_back"), ("fold", "fold_back"), ("panel_open", "panel_open_rtl"),
    ("panel_close", "panel_close_rtl")])
def test_a_reading_arrow_turns_round(qapp, rtl, name, other):
    want = _plain(other if rtl else name)
    assert _shown(icons.icon(name, INK)) == want
    button, label = QPushButton(), QLabel()
    icons.set_icon(button, name, INK, size=24)
    icons.set_label_icon(label, name, INK, size=24)
    assert _shown(button.icon()) == want
    assert label.pixmap().toImage().convertToFormat(want.format()) == want


@pytest.mark.parametrize("name", ["next", "play", "undo", "redo", "undo_line", "redo_line",
                                  "fold_open", "fold_back", "volume", "clock", "reload"])
def test_the_rest_stay_as_they_are(qapp, rtl, name):
    assert _shown(icons.icon(name, INK)) == _plain(name)


def _side(img) -> int:
    """Which side the arrow's head is on: 1 right, -1 left (its rows with ink off the shaft)."""
    bg = img.pixelColor(0, img.height() // 2)
    ink = [(x, y) for y in range(img.height()) for x in range(img.width())
           if abs(img.pixelColor(x, y).lightness() - bg.lightness()) > 60]
    xs, ys = [x for x, _y in ink], [y for _x, y in ink]
    shaft = (min(ys) + max(ys)) / 2
    head = [x for x, y in ink if abs(y - shaft) > (max(ys) - min(ys)) / 4]
    return 1 if sum(head) / len(head) > (min(xs) + max(xs)) / 2 else -1


def test_settings_back_arrow(window, rtl):  # noqa: F811
    """It paints itself (heading._BackArrow), so it's looked at, not its icon."""
    back = window.setctl.open_settings("about").back_btn
    img = back.grab().toImage()
    mid, r = img.rect().center(), 11
    assert _side(img.copy(mid.x() - r, mid.y() - r, 2 * r, 2 * r)) == (1 if rtl else -1)
