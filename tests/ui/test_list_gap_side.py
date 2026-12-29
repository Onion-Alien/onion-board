"""The gap between a list's rows and its scroll bar is on the bar's side: on the right, and on
the left when the app reads right to left (steadyscroll.sided)."""
import pytest
from conftest import process_events
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QLabel, QScrollArea, QWidget
from test_appspanel import tab  # noqa: F401
from test_mainwindow import window  # noqa: F401

from engine.capture.appaudio import App


@pytest.fixture(params=[False, True], ids=["ltr", "rtl"], autouse=True)
def rtl(qapp, request):
    was = qapp.layoutDirection()
    qapp.setLayoutDirection(Qt.LayoutDirection.RightToLeft if request.param
                            else Qt.LayoutDirection.LeftToRight)
    yield request.param
    qapp.setLayoutDirection(was)


@pytest.fixture
def host(qapp):
    w = QWidget()
    w.resize(700, 500)
    w.show()
    yield w
    w.close()
    w.deleteLater()


def _gaps(qapp, area, rtl):
    """What a list keeps free beside its rows: at the start of a line, and at its end, where
    its scroll bar is."""
    bar, page = area.verticalScrollBar(), area.widget()
    if not bar.isVisible():
        area.setFixedHeight(60)
    assert process_events(qapp, bar.isVisible)
    process_events(qapp, lambda: False, timeout=0.2)   # (laid out at its last width)
    view = area.viewport().geometry()
    at = bar.mapTo(area, QPoint(0, 0)).x()
    assert (at < view.left()) if rtl else (at > view.right())
    inside = page.layout().contentsRect()
    free = inside.left(), page.width() - 1 - inside.right()
    return free[::-1] if rtl else free


def test_up_next(qapp, host, rtl):
    from soundboard.ui.player.upnext import UpNextPopup, Waiting
    pop = UpNextPopup(host, on_clear=lambda: None)
    pop.open_at(host, [Waiting(f"Sound {i}", lambda: None, lambda: None, lambda: None,
                               lambda to: None) for i in range(40)])
    assert _gaps(qapp, pop.list_area, rtl) == (0, 8)
    pop.close()


def test_say_history(qapp, host, rtl):
    from soundboard.features.voice.speech import sayhistory
    acts = sayhistory.Actions(*[lambda *_a: None] * 5)
    pop = sayhistory.SayHistoryPopup(host, acts)
    pop.open_at(host, [{"t": 1.0 + i, "text": f"Line {i}", "src": "you"} for i in range(40)])
    assert _gaps(qapp, pop.list_area, rtl) == (0, 8)
    pop.close()


def test_apps(qapp, tab, rtl):  # noqa: F811
    tab.resize(900, 400)
    tab.show()
    tab._on_apps([App(100 + i, f"player{i}.exe") for i in range(12)])
    assert _gaps(qapp, tab.scroll_area, rtl) == (0, 6)


def test_sound_packs(qapp, app_dir, rtl):
    from soundboard.features.sounds.imports.packsdialog import PacksDialog
    dlg = PacksDialog(lambda path: None, fetch_list=False)
    try:
        dlg.resize(700, 420)
        dlg.show()
        assert process_events(qapp, lambda: len(dlg.cards) == 11, 5)
        assert _gaps(qapp, dlg.scroll_area, rtl) == (0, 10)
    finally:
        dlg.done(0)


def test_edit_sound(qapp, window, rtl):  # noqa: F811
    from soundboard.features.sounds.editor.dialogs import EditDialog
    d = EditDialog(window.meta("s0"), window.hotkeys, lambda *a: "playing", window)
    d.show()
    try:
        assert _gaps(qapp, d.simple, rtl) == (2, 8)
    finally:
        d.reject()


def test_a_guides_steps(qapp, host, rtl):
    from soundboard.features.setup.wizard.wizardkit import scrolled
    words = QLabel("A step")
    words.setMinimumHeight(2000)
    area = scrolled(words)
    area.setParent(host)
    area.setFixedSize(500, 300)
    area.show()
    assert _gaps(qapp, area, rtl) == (0, 8)


def test_the_overlay_editor(qapp, window, rtl):  # noqa: F811
    from soundboard.features.sounds.overlays.overlayeditor import open_editor
    window.resize(1100, 700)
    window.show()
    page = open_editor(window)
    assert _gaps(qapp, page.pieces.area, rtl) == (0, 8)
    sounds = page._sounds_page()
    board, side = sounds.findChildren(QScrollArea)
    for area, inner in ((board, (16, 8)), (side, (0, 8))):
        m = area.widget().layout().contentsMargins()
        outer = area.parentWidget().layout().contentsMargins()
        ends = [(x.left(), x.right())[::-1 if rtl else 1] for x in (m, outer)]
        assert ends == [inner, (16 - inner[0], 8)]
