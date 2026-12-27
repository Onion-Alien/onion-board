"""The cards / list switch, with the keyboard."""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton, QVBoxLayout, QWidget

from soundboard.ui.kit.panels.panel import ViewToggle


@pytest.fixture
def row(qapp):
    host = QWidget()
    lay = QVBoxLayout(host)
    before, toggle, after = QPushButton("Before"), ViewToggle("grid"), QPushButton("After")
    for w in (before, toggle, after):
        lay.addWidget(w)
    host.show()
    host.activateWindow()
    QTest.qWaitForWindowActive(host)
    yield host, before, toggle, after
    host.close()
    host.deleteLater()


def test_tab_reaches_the_button_left_in_a_narrow_window(row):
    """Once Tab had been on it in a wide window, narrow (only the other view's button
    shows) it went past."""
    host, before, toggle, after = row
    grid, listed = toggle.buttons["grid"], toggle.buttons["list"]
    before.setFocus()
    QTest.keyClick(before, Qt.Key.Key_Tab)
    assert host.focusWidget() is grid
    before.setFocus()
    toggle.set_compact(True)
    QTest.keyClick(before, Qt.Key.Key_Tab)
    assert host.focusWidget() is listed
    QTest.keyClick(listed, Qt.Key.Key_Tab)
    assert host.focusWidget() is after
    QTest.keyClick(after, Qt.Key.Key_Backtab)
    for view, left in (("list", grid), ("grid", listed)):   # Space: there and back
        QTest.keyClick(host.focusWidget(), Qt.Key.Key_Space)
        assert toggle.view() == view and host.focusWidget() is left
        before.setFocus()
        QTest.keyClick(before, Qt.Key.Key_Tab)
        assert host.focusWidget() is left
    before.setFocus()
    toggle.set_compact(False)   # wide again: the picked one, not the last one used
    QTest.keyClick(before, Qt.Key.Key_Tab)
    assert toggle.view() == "grid" and host.focusWidget() is grid
    QTest.keyClick(grid, Qt.Key.Key_Right)   # the arrows still pick the other
    assert toggle.view() == "list" and host.focusWidget() is listed
