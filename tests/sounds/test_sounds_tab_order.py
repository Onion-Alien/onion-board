"""Tab and Shift+Tab through the Sounds page, with real key presses: the toolbar, the
categories' row, the subcategories, then the pads, in every size of the toolbar."""
from __future__ import annotations

import pytest
from PySide6.QtCore import Qt, qInstallMessageHandler
from PySide6.QtGui import QAccessible
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton
from test_mainwindow import window as main_window  # noqa: F401  (the real MainWindow)

WIDTHS = (1700, 1100, 800, 600, 520)   # every step of the toolbar, words down to icons


@pytest.fixture
def qt_said():
    """What Qt warned about from here on, the window being built included."""
    said: list[str] = []
    before = qInstallMessageHandler(lambda _kind, _ctx, msg: said.append(msg))
    yield said
    qInstallMessageHandler(before)


@pytest.fixture(params=[Qt.LayoutDirection.LeftToRight, Qt.LayoutDirection.RightToLeft],
                ids=["ltr", "rtl"])
def direction(request, qapp):
    qapp.setLayoutDirection(request.param)
    yield request.param
    qapp.setLayoutDirection(Qt.LayoutDirection.LeftToRight)


@pytest.fixture
def window(qt_said, direction, main_window):  # noqa: F811
    w = main_window
    w.cfg.categories[:] = ["Memes", "Games"]
    w.cfg.subcategories["Memes"] = ["Loud", "Short"]
    for m in w.cfg.sounds:
        m.tags = ["Memes"]
    w.catctl._fill_categories()
    w.tabs.setCurrentWidget(w.sounds_page)
    w.show()
    w.activateWindow()
    QTest.qWaitForWindowActive(w)
    return w


def _chips(w):
    flow = w.catctl._sub_flow
    chips = [flow.itemAt(i).widget() for i in range(flow.count())]
    return [c for c in chips if c.isVisibleTo(w)]


def _as_it_reads(w):
    """The controls above the pads in the order they stand on the page, those showing."""
    cat = w.catctl
    toolbar = [w.btn_add, w.btn_more, w.search, w.btn_yt, w.btn_view,
               *w.pad_view_toggle.buttons.values(), w.btn_size]
    row = [cat.cat_tabs, cat.btn_cat_add, w.btn_overlay, w.btn_keys, w.btn_resources]
    return [c for c in (*toolbar, *row, *_chips(w))
            if c.isVisibleTo(w) and c.focusPolicy() & Qt.FocusPolicy.TabFocus]


def _walk(start, key, steps):
    start.setFocus(Qt.FocusReason.TabFocusReason)
    out = [QApplication.focusWidget()]
    for _ in range(steps):
        QTest.keyClick(out[-1], key)
        out.append(QApplication.focusWidget())
    return out


def _check(w):
    want, pads = _as_it_reads(w), w.grid.pads
    # the pads are one stop (the arrows move between them), then the controls under them
    *there, after = _walk(want[0], Qt.Key.Key_Tab, len(want) + 1)
    assert there == [*want, pads[0]]
    assert after not in want and after not in pads
    assert _walk(pads[-1], Qt.Key.Key_Backtab, len(want)) == [pads[-1], *want[::-1]]


def test_tab_goes_as_the_page_reads_at_every_width(window, qapp, qt_said):
    w = window
    for category, chips in (("", 0), ("Memes", 4), ("Games", 0), ("Memes", 4)):
        w.catctl.set_category(category)
        assert len(_chips(w)) == chips   # All, Loud, Short, + Subcategory
        for width in WIDTHS:
            w.resize(width, 750)
            qapp.processEvents()
            w.fitctl._refit()
            qapp.processEvents()
            assert not w.fitctl.is_mini()
            if category != "Games":   # (no pads in it)
                _check(w)
    # picking a subcategory makes the chips anew; other pads after that keep their place
    w.catctl.set_subcategory("Loud")
    w.catctl.set_subcategory("")
    _check(w)
    w.grid.set_pads(w.grid.pads[::-1])
    _check(w)
    assert not [m for m in qt_said if "setTabOrder" in m]


def test_building_the_window_links_only_widgets_of_one_window(window, qt_said):
    """Qt refused one link ("must be in the same window") at every start: the categories'
    row wasn't on the page yet when Tab's order was set."""
    assert not [m for m in qt_said if "setTabOrder" in m]


def test_every_toolbar_button_has_a_name_at_every_width(window, qapp):
    """Add and Library lose their words in a narrow window, and a screen reader then said
    only "button"."""
    w, wordless = window, set()
    for width in WIDTHS:
        w.resize(width, 750)
        qapp.processEvents()
        w.fitctl._refit()
        qapp.processEvents()
        shown = [b for b in w.sounds_toolbar.findChildren(QPushButton) if b.isVisibleTo(w)]
        assert {w.btn_add, w.btn_more} <= set(shown)
        names = {b: QAccessible.queryAccessibleInterface(b).text(QAccessible.Text.Name)
                 for b in shown}
        assert all(names.values()), (width, [b.toolTip() for b in shown if not names[b]])
        assert (names[w.btn_add], names[w.btn_more]) == ("Add", "Library")
        wordless |= {b for b in shown if not b.text()}
    assert {w.btn_add, w.btn_more} <= wordless   # (they did lose their words)
