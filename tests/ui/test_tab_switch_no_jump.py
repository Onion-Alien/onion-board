"""Switching category tabs never flashes a half-done frame: the switch is laid out at
once, so the first frame painted after the click is the finished one. Only a tab with
subcategories shows the chip row; All and the other tabs leave no empty gap above the
pads."""
import pytest
from PySide6.QtCore import QPoint
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication

from test_mainwindow import window as main_window  # noqa: F401  (the real MainWindow)


@pytest.fixture
def window(main_window):  # noqa: F811
    return main_window


def _board(w, width):
    if QApplication.platformName() == "offscreen":   # (never the real mouse)
        # an earlier test can leave the pointer where a card will be: its hover fade then
        # runs between two pictures. Before the window shows: moved off it later, offscreen
        # Qt sends no Leave and the card stays lit
        QCursor.setPos(QPoint(-60, -60))
        QApplication.processEvents()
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
def test_only_a_tab_with_subcategories_shows_the_chip_row(window, width):
    w = window
    _board(w, width)
    _click_tab(w, "")
    QApplication.processEvents()
    top = _where(w)
    for name in ("Plain", "Memes", "", "Empty", "Memes", "Plain", ""):
        _click_tab(w, name)
        QApplication.processEvents()
        assert w.catctl._sub_row.isHidden() == (name != "Memes"), name or "All"
        if name != "Memes":   # no empty strip held open above the pads
            assert _where(w) == top, f"{name or 'All'}: a gap above the pads"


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


def _frame(w, page):
    """What the page shows now, and where Bun is on it. He moves and talks all the time
    on an empty tab, so his own box is blanked out: only where it sits counts."""
    from PySide6.QtCore import QRect, Qt
    from PySide6.QtGui import QPainter
    shot = page.grab()
    bun = w.grid.bun
    if not bun.isVisibleTo(page):
        return shot.toImage(), None
    box = QRect(bun.mapTo(page, QPoint(0, 0)), bun.size())
    p = QPainter(shot)
    p.fillRect(box, Qt.GlobalColor.black)
    p.end()
    return shot.toImage(), box


@pytest.mark.parametrize("width", [1100, 640])
def test_the_first_frame_after_a_click_is_the_finished_one(window, width):
    """A real click on each tab: what the next paint shows (no event loop pass yet)
    is exactly what it shows once settled. No tabs dropped low, no hole where the
    chip row was, sliding up a frame later."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    w = window
    _board(w, width)
    tabs = w.catctl.cat_tabs
    w.resize(width, 600)
    page = w.cat_bar.parentWidget()   # toolbar, tabs, chips and pads (not the animated logo)
    _click_tab(w, "")
    QApplication.processEvents()
    for name in ("Plain", "Memes", "", "Memes", "Plain", "Empty", "Memes", ""):
        i = w.cfg.categories.index(name) + 1 if name else 0
        QTest.mouseClick(tabs, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                         tabs.tabRect(i).center())
        first = _frame(w, page)
        for _ in range(4):
            QApplication.processEvents()
        assert first == _frame(w, page), \
            f"{name or 'All'}: the first frame was not the finished one"
