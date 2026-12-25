"""Button click feedback: busy state, done flash, and back to normal."""
import pytest
from PySide6.QtWidgets import QFrame, QPushButton, QVBoxLayout, QWidget

from soundboard.ui.kit import busy
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.visuals import icons
from tests.conftest import process_events


def test_run_busy_shows_busy_then_done_then_idle(qapp):
    btn = QPushButton("Re-scan devices")
    seen = []

    def work():
        seen.append((btn.text(), busy.is_busy(btn)))
        return 3
    busy.run_busy(btn, "Scanning…", work, lambda n: f"✓ Found {n}", ms=50)
    assert btn.text() == "Scanning…" and busy.is_busy(btn)
    process_events(qapp, lambda: seen)
    assert seen == [("Scanning…", True)]
    assert btn.text() == "✓ Found 3" and not busy.is_busy(btn)
    process_events(qapp, lambda: btn.text() == "Re-scan devices")


def test_run_busy_ignores_a_second_click_while_running(qapp):
    btn = QPushButton("Go")
    calls = []
    busy.run_busy(btn, "…", lambda: calls.append(1))
    busy.run_busy(btn, "…", lambda: calls.append(2))
    process_events(qapp, lambda: calls)
    assert calls == [1]


def test_run_busy_skips_work_when_page_is_deleted(qapp):
    import shiboken6
    from PySide6.QtWidgets import QWidget

    page = QWidget()
    btn = QPushButton("Check again", page)
    restart = QPushButton("Restart", page)
    busy.run_busy(btn, "Checking…", lambda: restart.hide())
    shiboken6.delete(page)
    qapp.processEvents()


def test_run_busy_says_when_it_failed(qapp, monkeypatch):
    btn = QPushButton("Go")
    errors = []
    monkeypatch.setattr("sys.excepthook", lambda *a: errors.append(a))

    def boom():
        raise OSError("nope")
    busy.run_busy(btn, "…", boom, ms=50)
    process_events(qapp, lambda: not busy.is_busy(btn))
    assert btn.text().startswith("Didn't work")
    assert errors   # still reported, not swallowed


def test_overlapping_flashes_restore_the_original_label(qapp):
    btn = QPushButton("Copy")
    busy.flash(btn, "✓ Copied", ms=40)
    busy.flash(btn, "✓ Copied", ms=80)
    process_events(qapp, lambda: btn.text() == "Copy")


def test_a_done_label_is_never_cut_off(qapp):
    """A "✓ Stopped" stands in for the button's icon, and where the layout can't make
    room for it (a full header) it's just the tick, never "✓ Stoppe"."""
    from PySide6.QtWidgets import QHBoxLayout, QWidget
    from soundboard.ui.kit.visuals import icons
    host = QWidget()
    lay = QHBoxLayout(host)
    btn = QPushButton("Stop all")
    icons.set_icon(btn, "stop", size=14)
    lay.addWidget(btn)
    lay.addStretch(1)
    # a row with room to spare: a shown window never grows to fit a wider label (the
    # button's minimum width is held, busy._keep_width), so with a font or theme where
    # "✓ Stopped" is wider than "Stop all" and its icon, a row just wide enough for
    # the button had no room and got the tick
    host.resize(300, host.sizeHint().height())
    host.show()
    busy.flash(btn, "✓ Stopped", ms=200)
    assert btn.icon().isNull()
    assert process_events(qapp, lambda: btn.width() >= btn.sizeHint().width())
    assert btn.text() == "✓ Stopped"
    assert process_events(qapp, lambda: btn.text() == "Stop all")
    assert not btn.icon().isNull()
    host.setFixedWidth(60)   # no room to grow
    busy.flash(btn, "✓ Stopped with a much longer message", ms=200)
    assert process_events(qapp, lambda: btn.text() == "✓")
    assert process_events(qapp, lambda: btn.text() == "Stop all")
    host.close()


def test_hold_release(qapp):
    btn = QPushButton("Check")
    release = busy.hold(btn, "Checking…")
    assert busy.is_busy(btn)
    release("✓ Fine", ms=40)
    release("again")   # second release is a no-op
    assert not busy.is_busy(btn) and btn.text() == "✓ Fine"
    process_events(qapp, lambda: btn.text() == "Check")


def test_toast_shows_on_the_window_then_hides(qapp):
    from PySide6.QtWidgets import QWidget
    w = QWidget()
    w.resize(500, 300)
    busy.toast(w, "✓ Added 3 sounds", "ok", ms=50)
    t = w.findChild(busy._Toast)
    assert t is not None and t.isVisibleTo(w) and "Added 3" in t.text()
    assert t.y() + t.height() <= w.height() and t.property("tone") == "ok"
    busy.toast(w, "✓ Added 3 sounds", "ok", ms=50)   # the same again: counted, not a 2nd card
    assert len(w.findChildren(busy._Toast)) == 1
    process_events(qapp, lambda: not w.findChildren(busy._Toast))   # gone, then deleted


def test_toast_keeps_all_its_lines_when_the_window_shrinks_under_it(qapp):
    """Shown in a wide window, then the window shrank (into the mini player): the pill
    kept its one-line height and cut the rest of the text off."""
    from PySide6.QtWidgets import QWidget
    w = QWidget()
    w.resize(1280, 800)
    w.show()
    busy.toast(w, "Updating Onion Board's part of your mic so every app hears your "
               "sounds: click Yes when Windows asks.", ms=5000)
    t = w.findChild(busy._Toast)
    one_line = t.height()
    # 300 x 260: the corner card (icon, padding, ✕) wraps a long notice taller than the
    # old pill did; smaller still, a long notice can't fit in any shape
    for size in ((300, 260), (300, 400), (1280, 800)):
        w.resize(*size)
        qapp.processEvents()
        assert t.height() >= t.heightForWidth(t.width()), size
        assert 0 <= t.y() and t.y() + t.height() <= w.height(), size
    w.resize(300, 260)
    qapp.processEvents()
    assert t.height() > one_line
    w.close()


def test_open_url_says_when_it_could_not(qapp, monkeypatch):
    from PySide6.QtWidgets import QWidget
    w = QWidget()
    btn = QPushButton("Open", w)
    monkeypatch.setattr(busy.QDesktopServices, "openUrl", lambda _u: False)
    assert not busy.open_url("https://example.com/x", btn, failed="No browser")
    t = w.findChild(busy._Toast)
    assert "No browser" in t.text() and "example.com/x" in t.text()
    monkeypatch.setattr(busy.QDesktopServices, "openUrl", lambda _u: True)
    assert busy.open_url("https://example.com/x", btn, opened="✓ Opened")
    assert btn.text() == "✓ Opened"


def test_open_folder_tells_an_oserror(qapp):
    from PySide6.QtWidgets import QWidget
    w = QWidget()
    btn = QPushButton("Open folder", w)

    def make():
        raise PermissionError("denied")
    assert not busy.open_folder(make, btn)
    assert "denied" in w.findChild(busy._Toast).text()


def test_busy_keeps_the_focus_and_ignores_clicks(qapp):
    """Disabling the focused button jumped the focus to the combo box under Re-scan."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QComboBox, QVBoxLayout, QWidget
    w = QWidget()
    lay = QVBoxLayout(w)
    btn = QPushButton("Re-scan devices")
    combo = QComboBox()
    lay.addWidget(btn)
    lay.addWidget(combo)
    w.show()
    btn.setFocus()
    clicks = []
    btn.clicked.connect(lambda: clicks.append(1))
    release = busy.hold(btn, "Scanning…")
    assert btn.isEnabled() and w.focusWidget() is btn   # not moved on to the combo
    QTest.mouseClick(btn, Qt.LeftButton)
    QTest.keyClick(btn, Qt.Key_Space)
    assert clicks == []
    release()
    QTest.mouseClick(btn, Qt.LeftButton)
    assert clicks == [1] and w.focusWidget() is btn
    w.close()


def test_emit_from_a_worker_reaches_the_widget_on_the_ui_thread(qapp):
    """A worker's result is emitted on the UI thread, never on the worker: a widget
    freed by the UI thread during a worker's emit was a native crash (Settings > Tabs
    switching a tab off while its thread finished)."""
    import threading

    from PySide6.QtCore import QObject, Signal

    class Asker(QObject):
        done = Signal(object)

    got, gone = [], Asker()
    asker = Asker()
    asker.done.connect(lambda v: got.append((v, threading.current_thread().name)))
    gone.done.connect(lambda v: got.append(("freed one", v)))
    t = threading.Thread(target=lambda: (busy.emit(asker.done, 1), busy.emit(gone.done, 2)),
                         name="worker")
    t.start()
    t.join(5)
    gone.deleteLater()   # freed before the UI thread hands its result over
    from PySide6.QtCore import QEvent
    qapp.sendPostedEvents(None, QEvent.DeferredDelete)
    process_events(qapp, lambda: got)
    assert got == [(1, threading.main_thread().name)]
    assert busy.emit(asker.done, 3) and got[-1][0] == 3   # on the UI thread: at once


def test_a_worker_result_after_the_app_tore_down_is_dropped_quietly(qapp, monkeypatch):
    """Closing while a radio station was still connecting: the lookup thread's result
    went to a carrier Qt had already deleted, and the thread died printing
    "RuntimeError: Signal source has been deleted"."""
    import threading

    class Gone:
        @property
        def call(self):
            raise RuntimeError("Signal source has been deleted")

    monkeypatch.setattr(busy, "_carrier", Gone())
    btn = QPushButton()
    out, errors = [], []
    t = threading.Thread(target=lambda: out.append(busy.emit(btn.clicked)))
    old_hook = threading.excepthook
    threading.excepthook = lambda a: errors.append(a.exc_value)
    try:
        t.start()
        t.join(5)
    finally:
        threading.excepthook = old_hook
    assert out == [False] and errors == []
    assert busy._carrier is None                  # made fresh next time


def test_words_never_cut_off_on_a_fixed_icon_button(qapp):
    """A style sheet's max-width holds the size hint down too, so a 24 px icon button
    looked as if the words fitted: Re-scan's "✓ Found 19 devices" showed as "d 19"."""
    from PySide6.QtTest import QTest
    b = QPushButton()
    b.setStyleSheet("QPushButton { min-width:24px; max-width:24px; }")
    b.show()
    qapp.processEvents()
    busy.flash(b, "✓ Found 19 devices", 5000)
    QTest.qWait(20)
    assert b.text() == "✓"
    b.deleteLater()


def test_a_get_is_ended_once_by_cancel_or_by_its_thread(qapp):
    """Cancel first: the thread installs and says nothing more. The thread first: it's too
    late to cancel, and what it says still comes."""
    said = []
    btn = QPushButton()
    btn.clicked.connect(lambda *_a: said.append(1))
    get = busy.Get()
    assert not get.cancelled() and get.cancel()
    assert get.cancelled() and not get.keep() and not get.cancel()
    get.emit(btn.clicked)
    assert not said
    get = busy.Get()
    assert get.keep() and get.keep() and not get.cancel() and not get.cancelled()
    get.emit(btn.clicked)
    assert process_events(qapp, lambda: said)


def _icon_contrast(btn) -> float:
    """The button's icon as it's drawn (at 4x, its lines solid) against its own fill."""
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QColor, QPixmap
    pm = QPixmap(btn.size() * 4)
    pm.setDevicePixelRatio(4)
    pm.fill(QColor(theme.T["bg"]))
    btn.render(pm, QPoint())
    img = pm.toImage()
    # (above the icon, inside the corner's curve: the fill alone)
    fill = QColor(img.pixel(img.width() // 2, 14)).name()
    words = btn.fontMetrics().horizontalAdvance(btn.text())
    icon = range(max(0, (btn.width() - words) // 2 - 16) * 4, (btn.width() - words) // 2 * 4)
    return max(theme._contrast(QColor(img.pixel(x, y)).name(), fill)
               for x in icon for y in range(img.height() // 4, img.height() * 3 // 4))


@pytest.mark.parametrize("name", list(theme.THEMES))
def test_a_busy_buttons_icon_shows_in_every_theme(qapp, name):
    """"Downloading…": a main button goes grey, and its icon stayed in the colour for the
    accent: white on near-white in Light. Greyed with the words, and back after it."""
    theme.set_current(name)
    page = QWidget()
    page.setStyleSheet(theme.stylesheet(name))
    lay = QVBoxLayout(page)
    try:
        for card in ("", "card", "setcard"):
            box = QFrame()
            box.setObjectName(card)
            row = QVBoxLayout(box)
            lay.addWidget(box)
            for main in (True, False):
                b = QPushButton("Get it")
                b.setObjectName("primary" if main else "")
                own = "on_accent" if main else "accent"
                icons.set_icon(b, "eye", own)
                row.addWidget(b)
        page.resize(300, 400)
        page.show()
        qapp.processEvents()
        buttons = page.findChildren(QPushButton)
        assert len(buttons) == 6
        for b in buttons:
            busy.set_busy(b, True)
            icons.text_gap(b)   # (new words while it runs: still grey)
        icons.retheme()         # (and so after a theme change)
        for b in buttons:
            where = (name, b.parentWidget().objectName(), b.objectName())
            assert _icon_contrast(b) >= 3.0, where
        for b in buttons:
            busy.set_busy(b, False)
        assert [icons.color_of(b) for b in buttons] == ["on_accent", "accent"] * 3
        assert _drawn(buttons[0]) == theme.T["on_accent"].lower()
    finally:
        page.deleteLater()
        theme.set_current(theme.DEFAULT)
        icons.retheme()


def _drawn(btn) -> str:
    """The colour a button's icon is painted in."""
    from collections import Counter
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QColor
    img = btn.icon().pixmap(QSize(96, 96)).toImage()
    seen = Counter(QColor.fromRgba(img.pixel(x, y)).name()
                   for x in range(img.width()) for y in range(img.height())
                   if QColor.fromRgba(img.pixel(x, y)).alpha() == 255)
    return seen.most_common(1)[0][0]


def test_a_busy_buttons_icon_behind_its_done_mark_comes_back_right(qapp):
    """"✓ Done" hides the icon for a moment: busy again right then, it stays hidden, and
    the one put back afterwards is in the button's own colour, not the busy grey."""
    btn = QPushButton("Get it")
    icons.set_icon(btn, "eye", "on_accent")
    busy.flash(btn, "✓ Done", 60)
    assert btn.icon().isNull()
    busy.set_busy(btn, True)
    assert btn.icon().isNull()
    busy.set_busy(btn, False)
    assert process_events(qapp, lambda: btn.text() == "Get it")
    assert _drawn(btn) == theme.T["on_accent"].lower()
