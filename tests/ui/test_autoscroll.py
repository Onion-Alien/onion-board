"""The mouse wheel pressed over anything that scrolls scrolls it by moving the mouse
(autoscroll.py), and a touchpad's small wheel steps add up to what a wheel's notch does."""
import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QLabel, QListWidget, QPushButton, QScrollArea,
                               QSlider, QTableWidget, QVBoxLayout, QWidget)

from soundboard.ui.kit import autoscroll
from soundboard.ui.kit.controls.volpresets import _ExactBox
from soundboard.ui.kit.wheelguard import no_wheel

MID, LEFT, NONE = (Qt.MouseButton.MiddleButton, Qt.MouseButton.LeftButton,
                   Qt.KeyboardModifier.NoModifier)


def wheel(w, dy, dx=0, mods=NONE):
    c = QPointF(w.width() / 2, w.height() / 2)
    ev = QWheelEvent(c, w.mapToGlobal(c), QPoint(), QPoint(dx, dy), Qt.MouseButton.NoButton,
                     mods, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(w, ev)


class Page:
    """A window with a long page of buttons, and a pretend mouse."""

    def __init__(self, monkeypatch, area=None):
        self.auto = autoscroll.install(QApplication.instance())
        self.mouse = QPoint(200, 200)
        monkeypatch.setattr(self.auto, "_pos", lambda: self.mouse)
        self.clicks = []
        if area is None:
            area = QScrollArea()
            area.setWidgetResizable(True)
            body = QWidget()
            lay = QVBoxLayout(body)
            for i in range(80):
                b = QPushButton(f"Row {i}")
                b.setMinimumHeight(40)
                b.clicked.connect(lambda _c=False, i=i: self.clicks.append(i))
                lay.addWidget(b)
            area.setWidget(body)
        self.area, self.bar = area, area.verticalScrollBar()
        area.resize(400, 400)
        area.show()
        QTest.qWait(20)
        self.win = area.window().windowHandle()
        self.auto.watch(self.win)

    def press(self, button=MID, at=QPoint(200, 200)):
        QTest.mousePress(self.win, button, NONE, at)

    def let_go(self, button=MID, at=QPoint(200, 200)):
        QTest.mouseRelease(self.win, button, NONE, at)


@pytest.fixture
def page(qapp, monkeypatch):
    p = Page(monkeypatch)
    yield p
    p.auto.stop()
    p.area.close()
    p.area.deleteLater()


def test_click_and_move_scrolls_until_the_next_click(page):
    page.press()
    page.let_go()
    assert page.auto.area is page.area, "let go without moving: it stays on"
    QTest.qWait(50)
    assert page.bar.value() == 0, "nothing moves while the mouse is on the mark"
    page.mouse = page.mouse + QPoint(0, 120)
    QTest.qWait(150)
    down = page.bar.value()
    assert down > 20
    page.mouse = page.mouse - QPoint(0, 240)
    QTest.qWait(400)
    assert page.bar.value() < down, "above the mark: back up"
    page.press(LEFT)
    page.let_go(LEFT)
    assert page.auto.area is None
    assert page.clicks == [], "the click that ends it presses nothing"
    assert QApplication.overrideCursor() is None
    page.press(LEFT)
    page.let_go(LEFT)
    assert len(page.clicks) == 1, "the next one does"


def test_hold_and_move_ends_on_letting_go(page):
    page.press()
    page.mouse = page.mouse + QPoint(0, 100)
    QTest.qWait(120)
    page.let_go(at=QPoint(200, 300))
    assert page.auto.area is None
    at = page.bar.value()
    assert at > 0
    QTest.qWait(60)
    assert page.bar.value() == at


def test_esc_the_wheel_and_a_closed_page_end_it(page):
    for end in (lambda: QTest.keyClick(page.win, Qt.Key.Key_Escape),
                lambda: page.area.widget().hide() or page.area.hide()):
        page.press()
        page.let_go()
        assert page.auto.area is not None
        end()
        QTest.qWait(40)
        assert page.auto.area is None


def test_nothing_to_scroll_leaves_the_click_alone(qapp, monkeypatch):
    short = QScrollArea()
    short.setWidget(QLabel("short"))
    p = Page(monkeypatch, short)
    p.press()
    assert p.auto.area is None and QApplication.overrideCursor() is None
    p.let_go()
    short.close()
    short.deleteLater()


def test_a_widget_can_keep_the_middle_button(page):
    b = page.area.findChildren(QPushButton)[4]
    b.takes_middle = lambda: True
    page.press(at=b.mapTo(page.area, b.rect().center()))
    assert page.auto.area is None
    page.let_go()


def test_a_bar_that_snaps_to_rows_still_moves(page):
    """The board behind a playing sound's picture puts its bar back on whole rows."""
    axis = autoscroll._Axis(page.bar, 1)
    page.bar.valueChanged.connect(lambda v: page.bar.setValue(round(v / 100) * 100))
    for _i in range(40):
        axis.move(5)
    assert page.bar.value() == 200


def _crumbs_match_a_notch(w, bar):
    wheel(w, -120)
    notch = bar.value()
    bar.setValue(0)
    seen = []
    for _i in range(12):
        wheel(w, -10)
        seen.append(bar.value())
    assert notch > 0 and abs(seen[-1] - notch) <= 2
    assert len(set(seen)) >= 10, f"smooth, not in jumps: {seen}"


@pytest.mark.parametrize("kind", [QListWidget, QTableWidget])
def test_touchpad_scrolls_lists_smoothly(qapp, kind):
    if kind is QListWidget:
        w = QListWidget()
        w.addItems([f"Row {i}" for i in range(200)])
    else:
        w = QTableWidget(200, 2)
    w.resize(300, 300)
    w.show()
    QTest.qWait(20)
    _crumbs_match_a_notch(w.viewport(), w.verticalScrollBar())
    w.close()
    w.deleteLater()


def test_sideways_swipe_over_a_slider_does_not_move_the_page(page):
    s = QSlider(Qt.Orientation.Horizontal)
    page.area.widget().layout().insertWidget(0, s)
    no_wheel(s)
    QTest.qWait(20)
    wheel(s, 0, dx=-120)
    assert page.bar.value() == 0
    wheel(s, -120)
    assert page.bar.value() > 0


def test_touchpad_on_the_volume_box_goes_both_ways(qapp):
    box = _ExactBox()
    box.setRange(0, 300)
    box.setValue(100)
    for _i in range(12):
        wheel(box, 10)
    assert box.value() == 101
    for _i in range(12):
        wheel(box, -10)
    assert box.value() == 100
