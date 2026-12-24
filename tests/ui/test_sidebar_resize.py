"""Bounded edge dragging supplements the rail's keyboard-accessible toggle."""
import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QCursor, QMouseEvent
from PySide6.QtWidgets import QLabel, QPushButton, QWidget
from test_mainwindow import window  # noqa: F401
from soundboard.ui.rail.sidebar import (FULL_W, OPEN_W, SHUT_W, SNAP_W, SideRail, SideTabs,
                                          _Arrow)


def _event(qapp, handle, kind, x):
    event = QMouseEvent(kind, QPointF(3, 20), QPointF(x, 100),
                        Qt.LeftButton if kind != QEvent.MouseMove else Qt.NoButton,
                        Qt.LeftButton if kind != QEvent.MouseButtonRelease else Qt.NoButton,
                        Qt.NoModifier)
    qapp.sendEvent(handle, event)
    qapp.processEvents()


@pytest.mark.parametrize("rtl", [False, True])
def test_drag_edge_clamps_width_and_saves_only_the_released_state(qapp, rtl):
    tabs = SideTabs()
    tabs.addTab(QWidget(), "Sounds")
    saved = []
    rail = SideRail(tabs, QWidget(), QLabel(), QLabel(), [], False, on_open=saved.append)
    rail.setLayoutDirection(Qt.RightToLeft if rtl else Qt.LeftToRight)
    rail.resize(SHUT_W, 600)
    rail.show()
    qapp.processEvents()
    handle = rail.resize_handle
    direction = -1 if rtl else 1
    try:
        _event(qapp, handle, QEvent.MouseButtonPress, 300)
        _event(qapp, handle, QEvent.MouseMove, 300 + 70 * direction)
        assert rail.width() == SHUT_W + 70 and saved == []
        _event(qapp, handle, QEvent.MouseMove, 300 + 600 * direction)
        assert rail.width() == OPEN_W
        _event(qapp, handle, QEvent.MouseButtonRelease, 300 + 600 * direction)
        assert rail.is_open() and saved == [True]
        _event(qapp, handle, QEvent.MouseButtonPress, 300)
        _event(qapp, handle, QEvent.MouseMove, 300 - 600 * direction)
        assert rail.width() == SHUT_W
        _event(qapp, handle, QEvent.MouseButtonRelease, 300 - 600 * direction)
        assert not rail.is_open() and saved == [True, False]
        rail.toggle.click()
        assert rail.is_open() and rail.width() == OPEN_W
    finally:
        rail.close()


def test_short_drag_snaps_back_without_changing_saved_preference(qapp):
    tabs = SideTabs()
    tabs.addTab(QWidget(), "Sounds")
    saved = []
    rail = SideRail(tabs, QWidget(), QLabel(), QLabel(), [], False, on_open=saved.append)
    rail.drag_width(SHUT_W + 20)
    rail.finish_resize()
    assert rail.width() == SHUT_W and not rail.is_open() and saved == []
    rail.squeeze(True)   # a narrow window: its edge still takes the mouse
    _event(qapp, rail.resize_handle, QEvent.MouseButtonPress, 300)
    assert rail.resize_handle._start is not None
    assert not rail.toggle.isHidden()
    rail.close()


def test_shut_until_snap_then_full_while_dragging(qapp):
    tabs = SideTabs()
    tabs.addTab(QWidget(), "Sounds")
    settings = QPushButton()
    settings.setProperty("railtext", "Settings")
    rail = SideRail(tabs, QWidget(), QLabel("Onion Board"), QLabel("v1.0"), [], False,
                    foot=[settings])
    rail.resize(SHUT_W, 600)
    rail.show()
    try:
        full = rail._full_fit()
        assert FULL_W < full <= OPEN_W
        for width in range(SHUT_W, OPEN_W + 1, 3):
            rail.drag_width(width)
            qapp.processEvents()
            named = bool(rail.buttons[0].text().strip())
            # the shut column until SNAP_W, then open all the way: no half-open layout
            assert named == (width >= SNAP_W) == rail.brand.isVisible()
            assert not named or rail._target_width() == OPEN_W
            assert rail.byline.isVisible() == named
            assert settings.text() == ""
            assert not named or rail.rect().contains(rail.brand.geometry())
        rail.finish_resize()
    finally:
        rail.close()


@pytest.mark.parametrize("rtl", [False, True])
def test_dot_stays_beside_the_arrow_at_every_width(qapp, rtl):
    arrow = _Arrow()
    arrow.setLayoutDirection(Qt.RightToLeft if rtl else Qt.LeftToRight)
    for width in (34, 70, 116, 159, 190):
        arrow.resize(width, 38)
        assert arrow.dot_rect().center().x() - width / 2 == (-8 if rtl else 8)
    arrow.close()


@pytest.mark.parametrize("kind", [QEvent.Move, QEvent.Resize, QEvent.Show, QEvent.Hide])
def test_tab_geometry_invalidates_the_rail_live_stripe(qapp, monkeypatch, kind):
    tabs = SideTabs()
    tabs.addTab(QWidget(), "Sounds")
    rail = SideRail(tabs, QWidget(), QLabel(), QLabel(), [], False)
    updates = []
    monkeypatch.setattr(rail, "update", lambda: updates.append(True))
    rail.eventFilter(rail.buttons[0], QEvent(kind))
    assert updates, "The playing stripe outside the button must also be erased"
    rail.close()


def _settle(qapp, s=0.2):
    """Events for a moment: the rail's layout finishes in timers posted while it runs."""
    import time
    t = time.monotonic()
    while time.monotonic() - t < s:
        qapp.processEvents()


def _still_parts(rail):
    """What must not move when the rail opens, shuts or is dragged, measured from its
    outer edge: the onion, each tab's top and height, the ink of its icon, the foot's
    last row (the arrow's height and top)."""
    rtl = rail.isRightToLeft()
    img = rail.grab().toImage()

    def outer(x, w):
        return rail.width() - x - w if rtl else x

    places = {}
    logo = rail.logo.mapTo(rail, QPoint())
    places["logo"] = (outer(logo.x(), rail.logo.width()), logo.y(), rail.logo.width(),
                      rail.logo.height())
    for b in rail.buttons:
        # (the current one: its fill isn't ink; a "New" pill sits on the icon when shut)
        if not b.isVisible() or b.isChecked() or b.is_new():
            continue
        at = b.mapTo(rail, QPoint())
        # the icon is in the first 28 px from the button's outer edge, the words past it
        box = QRect(at.x() + b.width() - 28 if rtl else at.x(), at.y(), 28, b.height())
        back = img.pixelColor(box.left() + 1, box.top() + b.height() // 2)
        ink = [(x, y) for x in range(box.left(), box.right() + 1)
               for y in range(box.top(), box.bottom() + 1)
               if sum(abs(a - c) for a, c in zip(img.pixelColor(x, y).getRgb()[:3],
                                                 back.getRgb()[:3])) > 60]
        assert ink, b.accessibleName()
        xs = [outer(x, 1) for x, _y in ink]
        ys = [y for _x, y in ink]
        places[f"tab {b.index}"] = (at.y(), b.height(), min(xs), max(xs), min(ys), max(ys))
    toggle = rail.toggle.mapTo(rail, QPoint())
    places["arrow's row"] = (toggle.y(), rail.toggle.height())
    return places


@pytest.mark.parametrize("direction", [Qt.LeftToRight, Qt.RightToLeft])
def test_nothing_moves_when_it_opens_shuts_or_is_dragged(window, qapp, direction):  # noqa: F811
    """The icons and rows stay where they are: from the very first click (the buttons
    came out shorter until then), and all the way along a drag (the column slid with the
    edge, then jumped back when the rail opened)."""
    window.setLayoutDirection(direction)
    window.resize(1180, 800)   # keep all nine tabs in the same layout throughout the drag
    window.show()
    # the pointer off the rail: offscreen it stays wherever an earlier test in this process
    # left it, and a tab under it is filled in until the rail shuts away from it
    QCursor.setPos(window.mapToGlobal(window.rect().center()))
    _settle(qapp)
    rail = window.rail
    assert rail.is_open()
    # Start-up work still finishing (sounds coming in, a tab's icon redrawn) can change
    # the rail for a moment: measure once it has held still for half a second.
    first, held = _still_parts(rail), 0
    for _ in range(40):
        _settle(qapp, 0.1)
        now = _still_parts(rail)
        held = held + 1 if now == first else 0
        first = now
        if held >= 5:
            break

    def same(what):
        _settle(qapp)   # (one pass left the rail half laid out now and then)
        now = _still_parts(rail)
        moved = {k: (first.get(k), now.get(k)) for k in first.keys() | now.keys()
                 if first.get(k) != now.get(k)}
        assert not moved, f"{what}: {moved}"

    rail.toggle.click()
    same("shut")
    rail.toggle.click()
    same("open again")
    rail.toggle.click()
    qapp.processEvents()
    handle = rail.resize_handle
    sign = -1 if direction == Qt.RightToLeft else 1
    _event(qapp, handle, QEvent.MouseButtonPress, 300)
    for width in [*range(SHUT_W, OPEN_W + 1, 7), *range(OPEN_W, SHUT_W - 1, -7)]:
        _event(qapp, handle, QEvent.MouseMove, 300 + (width - SHUT_W) * sign)
        same(f"dragged to {width}")
    _event(qapp, handle, QEvent.MouseButtonRelease, 300)
    same("let go shut")
    assert not rail.is_open() and rail.width() == SHUT_W
    rail.set_open(True)
    same("open at the end")
