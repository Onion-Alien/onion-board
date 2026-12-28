"""Walking Tab's order must not leave PySide thinking one widget owns another.

The tab order put a lazily made page's controls after the rail by walking the focus
chain to its end, which handed back the main window: PySide then counted the window as
a child of that page's last button. Removing Onion Pocket destroyed that button, PySide
marked the Python side of everything under the window as deleted, and the next switch
to Sounds raised "Internal C++ object (QSpacerItem) already deleted" in the toolbar."""
from __future__ import annotations

import re
import sys
import traceback
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QListWidget, QPushButton,
                               QScrollArea, QSystemTrayIcon, QTextEdit, QVBoxLayout, QWidget)
from shiboken6 import Shiboken
from test_mainwindow import window  # noqa: F401
from test_modals import wait_for

import soundboard
from soundboard.features.sounds.overlays.overlayeditor import open_editor
from soundboard.ui.kit.layout.focuschain import next_in_focus, previous_in_focus


def _pyside_parent(o) -> str | None:
    """The type of `o`'s parent as PySide keeps it (not Qt's parent)."""
    m = re.search(r"parent\.+ <(\S+) at", Shiboken.dump(o))
    return m.group(1) if m else None


def test_steps_leave_no_false_parent(qapp):
    win = QWidget()
    lay = QHBoxLayout(win)
    lay.addStretch(0)
    borrowed = lay.itemAt(0)   # a wrapper PySide made for Qt's own item
    page = QWidget(win)
    first, last = QPushButton(page), QPushButton(page)
    assert next_in_focus(first) is last
    assert next_in_focus(last) is win   # the chain is a ring: back to the window
    assert previous_in_focus(win) is last
    assert _pyside_parent(win) is None
    assert _pyside_parent(last).endswith("QWidget")   # its page, as in Qt
    last.deleteLater()
    del last
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert len(page.findChildren(QPushButton)) == 1
    # the button going took nothing else with it
    assert Shiboken.isValid(borrowed) and Shiboken.isValid(first)
    win.deleteLater()


def test_steps_over_scroll_bars(qapp):
    """A scroll bar's Qt parent is a private container PySide wraps only for the step:
    the scroll bar handed back must still be usable afterwards (it raised "Internal C++
    object (QScrollBar) already deleted" while the start-up tab was made)."""
    import gc
    win = QWidget()
    lay = QVBoxLayout(win)
    for kind in (QScrollArea, QListWidget, QTextEdit):
        lay.addWidget(kind())
    last = QPushButton(win)
    lay.addWidget(last)
    w, seen = last, set()
    for _ in range(60):
        w = previous_in_focus(w)
        gc.collect()
        assert w is not None
        w.focusPolicy()   # raised on the scroll bars
        seen.add(type(w).__name__)
        if w is win:
            break
    assert w is win and "QScrollBar" in seen
    w = win
    for _ in range(60):
        w = next_in_focus(w)
        gc.collect()
        assert w is not None
        w.focusPolicy()
        if w is win:
            break
    assert w is win
    win.deleteLater()


def test_remove_pocket_then_back_to_sounds(window, qapp):  # noqa: F811
    """The live run's order: every lazy tab made (Pocket last), the Pocket tab's last
    button destroyed, then Sounds again: its toolbar lays out with no error."""
    assert _pyside_parent(window) is None
    window.resize(1920, 740)
    window.show()
    window.tabctl._open_tab("pocket")
    button = window.pocket.btn_remove
    button.deleteLater()
    del button
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not any(b.text() == "Remove Onion Pocket"
                   for b in window.pocket.findChildren(QPushButton))
    window.tabctl._open_tab("sounds")
    window.resize(1800, 740)   # the side rail dragged: the toolbar moves its buttons again
    assert wait_for(qapp, window.btn_resources.isVisible)


@pytest.mark.parametrize("forward", [True, False])
def test_tab_in_the_overlay_editor(window, qapp, monkeypatch, forward):  # noqa: F811
    """Tab past the editor's last control walks on through the window behind it. PySide then
    counted the window as that control's child, and closing the editor marked what Qt had
    made in the window as deleted: the tray menu's Bun item, which the next theme change
    ran into."""
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
    if window.tray is None:
        window._init_tray()
    window.show()
    page = open_editor(window)
    first = page.focusWidget()
    for _ in range(300):   # all the way round, through the window
        page.focusNextPrevChild(forward)
        if page.focusWidget() is first:
            break
    assert page.focusWidget() is first
    assert _pyside_parent(window) is None
    page.close_editor()
    del page, first
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert Shiboken.isValid(window._tray_bun)


def test_the_library_menu_after_tab_in_the_overlay_editor(window, qapp, monkeypatch):  # noqa: F811
    """The same trap, one menu further: after Tab past the editor's last control and Esc,
    Free sound packs and This category... counted as deleted, so each opening of the
    Library menu was two errors, and what it shows no longer followed Offline mode or the
    open category."""
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda kind, e, tb: errors.append(
        (str(e), traceback.extract_tb(tb)[-1].name)))
    window.show()
    page = open_editor(window, "sounds")
    first = page.focusWidget()
    for _ in range(300):   # all the way round, with the key itself
        QTest.keyClick(page.focusWidget() or page, Qt.Key.Key_Tab)
        if page.focusWidget() is first:
            break
    QTest.keyClick(page, Qt.Key.Key_Escape)
    del page, first
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    window.cfg.category = ""
    window.btn_more.menu().aboutToShow.emit()
    assert errors == []
    assert window._packs_act.isVisible() and not window._act_export_cat.isEnabled()


def test_edit_voice_after_tab_in_the_overlay_editor(window, qapp, monkeypatch):  # noqa: F811
    """The same trap on the Voice tab: the page the Edit voice panel slides over counted as
    deleted, so a voice's Edit voice button was an error and no panel, until a restart."""
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda kind, e, tb: errors.append(
        (str(e), [f"{f.name}:{f.lineno}" for f in traceback.extract_tb(tb)])))
    window.resize(1300, 800)
    window.show()
    window.tabctl._open_tab("voice")
    page = open_editor(window, "sounds")
    first = page.focusWidget()
    for _ in range(300):   # all the way round, with the key itself
        QTest.keyClick(page.focusWidget() or page, Qt.Key.Key_Tab)
        if page.focusWidget() is first:
            break
    QTest.keyClick(page, Qt.Key.Key_Escape)
    del page, first
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    voice = window.voice
    tile = voice.fx._tile["Chipmunk"]
    voice._scroll.ensureWidgetVisible(tile)
    QTest.mouseClick(tile, Qt.MouseButton.LeftButton, pos=tile.tool_rect("sliders").center())
    assert errors == []
    drawer = voice.drawer
    assert drawer.isVisible() and drawer.key == "Chipmunk"
    # slid all the way in: its right edge on the page's
    assert wait_for(qapp, lambda: drawer.geometry().right() == drawer.parent().rect().right())


def test_the_focus_chain_is_only_walked_through_focuschain():
    root = Path(soundboard.__file__).parent
    raw = [p.relative_to(root).as_posix() for p in root.rglob("*.py")
           if re.search(r"(next|previous)InFocusChain\(", p.read_text(encoding="utf-8"))]
    assert raw == ["ui/kit/layout/focuschain.py"]
