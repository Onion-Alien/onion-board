"""The mouse wheel over the category tabs moves the row along when they don't all fit."""
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication

from test_mainwindow import window  # noqa: F401  (fixture)


def _wheel(tb, dy=0, dx=0) -> bool:
    pos = QPoint(60, tb.height() // 2)
    ev = QWheelEvent(QPointF(pos), QPointF(tb.mapToGlobal(pos)), QPoint(), QPoint(dx, dy),
                     Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                     Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(tb, ev)
    QApplication.processEvents()
    return ev.isAccepted()


def _tabs(window, n, width=640):  # noqa: F811
    window.cfg.categories = [f"Category {i}" for i in range(n)]
    window.catctl._fill_categories()
    window.resize(width, 600)
    window.tabs.setCurrentWidget(window.sounds_page)
    window.show()
    QApplication.processEvents()
    assert window.catctl.cat_tabs.isVisible()
    return window.catctl.cat_tabs


def test_view_tools_leave_room_for_categories_when_resizing(window, qapp):  # noqa: F811
    tabs = _tabs(window, 0, width=1360)
    window.cfg.categories = ["FX", "Fun", "Game"]
    window.catctl._fill_categories()
    tools = window.view_tools
    # Some offscreen platforms have only a wide fixed-pitch fallback font.
    narrow = 500 if tabs.fontMetrics().horizontalAdvance("i") > 7 else 440
    for width in (narrow, 660, 1360, narrow, 1360):
        window.resize(width, 812)
        window.fitctl._refit()
        qapp.processEvents()
        assert tabs.isVisible() and tools.isVisible()
        assert tabs.width() >= tabs.sizeHint().width()
        assert not tools.geometry().intersects(tabs.geometry())
        if width == narrow:
            assert tools.y() >= tabs.geometry().bottom()
        if width == 1360:
            assert tools.x() > tabs.geometry().right()


def test_wheel_moves_the_row_and_keeps_the_category(window):  # noqa: F811
    tb = _tabs(window, 14)
    picked, start = tb.currentIndex(), tb.tabRect(0).x()
    assert tb.tabRect(tb.count() - 1).right() > tb.width()
    _wheel(tb, -120)
    one = tb.tabRect(0).x()
    assert one < start
    _wheel(tb, 120)
    assert tb.tabRect(0).x() > one
    for _i in range(30):
        assert _wheel(tb, -120)      # taken at the end too: the page under it stays put
    assert tb.tabRect(tb.count() - 1).right() <= tb.width()
    for _i in range(30):
        assert _wheel(tb, 120)
    assert tb.tabRect(0).x() == start
    assert tb.currentIndex() == picked


def test_touchpad_crumbs_add_up_to_one_step(window):  # noqa: F811
    tb = _tabs(window, 14)
    start = tb.tabRect(0).x()
    for _i in range(3):
        _wheel(tb, dx=-30)
    assert tb.tabRect(0).x() == start
    _wheel(tb, dx=-30)
    assert tb.tabRect(0).x() < start


def test_wheel_is_passed_on_when_every_tab_fits(window):  # noqa: F811
    tb = _tabs(window, 2, 1200)
    x, picked = tb.tabRect(0).x(), tb.currentIndex()
    _wheel(tb, -120)
    assert (tb.tabRect(0).x(), tb.currentIndex(), tb._wheel) == (x, picked, 0)
