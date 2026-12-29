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


@pytest.mark.parametrize("page", ["privacy", "achievements"])
def test_settings(qapp, window, rtl, page):  # noqa: F811
    window.resize(1000, 600)
    window.show()
    dlg = window.setctl.open_settings(page)
    assert _gaps(qapp, dlg._tab_area(dlg.tabs.currentIndex()), rtl) == (0, 16)


@pytest.mark.parametrize("width", [1300, 560], ids=["names", "icons"])
def test_settings_list_of_pages(qapp, window, rtl, width):  # noqa: F811
    """Its rows are painted by a delegate: what counts is where the highlight is."""
    window.resize(width, 420)
    window.show()
    dlg = window.setctl.open_settings("audio")
    dlg._set_advanced(True)
    names = dlg.categories
    bar, view = names.verticalScrollBar(), names.viewport()
    assert process_events(qapp, bar.isVisible)
    process_events(qapp, lambda: False, timeout=0.2)   # (laid out at its last width)
    assert (bar.mapTo(names, QPoint(0, 0)).x() < view.x()) is rtl
    assert bool(names.item(0).text()) is (width == 1300)
    row = names.visualItemRect(names.item(0))
    shot = names.grab(view.geometry()).toImage()
    y = row.top() + 4   # over the icon and the name, under the round corners' ends
    here, below = ([shot.pixelColor(x, at) for x in range(view.width())]
                   for at in (y, y + row.height()))
    lit = [x for x in range(view.width()) if here[x] != below[x]]
    free = lit[0], view.width() - 1 - lit[-1]
    start, end = free[::-1] if rtl else free
    assert start <= 3 and 8 <= end <= 11   # (a corner's curve is up to 3 px)


def test_the_voice_tab(qapp, window, rtl):  # noqa: F811
    window.resize(1000, 600)
    window.show()
    window.tabs.setCurrentWidget(window.voice)
    body = window.voice._body
    _gaps(qapp, window.voice._scroll, rtl)
    m = body.layout().contentsMargins()
    assert (m.left(), m.right()) == ((8, 0) if rtl else (0, 8))


def test_the_advanced_editor(qapp, window, rtl):  # noqa: F811
    from soundboard.features.sounds.editor.dialogs import EditDialog
    d = EditDialog(window.meta("s0"), window.hotkeys, lambda *a: None, window, advanced=True)
    d.show()
    try:
        for section in ("speed", "fades", "effects", "eq"):
            page = d.adv.stack.widget(list(d.adv.holders).index(section))
            m = page.findChild(QScrollArea).widget().layout().contentsMargins()
            assert (m.left(), m.right()) == ((8, 0) if rtl else (0, 8)), section
    finally:
        d.reject()


def test_a_sounds_history(qapp, window, rtl, monkeypatch):  # noqa: F811
    from soundboard.features.sounds.editor.dialogs import EditDialog
    from soundboard.sounds.storage import edithistory
    now = {k: getattr(window.meta("s0"), k) for k in edithistory.FIELDS}
    old = [edithistory.Version(1.7e9 + i * 60, {**now, "volume": i / 100}, first=i == 0)
           for i in range(40)]
    monkeypatch.setattr(edithistory, "read", lambda sid: old)
    d = EditDialog(window.meta("s0"), window.hotkeys, lambda *a: None, window)
    d.show()
    try:
        d.show_history()
        assert process_events(qapp, d.history.isVisible)
        assert _gaps(qapp, d.history.area, rtl) == (0, 8)
        d.history.reject()
    finally:
        d.reject()


def test_web_search(qapp, host, rtl, monkeypatch):
    from soundboard.features.sounds.youtube.ytsearch import SearchResults
    from soundboard.online.youtube import ytdl
    hits = [ytdl.Result(id=f"x{i}", title=f"Bruh {i}", channel="c", seconds=3.0,
                        source="myinstants") for i in range(20)]
    monkeypatch.setattr(ytdl, "search", lambda q, count=20, source="youtube": hits)
    panel = SearchResults()
    panel.setParent(host)
    panel.resize(700, 500)
    panel.search("bruh")
    assert process_events(qapp, lambda: panel.scroll_area.isVisible())
    assert _gaps(qapp, panel.scroll_area, rtl) == (0, 6)
    panel.close_results()


def test_files_not_added(qapp, host, rtl):
    from soundboard.features.sounds.imports.importreport import Skipped, SkippedDialog
    dlg = SkippedDialog([Skipped(f"Sound {i}.mp3", "The file is damaged", "not_sound")
                         for i in range(40)], host)
    dlg.show()
    assert _gaps(qapp, dlg.report, rtl) == (0, 12)
    dlg.close()


def test_a_pop_up_that_scrolls(qapp, rtl):
    """... its words, its ✕ and its buttons still end on one line."""
    from soundboard.ui.kit.dialogs.modalframe import ModalFrame
    frame = ModalFrame("A pop-up")
    frame.add_text("Some words.")
    done = frame.add_button("Done", primary=True)
    area = frame.scroll_body()
    frame.body.addSpacing(2000)
    frame.resize(500, 300)
    frame.show()
    try:
        assert _gaps(qapp, area, rtl) == (0, 4)
        at = [w.mapTo(frame, QPoint(0, 0)).x() for w in (done, area)]
        ends = ((at[0], at[1]) if rtl else
                (frame.width() - at[0] - done.width(), frame.width() - at[1] - area.width()))
        assert ends[0] - ends[1] == 4   # (the list's gap)
    finally:
        frame.close()
        frame.deleteLater()
