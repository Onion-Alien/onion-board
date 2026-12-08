"""Back from Free sound packs never leaves the keyboard's ring on the Sounds rail tab:
the page had the focus, and hiding it handed that on as a Tab press does. The ring still
shows when Tab really is pressed."""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from test_mainwindow import window  # noqa: F401 - the real window, offscreen
from soundboard.ui.window.tabcontrol import TAB_INDEX


def _sounds_tab(w):
    return next(b for b in w.rail.buttons if b.index == TAB_INDEX["sounds"])


@pytest.mark.parametrize("how", ["back", "mouse back", "rail"])
def test_back_from_packs_leaves_no_ring(window, how):  # noqa: F811
    w = window
    w.resize(1200, 760)
    w.show()
    QApplication.processEvents()
    dlg = w.impctl.show_packs()
    QTest.qWait(300)
    assert dlg.isAncestorOf(QApplication.focusWidget())
    if how == "back":
        QTest.mouseClick(dlg.btn_done, Qt.MouseButton.LeftButton)
    elif how == "mouse back":
        assert w._mouse_back.press(dlg.search)
    else:
        QTest.mouseClick(_sounds_tab(w), Qt.MouseButton.LeftButton)
    QTest.qWait(300)
    assert not w.impctl.packs_open()
    assert not any(b._kbd_focus for b in w.rail.buttons)
    assert w.sounds_page.isAncestorOf(QApplication.focusWidget()) or \
        QApplication.focusWidget() is w.sounds_page
    tab = _sounds_tab(w)   # Tab to the rail: the ring is there
    tab.setFocus(Qt.FocusReason.TabFocusReason)
    assert tab._kbd_focus
