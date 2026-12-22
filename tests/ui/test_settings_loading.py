"""Settings' first open (SettingsControl.show_settings, the cog): the tabs' loading circle
goes round while it's made a piece at a time, and open_settings still gives it at once."""
import time

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QLabel

from soundboard.features.settings import settingscontrol
from soundboard.features.settings.settings import SettingsDialog
from soundboard.ui.window import taboff
from test_mainwindow import window  # noqa: F401  (the real MainWindow)


def _wait(cond, secs=5.0):
    end = time.monotonic() + secs
    while not cond() and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.005)
    assert cond()


@pytest.fixture
def win(window):  # noqa: F811
    window.resize(1180, 720)
    window.show()
    window.tabs.setCurrentWidget(window.sounds_page)
    QApplication.processEvents()
    assert window.transport.isVisible()
    return window


def test_the_cog_shows_the_circle_then_settings(win, monkeypatch):
    sc, turns = win.setctl, []
    real = settingscontrol.run_for
    monkeypatch.setattr(settingscontrol, "run_for",
                        lambda gen, s: turns.append(1) or real(gen, 0.0001))
    win.gear.click()
    cover = sc._cover
    assert isinstance(cover, taboff.TabLoading) and cover.isVisible()
    assert cover.size() == win._content.size() and not sc.settings_open()
    assert not win.tabs.isVisible()   # in the tabs' place: they don't show through it
    assert not win.transport.isVisible()   # (the player went with Sounds, not later)
    win.resize(1000, 650)
    QApplication.processEvents()
    assert cover.size() == win._content.size()   # (it follows the window)
    _wait(sc.settings_open)
    assert len(turns) >= 5 and sc._cover is None and sc._making is None
    dlg = sc._settings_dlg
    assert dlg.counting and not hasattr(dlg, "build_steps")
    assert win.focusWidget() is dlg.categories
    sc.close_settings()
    win.gear.click()   # made already: no circle
    assert sc.settings_open() and sc._settings_dlg is dlg and sc._cover is None


def test_the_page_asked_for_last_opens(win):
    sc = win.setctl
    sc.show_settings()
    sc.show_settings("hotkeys")
    _wait(sc.settings_open)
    dlg = sc._settings_dlg
    assert dlg._page_keys[dlg.tabs.currentIndex()] == "hotkeys"


def test_wanted_at_once_while_its_made(win):
    sc = win.setctl
    win.gear.click()
    _wait(lambda: sc._cover.begun)
    dlg = sc.open_settings("privacy")
    assert sc.settings_open() and sc._cover is None and sc._making is None
    assert dlg._page_keys[dlg.tabs.currentIndex()] == "privacy"
    assert len(win.findChildren(SettingsDialog)) == 1   # one was made, not two


def test_back_to_a_tab_while_its_made(win):
    """A tab on the rail: the circle goes at once; what was made is kept, not shown."""
    sc = win.setctl
    win.gear.click()
    _wait(lambda: sc._cover.begun)
    win.tabs.picked.emit()
    assert sc._cover is None and not sc.settings_open()
    assert win.tabs.isVisible() and win._content.currentWidget() is win._tabs_area
    assert win.transport.isVisible()
    _wait(lambda: sc._settings_kept is not None)
    for _ in range(20):
        QApplication.processEvents()
        time.sleep(0.02)
    assert not sc.settings_open()
    kept = sc._settings_kept
    win.gear.click()
    assert sc.settings_open() and sc._settings_dlg is kept


def test_a_settings_that_cant_be_made_takes_the_circle_away(win, monkeypatch):
    """The circle doesn't go round for good, and the next click tries again."""
    sc = win.setctl
    with monkeypatch.context() as m:
        def broken(self, i):
            raise RuntimeError("boom")
        m.setattr(SettingsDialog, "_make", broken)
        sc._making = sc._make_steps("audio")
        sc._cover = settingscontrol.SettingsLoading()
        win._content.addWidget(sc._cover)
        win._content.setCurrentWidget(sc._cover)
        with pytest.raises(RuntimeError):
            while True:
                sc._step()
        assert sc._cover is None and sc._making is None and win.tabs.isVisible()
    win.gear.click()
    _wait(sc.settings_open)


def test_the_window_resized_and_drawn_while_its_made(win):
    """Between any two pieces the half-made Settings can get a resize (it raised then),
    and it's fitted to the width it has once it's made."""
    sc, widths = win.setctl, (640, 1180, 900, 1700)
    for n, _piece in enumerate(sc._make_steps("audio")):
        win.resize(widths[n % 4], 720)
        for dlg in win.findChildren(SettingsDialog):
            dlg.resize(widths[n % 4] - 200, 600)
        if n % 10 == 0:   # (a picture of the window sends what's waiting, hidden or not)
            win.grab()
        QApplication.processEvents()
    win.resize(640, 720)
    dlg = sc.open_settings("audio")
    QApplication.processEvents()
    assert dlg._narrow == (dlg.width() < dlg.NARROW_W)


def test_settings_built_again_after_a_search(win, monkeypatch):
    """A Settings closed with text in its search box can't be kept: another is made
    ahead in its place, its first page only (not every page)."""
    monkeypatch.setattr(settingscontrol, "REBUILD_MS", 0)
    sc = win.setctl
    dlg = sc.open_settings()
    dlg.search_box.setText("mic")
    sc.close_settings()
    _wait(lambda: sc._settings_kept is not None)
    assert sc._settings_kept is not dlg
    assert len(sc._settings_kept._unbuilt) == len(sc._settings_kept._builders) - 1


def test_a_list_filled_again_while_settings_is_made(win):
    """Between pieces the app runs on: a list on the page being made that's filled again
    (General's apps, when one is set up or told not to ask) frees its old rows, the
    "No apps set up yet." line too. Its styling, still to come, raised "already deleted"
    and Settings never opened."""
    sc = win.setctl
    gen = sc._make_steps("general")
    freed = None
    for _piece in gen:
        dlg = next(iter(win.findChildren(SettingsDialog)), None)
        if freed is None and dlg is not None and not hasattr(dlg, "build_steps"):
            freed = [w for w in dlg.findChildren(QLabel)
                     if w.text() == "No apps set up yet."]
            assert freed   # (on the page, waiting for its styling)
            win.app_setup_changed.emit()
            QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert freed is not None and sc._settings_kept is not None
    dlg = sc.open_settings("general")
    assert sc.settings_open() and sc._settings_dlg is dlg
