"""The foot's shared panel (ui/window/footpanel.py): round the player and the levels
strip, whichever of them shows; and the page's edges, mirrored too."""
import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFrame, QPushButton, QVBoxLayout, QWidget

from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.padlook import EDGE
from soundboard.ui.window.footpanel import INSET, FootPanel
from test_mainwindow import window  # noqa: F401


def _rows(qapp):
    """A page with a foot of plain parts: the player (its row under a header), the strip."""
    page = QWidget()
    player, head, row, strip = QFrame(), QFrame(), QFrame(), QFrame()
    for part, h in ((head, 38), (row, 52), (strip, 52)):
        part.setFixedHeight(h)
    inner = QVBoxLayout(player)
    inner.setContentsMargins(0, 0, 0, 0)
    inner.setSpacing(8)
    inner.addWidget(head)
    inner.addWidget(row)
    foot = FootPanel(player, row, strip)
    lay = QVBoxLayout(page)
    lay.addStretch(1)
    lay.addWidget(foot)
    page.resize(600, 400)
    page.show()
    QTest.qWait(20)
    return page, foot, head


def test_the_panel_goes_round_the_rows_that_show(qapp):
    page, foot, head = _rows(qapp)

    def at(w):
        return QRect(w.mapTo(foot, QPoint(0, 0)), w.size())
    try:
        # from the player's own row (its header stands over the panel) to the strip's foot
        assert foot.back.geometry() == at(foot.row).united(at(foot.strip))
        assert foot.back.geometry().top() > at(head).bottom()
        assert foot.line.isVisible() and foot.line.y() == at(foot.strip).top()
        assert foot.line.width() == foot.back.width() - 2 * INSET
        head.hide()
        QTest.qWait(20)
        assert foot.back.geometry() == at(foot.row).united(at(foot.strip))
        foot.player.hide()
        QTest.qWait(20)
        assert foot.back.geometry() == at(foot.strip) and foot.line.isHidden()
        foot.strip.hide()
        QTest.qWait(20)
        assert foot.back.isHidden() and foot.line.isHidden()
        foot.player.show()
        QTest.qWait(20)
        assert foot.back.geometry() == at(foot.row) and foot.line.isHidden()
    finally:
        page.close()


def test_a_part_freed_before_the_panel_raises_nothing(qapp):
    """Closing the window frees its parts one by one, each sending its last events."""
    import shiboken6
    page, foot, _head = _rows(qapp)
    shiboken6.delete(foot.strip)
    foot.place()
    page.close()


@pytest.mark.parametrize("direction", [Qt.LeftToRight, Qt.RightToLeft])
def test_the_page_shares_its_edges_in_both_directions(window, qapp, direction):  # noqa: F811
    """The toolbar, the categories, the row of cards, the drop hint and the foot start
    and end on the same lines. Mirrored (Arabic), the kept scroll bar's room is on the
    left: the toolbar and the hint sat 16 px off the cards."""
    old = qapp.layoutDirection()
    qapp.setLayoutDirection(direction)
    try:
        window.show()
        window.tabs.setCurrentWidget(window.sounds_page)
        for width in (1360, 1000, 620):
            window.resize(width, 812)
            QTest.qWait(80)
            window.fitctl._refit()
            qapp.processEvents()

            def ends(w, box=None):
                box = box or w.rect()
                left = w.mapTo(window, QPoint(round(box.x()), 0)).x()
                return left, left + round(box.width())
            grid = window.grid
            assert grid.isRightToLeft() == (direction == Qt.RightToLeft)
            bar = ends(window.sounds_toolbar)
            assert ends(window.catctl._cat_row) == bar, width
            assert ends(window.foot.back) == bar, width
            # (a row of cards may be short: the edge they start from)
            first = ends(grid.pads[0], grid.pads[0].rect().adjusted(EDGE, 0, -EDGE, 0))
            side = 1 if direction == Qt.RightToLeft else 0
            assert first[side] == bar[side], width
            hint = ends(grid, grid.drop_area())
            assert abs(hint[0] - bar[0]) <= 10 and abs(hint[1] - bar[1]) <= 10, width
            assert hint[side] == bar[side], width
    finally:
        qapp.setLayoutDirection(old)
        qapp.processEvents()


@pytest.mark.parametrize("name", list(theme.THEMES))
def test_stop_and_skip_are_filled_squares_with_an_edge(qapp, name):
    """Bare icons beside the round Play, they didn't look like buttons."""
    host = QWidget()
    host.setObjectName("footpanel")
    b = QPushButton(host)
    b.setObjectName("transport_stop")
    b.setFixedSize(36, 36)
    host.setStyleSheet(theme.stylesheet(name))
    t = theme.tokens(name)
    img = b.grab().toImage()
    assert img.pixelColor(18, 18).name() == t["btn"].lower()
    edge = img.pixelColor(18, 0).name()
    assert theme._contrast(edge, t["panel"]) >= 3
    host.deleteLater()


def test_the_player_bars_stop_and_skip_arent_bare_icons(window):  # noqa: F811
    for b in (window.btn_st, window.btn_skip):
        assert b.objectName() == "transport_stop" and not b.property("footquiet")
    for b in (window.speed_btn, window.btn_repeat, window.btn_overlap):
        assert b.property("footquiet")
