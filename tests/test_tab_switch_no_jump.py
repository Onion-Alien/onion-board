"""Switching category tabs never moves the pads or flashes a half-done frame. A board
with subcategories keeps the chip row under the tabs on every tab (with or without
subcategories, on All and on an empty tab), and the switch is laid out at once: the
first frame painted after the click is the finished one."""
import pytest
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication

from test_mainwindow import window as main_window  # noqa: F401  (the real MainWindow)


@pytest.fixture
def window(main_window):  # noqa: F811
    return main_window


def _board(w, width):
    w.show()
    w.resize(width, 900)
    w.tabs.setCurrentIndex(0)   # the pads (not Setup)
    for name in ("Memes", "Plain", "Empty"):
        w.catctl.new_category(name=name)
    w.meta("s0").tags = ["Memes"]
    w.meta("s1").tags = ["Memes", "Plain"]
    w.catctl.set_category("Memes")
    w.catctl.new_subcategory("Memes", "s0", "Vine")
    for _ in range(5):
        QApplication.processEvents()


def _where(w):
    """The pads' top edge and the tab row's, in the window."""
    return (w._pad_scroll.mapTo(w, QPoint(0, 0)).y(),
            w.catctl.cat_tabs.mapTo(w, QPoint(0, 0)).y())


def _click_tab(w, name):
    tabs = w.catctl.cat_tabs
    tabs.setCurrentIndex(w.cfg.categories.index(name) + 1 if name else 0)


@pytest.mark.parametrize("width", [1400, 640])
def test_switching_tabs_keeps_the_pads_still(window, width):
    w = window
    _board(w, width)
    home = _where(w)
    for name in ("Plain", "Memes", "", "Empty", "Memes", "Plain", ""):
        _click_tab(w, name)
        assert _where(w) == home, f"{name or 'All'}: moved before the next frame"
        QApplication.processEvents()
        QApplication.processEvents()
        assert _where(w) == home, f"{name or 'All'}: moved once settled"
        assert not w.catctl._sub_row.isHidden()


def test_new_chips_are_placed_before_the_next_frame(window):
    w = window
    _board(w, 1100)
    _click_tab(w, "Plain")
    QApplication.processEvents()
    _click_tab(w, "Memes")   # no event loop pass: what the next paint would show
    chips = [c for c in w.catctl._sub_chips.children()
             if hasattr(c, "isVisibleTo") and c.isVisibleTo(w.catctl._sub_chips)]
    assert len(chips) >= 3   # All, Vine, + Subcategory
    assert all(c.width() > 0 and c.geometry().bottom() <= w.catctl._sub_chips.height()
               for c in chips)
    assert len({c.y() for c in chips}) == 1   # one line, not stacked at 0,0


def test_a_board_without_subcategories_shows_no_chip_row(window):
    w = window
    w.show()
    w.tabs.setCurrentIndex(0)
    w.catctl.new_category(name="Plain")
    for name in ("Plain", ""):
        w.catctl.set_category(name)
        assert w.catctl._sub_row.isHidden()
