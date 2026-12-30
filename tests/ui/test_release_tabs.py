"""Release RAM puts the built Store, Radio, Pocket and Voice tabs back to their circle when
they're out of sight and idle (TabControl.drop_idle_tabs): they're made again when next
opened. The one open, a station playing and a Store add in progress are left alone."""
import linecache
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QSize, Qt
from PySide6.QtGui import QColor, QContextMenuEvent, QImage, QResizeEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu, QWidget
from shiboken6 import isValid

from soundboard.features.sounds.youtube import ytsearch
from soundboard.ui.window import netcontrol, taboff
from soundboard.ui.window.tabs import tabcontrol
from soundboard.ui.rail.tabinfo import TAB_INDEX
from test_mainwindow import window  # noqa: F401  (the real MainWindow)


@pytest.fixture(autouse=True)
def _in_ram(monkeypatch):
    """However short of memory the PC running the tests is (uigc.on_disk)."""
    from soundboard.core.diagnostics import hangwatch
    monkeypatch.setattr(hangwatch, "resident_share", lambda: 0.95)


def _wait(cond, secs=3.0):
    end = time.monotonic() + secs
    while not cond() and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.005)
    assert cond()


def _built(w, *keys):
    for key in keys:
        w.set_option("tabs_off", [k for k in w.cfg.tabs_off if k != key])
        if not isinstance(getattr(w, key), taboff.TabLoading):
            continue
        w.tabctl.load_tab(key)
        assert type(getattr(w, key)).__name__ == tabcontrol.DROPPABLE[key], key


def test_release_drops_hidden_idle_tabs_and_they_come_back(window):  # noqa: F811
    w = window
    _built(w, "store", "radio")
    w.tabs.setCurrentIndex(TAB_INDEX["store"])
    w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    assert {"store", "radio"} <= set(w.tabctl.drop_idle_tabs())
    assert isinstance(w.store, taboff.TabLoading) and isinstance(w.radio, taboff.TabLoading)
    assert w.radio_page.currentWidget() is w.radio
    w.tabs.setCurrentWidget(w.store)
    _wait(lambda: type(w.store).__name__ == "StoreTab", 15)
    assert w.tabs.currentIndex() == TAB_INDEX["store"]


def test_the_open_tab_and_busy_ones_stay(window, monkeypatch):  # noqa: F811
    w = window
    _built(w, "store", "radio")
    w.tabs.setCurrentWidget(w.radio_page)   # the open one
    w.store._busy.add(("s1", "add"))           # a sound being added
    assert not {"store", "radio"} & set(w.tabctl.drop_idle_tabs())
    w.store._busy.clear()
    w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    radio = w.radio
    monkeypatch.setattr(radio, "is_active", lambda: True)   # a station playing
    assert "store" in w.tabctl.drop_idle_tabs()
    assert w.radio is radio


def test_an_automatic_release_only_drops_tabs_left_a_while_ago(window):  # noqa: F811
    w = window
    _built(w, "store")
    w.tabs.setCurrentIndex(TAB_INDEX["store"])
    w.tabs.setCurrentIndex(TAB_INDEX["sounds"])   # left just now
    assert "store" not in w.tabctl.drop_idle_tabs(tabcontrol.DROP_AFTER_S)
    w.tabctl._left_at["store"] -= tabcontrol.DROP_AFTER_S + 1
    assert "store" in w.tabctl.drop_idle_tabs(tabcontrol.DROP_AFTER_S)


def test_auto_release_passes_the_wait(window, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(window.tabctl, "drop_idle_tabs", lambda s=0.0: asked.append(s) or [])
    window.set_option("ram_release_interval", 30)
    window.resourcectl._auto_release()
    _wait(lambda: not window.resourcectl.releasing, 10)
    window.resourcectl._released_at = None
    window.resourcectl.release_ram()
    _wait(lambda: not window.resourcectl.releasing, 10)
    assert asked == [tabcontrol.DROP_AFTER_S, 0.0]


def test_big_thumbnails_are_kept_small():
    big = QImage(3840, 2160, QImage.Format.Format_RGB32)
    big.fill(QColor("red"))
    from PySide6.QtCore import QBuffer, QByteArray
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QBuffer.OpenModeFlag.WriteOnly)
    big.save(buf, "PNG")
    img = ytsearch._thumb_image(bytes(data))
    assert (img.width(), img.height()) == (ytsearch.THUMB_KEEP_W, ytsearch.THUMB_KEEP_H)
    small = QImage(320, 180, QImage.Format.Format_RGB32)
    small.fill(Qt.GlobalColor.blue)
    data2 = QByteArray()
    buf2 = QBuffer(data2)
    buf2.open(QBuffer.OpenModeFlag.WriteOnly)
    small.save(buf2, "PNG")
    assert ytsearch._thumb_image(bytes(data2)).size() == small.size()   # as it came
    assert ytsearch._thumb_image(b"not a picture").isNull()


def test_leaving_a_tab_or_hiding_starts_the_idle_release(window):  # noqa: F811
    res = window.resourcectl
    res._idle.stop()
    window.tabs.setCurrentIndex(TAB_INDEX["voice"])
    window.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    assert res._idle.isActive()
    assert res._idle.interval() == int(tabcontrol.IDLE_AFTER_S * 1000)
    res._idle.stop()


def test_switching_tabs_or_closing_settings_never_puts_the_idle_release_off(window):  # noqa: F811
    """Each switch started its wait again, and closing Settings never started one: what a
    search in it had built stayed until the app closed."""
    w = window
    res = w.resourcectl
    res._idle.stop()
    w.setctl.open_settings()
    dlg = w.setctl._settings_dlg
    dlg.search_box.setText("n")
    _wait(lambda: len(dlg.findChildren(QWidget)) > 1000, 20)
    dlg.search_box.clear()
    res._idle.stop()
    dlg.done(0)
    assert res._idle.isActive() and w.setctl._settings_kept is dlg   # opens again at once
    res._idle.start(5000)
    w.tabs.setCurrentIndex(TAB_INDEX["autoplay"])
    w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    assert res._idle.remainingTime() <= 5000
    res._idle.stop()
    res.idle_release()
    assert w.setctl._settings_kept is None
    _wait(lambda: not isValid(dlg))


def test_theme_card_pictures_go_when_idle_and_are_drawn_again(window):  # noqa: F811
    """The theme cards' textures and Buns stayed until the app closed: ~5 MB once every
    theme in Settings had been scrolled past."""
    from soundboard.ui.kit.appearance import theme, themecards

    def look():
        return [themecards.ThemeCard(n).grab().toImage() for n in theme.THEMES]
    res = window.resourcectl
    before = look()
    for release in (res.idle_release, res.release_ram):
        assert themecards._tiles and themecards._buns
        release()
        assert not themecards._tiles and not themecards._buns
        assert look() == before   # each drawn as it was
    _wait(lambda: not res.releasing, 10)


def test_theme_art_does_not_load_every_picture_plugin():
    """Read without saying it's a PNG, Qt loaded all its picture plugins to find out."""
    code = ("import sys, ctypes\n"
            "from PySide6.QtWidgets import QApplication\n"
            "app = QApplication([])\n"
            "from soundboard.ui.kit.appearance import theme, themecards\n"
            "from soundboard.style import bunnyfit\n"
            "assert all(not b.texture().isNull() for n in theme.THEMES\n"
            "           if (b := themecards._tile(n)) is not None)\n"
            "assert not bunnyfit._aurora_picture().isNull()\n"
            "loaded = ctypes.WinDLL('kernel32').GetModuleHandleW\n"
            "loaded.restype = ctypes.c_void_p\n"
            "sys.exit(10 if loaded('qpdf.dll') or loaded('qtiff.dll') else 0)\n")
    got = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parents[2],
                         env={**os.environ, "QT_QPA_PLATFORM": "offscreen"}, timeout=60,
                         capture_output=True, text=True)
    assert got.returncode == 0, got.stderr


def test_voice_goes_a_minute_after_it_was_left_unless_a_line_waits_in_it(window):  # noqa: F811
    w = window
    _built(w, "voice")
    w.tabs.setCurrentIndex(TAB_INDEX["voice"])
    w.voice.speech.ed.setText("half a li")
    w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    w.resourcectl.idle_release()
    assert w.tabctl.loaded("voice")   # left just now
    w.tabctl._left_at["voice"] -= tabcontrol.IDLE_AFTER_S + 1
    w.resourcectl.idle_release()
    assert w.tabctl.loaded("voice")   # the line typed isn't lost
    w.voice.speech.ed.clear()
    w.resourcectl.idle_release()
    assert not w.tabctl.loaded("voice")


def test_idle_release_frees_the_ui_but_never_puts_sounds_to_sleep(window, monkeypatch):  # noqa: F811
    from soundboard.sounds.boards import thumbs
    from soundboard.ui.kit.visuals import art
    w = window
    _built(w, "store", "radio")
    w.tabs.setCurrentIndex(TAB_INDEX["store"])
    w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    calls = []
    monkeypatch.setattr(w.cachectl, "sleep_all", lambda *a, **k: calls.append("sleep"))
    monkeypatch.setattr(w.setctl, "_drop_spare_dialogs", lambda: calls.append("dialogs"))
    monkeypatch.setattr(thumbs, "trim", lambda: calls.append("thumbs"))
    monkeypatch.setattr(art, "release", lambda: calls.append("art"))
    radio = w.radio
    monkeypatch.setattr(radio, "is_active", lambda: True)   # a station playing
    w.resourcectl.idle_release()   # store left just now: kept
    assert type(w.store).__name__ == "StoreTab" and w.radio is radio
    assert "sleep" not in calls and {"dialogs", "thumbs", "art"} <= set(calls)
    w.tabctl._left_at["store"] -= tabcontrol.DROP_AFTER_S + 1
    w.tabctl._left_at["radio"] = w.tabctl._left_at["store"]
    w.store._busy.add(("s1", "vote"))   # a vote in flight
    w.resourcectl.idle_release()
    assert type(w.store).__name__ == "StoreTab" and w.radio is radio
    w.store._busy.clear()
    w.resourcectl.idle_release()
    assert isinstance(w.store, taboff.TabLoading)   # back to its circle
    assert w.radio is radio                          # still playing
    assert "sleep" not in calls


def test_idle_release_lets_go_of_the_source_and_bun_pictures(window):  # noqa: F811
    """Only the Release RAM button did: an app left alone kept them until it closed."""
    from soundboard.ui.bun.pictures import pilotbun
    w = window
    _built(w, "voice")
    w.tabs.setCurrentIndex(TAB_INDEX["voice"])
    w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    pilotbun.world_map()
    linecache.getlines(__file__)
    w.resourcectl.idle_release()   # Voice left just now: still there, and so are its pictures
    assert w.tabctl.loaded("voice") and pilotbun._MAP
    assert __file__ not in linecache.cache
    w.tabctl._left_at["voice"] -= tabcontrol.DROP_AFTER_S + 1
    w.resourcectl.idle_release()
    assert not w.tabctl.loaded("voice") and not pilotbun._MAP


def test_pocket_can_be_resized_while_it_is_still_being_made(window):  # noqa: F811
    from soundboard.features.pocket.pockettab import BUN_ROOM, PocketTab
    for width in (BUN_ROOM - 50, BUN_ROOM + 50):
        tab = PocketTab(window, steps=True)
        assert not hasattr(tab, "bun")
        tab.resizeEvent(QResizeEvent(QSize(width, 600), tab.size()))
        tab.resize(width, 600)
        for _step in tab.build_steps:
            pass
        assert tab.bun.isHidden() == (width < BUN_ROOM)
        tab.deleteLater()


def test_making_a_tab_lets_go_of_the_source_it_read(window):  # noqa: F811
    w = window
    w.tabctl.drop_idle_tabs()
    linecache.getlines(__file__)
    _built(w, "store")
    assert __file__ not in linecache.cache


def test_putting_a_tab_back_in_never_moves_focus_to_the_side_bar(window):  # noqa: F811
    """A tab let go by a release shows its circle when reopened; putting the made tab
    in its place removed the circle, which held the focus, and Qt gave it to the side
    bar's first button (a focus ring on Sounds while Community was open)."""
    from PySide6.QtWidgets import QAbstractButton
    w = window
    w.show()
    _built(w, "store")
    w.tabs.setCurrentIndex(TAB_INDEX["store"])
    w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    w.activateWindow()
    w.tabs.currentWidget().setFocus()
    _wait(lambda: QApplication.focusWidget() is w.tabs.currentWidget())
    before = QApplication.focusWidget()
    for left_for in (0.0, tabcontrol.DROP_AFTER_S):   # Release RAM, then the idle one
        if left_for:
            _built(w, "store")
            w.tabctl._left_at["store"] -= left_for + 1
        assert "store" in w.tabctl.drop_idle_tabs(left_for)
        QApplication.processEvents()
        assert QApplication.focusWidget() is before   # the drop moves nothing
    w.tabs.setCurrentIndex(TAB_INDEX["store"])
    w.store.setFocus()   # the circle has the focus, as after a click on its tab
    _wait(lambda: QApplication.focusWidget() is not None)
    _wait(lambda: type(w.store).__name__ == "StoreTab", 15)
    QApplication.processEvents()
    focused = QApplication.focusWidget()
    assert focused is not None and (focused is w.store or w.store.isAncestorOf(focused))
    assert not isinstance(focused, QAbstractButton)

def test_monitor_unloads_only_selected_idle_tab(window, monkeypatch):  # noqa: F811
    w = window
    _built(w, "store", "radio")
    w.tabs.setCurrentWidget(w.radio_page)
    w.resourcectl.show_monitor(w.btn_resources)
    monitor = w.resourcectl._monitor
    radio = monitor._tab_rows["radio"][1]
    community = monitor._tab_rows["store"][1]
    assert not radio.isEnabled() and community.isEnabled()
    w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    monitor._sample()
    assert radio.isEnabled()
    with monkeypatch.context() as patch:
        patch.setattr(w.radio, "is_active", lambda: True)  # playback since last sample
        QTest.mouseClick(radio, Qt.MouseButton.LeftButton)
        assert not radio.isEnabled() and w.tabctl.loaded("radio")
    monitor._sample()
    QTest.mouseClick(radio, Qt.MouseButton.LeftButton)
    assert radio.isHidden() and isinstance(w.radio, taboff.TabLoading)
    QTest.mouseClick(community, Qt.MouseButton.LeftButton)  # accidental second click
    assert w.tabctl.loaded("store")
    monitor.close()
    w.tabs.setCurrentWidget(w.radio_page)
    _wait(lambda: w.tabctl.loaded("radio"), 15)


def test_unload_lets_go_of_the_pictures_the_tab_read(window, monkeypatch):  # noqa: F811
    from soundboard.ui.window.resources import resourcemonitor
    let_go = []
    monkeypatch.setattr(resourcemonitor.art, "release", lambda: let_go.append(1))
    _built(window, "store")
    window.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    window.resourcectl.show_monitor(window.btn_resources)
    monitor = window.resourcectl._monitor
    assert not let_go   # opening the monitor frees nothing by itself
    monitor._unload("store")
    assert let_go and not window.tabctl.loaded("store")
    monitor.close()


def test_idle_retry_after_busy_tab_without_navigation(window):  # noqa: F811
    w = window
    _built(w, "store")
    w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    w.tabctl._left_at["store"] = time.monotonic() - tabcontrol.DROP_AFTER_S - 1
    w.store._busy.add(("s1", "vote"))
    w.resourcectl._retry_tabs.setInterval(20)
    w.resourcectl.idle_release()
    assert w.resourcectl._retry_tabs.isActive() and w.tabctl.loaded("store")
    w.store._busy.clear()
    _wait(lambda: not w.tabctl.loaded("store"))


def test_an_app_moved_out_to_disk_is_left_alone_until_its_back(window, monkeypatch):  # noqa: F811
    """Its memory isn't in RAM any more: letting a tab go frees none, and read thousands of
    pages back from disk with the window standing still."""
    from soundboard.core.diagnostics import hangwatch
    share = [0.3]
    monkeypatch.setattr(hangwatch, "resident_share", lambda: share[0])
    w = window
    _built(w, "store")
    w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    w.tabctl._left_at["store"] = time.monotonic() - tabcontrol.DROP_AFTER_S - 1
    ctl = w.resourcectl
    ctl._idle.stop()
    ctl.idle_release()
    assert w.tabctl.loaded("store") and ctl._idle.isActive()   # asked again later
    ctl._release_tabs()
    assert w.tabctl.loaded("store")
    share[0] = 0.95
    ctl.idle_release()
    assert not w.tabctl.loaded("store")


def test_an_idle_release_never_sweeps_the_whole_app_there_and_then(window, monkeypatch):  # noqa: F811
    """The window hidden for ten minutes, its memory maybe out on disk: a tab let go of
    then leaves the full collection to the collector, which waits till it's safe."""
    from soundboard.core.runtime import uigc
    from soundboard.ui.window.resources import resourcemonitor
    w = window
    _built(w, "store")
    w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    w.tabctl._left_at["store"] = time.monotonic() - tabcontrol.DROP_AFTER_S - 1
    swept, asked = [], []
    monkeypatch.setattr(uigc, "collect_all", lambda: swept.append(1))
    monkeypatch.setattr(resourcemonitor.uigc, "sweep_soon", lambda: asked.append(1),
                        raising=False)
    timer = getattr(w.resourcectl, "_collect", None)
    if timer is not None:   # (a timer of its own swept 0.1 s later, wired to the real one)
        timer.timeout.connect(lambda: swept.append(1))
    w.resourcectl.idle_release()
    assert not w.tabctl.loaded("store")
    end = time.monotonic() + 0.4
    while time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.01)
    assert not swept and asked


def test_unloaded_radio_is_collectible_with_retained_child(window):  # noqa: F811
    """PySide can keep the search clear button wrapper after Qt deletes it."""
    import weakref

    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QToolButton

    from soundboard.core.runtime import uigc

    w = window
    w.show()
    _built(w, "radio")
    w.tabs.setCurrentWidget(w.radio_page)
    QApplication.processEvents()
    w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    old = weakref.ref(w.radio)
    button = w.radio.search.findChild(QToolButton)
    assert button is not None
    w.resourcectl.show_monitor(w.btn_resources)
    w.resourcectl._monitor._tab_rows["radio"][1].click()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    uigc.collect_all()
    assert old() is None


def test_release_drops_an_idle_voice_tab_and_keeps_one_in_use(window, monkeypatch):  # noqa: F811
    """The Voice tab goes back to its circle when nothing in it is on; a voice changing
    what others hear keeps it. Opened again, it's made again and works as before."""
    w = window
    _built(w, "voice")
    w.tabs.setCurrentIndex(TAB_INDEX["voice"])
    w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    voice = w.voice
    on = [True]
    monkeypatch.setattr(voice, "is_active", lambda: on[0])   # the voice changer on
    assert "voice" not in w.tabctl.drop_idle_tabs()
    assert w.voice is voice
    on[0] = False
    assert "voice" in w.tabctl.drop_idle_tabs()
    assert isinstance(w.voice, taboff.VoiceLoading)
    w.tabs.setCurrentIndex(TAB_INDEX["voice"])
    _wait(lambda: type(w.voice).__name__ == "VoicePanel", 15)
    assert w.voice is not voice and not w.voice.is_active()
    w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    assert "voice" in w.tabctl.drop_idle_tabs()   # and again


def test_a_dropped_voice_tab_comes_back_where_you_were(window):  # noqa: F811
    """The voices' filter and search, the part that was open and the scroll place: as they
    were once the page is made again, and a list that got shorter meanwhile is no problem."""
    w = window
    w.resize(900, 600)
    w.show()
    _built(w, "voice")

    def bar():
        return w.voice._scroll.verticalScrollBar()

    def laid_out():
        """The list's length has stopped changing."""
        seen = [(-1, 0.0)]

        def still():
            if bar().maximum() != seen[0][0]:
                seen[0] = (bar().maximum(), time.monotonic())
            return time.monotonic() - seen[0][1] > 0.2
        _wait(still)
        assert bar().maximum() > 40

    def again(y: int):
        w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
        assert "voice" in w.tabctl.drop_idle_tabs()
        w.tabs.setCurrentIndex(TAB_INDEX["voice"])
        _wait(lambda: type(w.voice).__name__ == "VoicePanel", 15)
        _wait(lambda: bar().value() == y)
        _wait(lambda: w.voice._place_y is None)   # settled...
        assert bar().value() == y                 # ...and it stayed there

    w.tabs.setCurrentIndex(TAB_INDEX["voice"])
    w.voice.fx.bar.choose("scary")
    w.voice.speech.bar.search.setText("an")
    laid_out()
    y = bar().maximum() - 10
    bar().setValue(y)
    again(y)
    fx = w.voice.fx
    assert fx._group == fx.bar._key == "scary"
    assert w.voice.speech.bar.text() == "an"
    assert w.voice.current_tab() == "fx"

    w.voice._tabs["speak"].click()
    w.voice.speech.bar.search.clear()
    laid_out()
    y = bar().maximum() // 2
    bar().setValue(y)
    again(y)
    assert w.voice.current_tab() == "speak" and w.voice.fx._group == "scary"

    # fewer cards than there were: as far down as it goes
    w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    assert "voice" in w.tabctl.drop_idle_tabs()
    lists, _y = w.tabctl._voice_place
    w.tabctl._voice_place = (lists, 100_000)
    w.tabs.setCurrentIndex(TAB_INDEX["voice"])
    _wait(lambda: type(w.voice).__name__ == "VoicePanel", 15)
    _wait(lambda: w.voice._place_y is None)
    assert bar().value() == bar().maximum()


def test_a_dropped_voice_tab_leaves_no_widgets_behind(window):  # noqa: F811
    """Made and dropped three times: the later rounds leave no more widgets than the
    first (its cards a filter never placed went with it)."""
    w = window
    _built(w, "voice")

    def cycle() -> int:
        w.tabs.setCurrentIndex(TAB_INDEX["voice"])
        _wait(lambda: type(w.voice).__name__ == "VoicePanel", 15)
        w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
        assert "voice" in w.tabctl.drop_idle_tabs()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        return len(QApplication.allWidgets())
    first = cycle()
    assert cycle() <= first and cycle() <= first


def _voice_line(w):
    """The voice changer's line on the On Air card: its row and what it says, or None."""
    card = w.rail.output
    return next(((n, ln) for n, ln in zip(card.net, card._lines) if ln.page == "voice:fx"), None)


def _menu_click(w, monkeypatch, name: str):
    """Right-click the voice changer's line on the card, then `name` in its menu."""
    picked = []

    class Menu(QMenu):
        def exec(self, *_a):
            act = next(a for a in self.actions() if a.text() == name)
            picked.append(name)
            act.trigger()
    row = _voice_line(w)[0]
    with monkeypatch.context() as patch:
        patch.setattr(netcontrol, "QMenu", Menu)
        at = row.rect().center()
        QApplication.sendEvent(row, QContextMenuEvent(
            QContextMenuEvent.Reason.Mouse, at, row.mapToGlobal(at)))
    assert picked == [name]
    QApplication.processEvents()


def _voice_on(w):
    w.resize(1275, 980)
    w.show()
    w.rail.set_open(True)
    _built(w, "voice")
    w.tabs.setCurrentIndex(TAB_INDEX["voice"])
    w.voice.fx.pick("Robot")
    QApplication.processEvents()
    assert _voice_line(w)[1].tone == "ok"


def _pause_and_leave(w):
    """The voice changer paused from the card, then _leave."""
    _voice_on(w)
    QTest.mouseClick(_voice_line(w)[0], Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert _voice_line(w)[1].tone == "error" and not w.voice.voices_on()
    _leave(w)


def _leave(w):
    """Another tab for longer than the idle release waits, and that release."""
    w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    w.tabctl._left_at["voice"] -= tabcontrol.DROP_AFTER_S + 1
    w.resourcectl.idle_release()
    QApplication.processEvents()


def test_a_paused_voices_line_still_works_after_the_idle_release(window):  # noqa: F811
    """The bug: ten minutes on another tab let the Voice tab go with a voice paused in it.
    Its red "Click to turn it back on" line stayed on the card, and a click, Remove and
    Open all did nothing (an AttributeError each)."""
    w = window
    _pause_and_leave(w)
    assert _voice_line(w)[1].tone == "error"                  # still there, still red
    QTest.mouseClick(_voice_line(w)[0], Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert w.voice.fx.btn_power.isChecked() and w.voice.fx.preset == "Robot"
    assert _voice_line(w)[1].tone == "ok"
    assert w.tabs.currentIndex() == TAB_INDEX["sounds"]       # no jump


def test_a_paused_voices_line_opens_its_tab_after_the_idle_release(window, monkeypatch):  # noqa: F811
    w = window
    _pause_and_leave(w)
    _menu_click(w, monkeypatch, "Open")
    assert w.tabs.currentIndex() == TAB_INDEX["voice"]
    assert w.voice._tabs["fx"].isChecked()


def test_remove_after_the_idle_release_lets_the_voice_tab_go(window, monkeypatch):  # noqa: F811
    """Remove takes a paused voice's line off the card; with nothing on or paused left,
    the next idle release frees the tab."""
    w = window
    _pause_and_leave(w)
    _menu_click(w, monkeypatch, "Remove")
    assert _voice_line(w) is None and w.voice.paused_keys() == []
    w.resourcectl.idle_release()
    assert isinstance(w.voice, taboff.VoiceLoading) and _voice_line(w) is None


def test_the_all_voices_key_brings_a_paused_voice_back_after_the_idle_release(window):  # noqa: F811
    """An AI voice paused: the key brings that one back, not the voice changer (what a
    Voice tab made afresh turns on)."""
    w = window
    _voice_on(w)
    ai = w.voice.ai
    ai.b_start.blockSignals(True)   # (without the add-on's helper)
    w.voice.fx.btn_power.setChecked(False)
    ai.b_start.setChecked(True)
    w.voice._emit_active()
    w.voice.toggle_one("ai")
    assert w.voice.paused_keys() == ["ai"]
    _leave(w)
    w.hkctl.toggle_voices()
    assert w.voice.on_keys() == ["ai"]


@pytest.mark.parametrize("paused", [False, True])
def test_the_voice_tab_switched_off_takes_its_line_off_the_card(window, paused):  # noqa: F811
    """Settings > Tabs: a line for a tab that's gone could only do nothing."""
    w = window
    _voice_on(w)
    if paused:
        QTest.mouseClick(_voice_line(w)[0], Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert _voice_line(w)[1].tone == "error"
    w.tabctl.set_tab_on("voice", False)
    QApplication.processEvents()
    assert isinstance(w.voice, taboff.VoiceOff) and _voice_line(w) is None
    w.tabctl.set_tab_on("voice", True)
    QApplication.processEvents()
    assert _voice_line(w) is None   # switched back on: made afresh, nothing on or paused


def _let_go(w, key="voice"):
    """On Sounds until the idle release has let the `key` tab go, its widgets freed."""
    w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    w.tabctl._left_at[key] = time.monotonic() - tabcontrol.DROP_AFTER_S - 1
    w.resourcectl.idle_release()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


@pytest.mark.parametrize("from_voice", [False, True])
def test_a_recording_outlives_the_voice_tab(window, from_voice):  # noqa: F811
    """The bug: Stop raised once the tab the window was opened with had been let go: stuck
    on "Recording...", no Save, the recording gone."""
    import numpy as np
    from conftest import clips_saved
    from soundboard.features.sounds.imports.recordmic import RecordDialog
    w, e = window, window.engine
    _built(w, "voice")
    w.tabs.setCurrentIndex(TAB_INDEX["voice"])
    old = w.voice
    e.names["mic"], e.mic_stream = "Test mic", object()
    e.rates["mic"] = 48000
    sounds = len(w.cfg.sounds)
    try:
        if from_voice:
            w.voice.recordings.title.setChecked(False)
            w.voice.bar.record_button.click()
        else:
            w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
            w.soundctl.record_dialog()
        d = w.soundctl._record_dlg
        if not from_voice:
            d.opt_raw.setChecked(True)
            d.btn_rec.click()
        assert d.take is not None
        _let_go(w)
        assert isinstance(w.voice, taboff.VoiceLoading) and not isValid(old)
        for _i in range(100):
            e._mic(np.full((480, 1), 0.4, np.float32))
        d.btn_rec.click()   # Stop
        assert d.take is None and d.trim is not None
        assert not d.review.isHidden() and not d.btn_save.isHidden()
        d.name.setText("Kept")
        d.btn_save.click()
        clips_saved()
        assert w.soundctl._record_dlg is None
        if from_voice:
            assert len(w.cfg.sounds) == sounds
            w.tabs.setCurrentIndex(TAB_INDEX["voice"])
            w.tabctl.load_tab("voice")
            recs = w.voice.recordings
            assert [c.name for c in recs.shelf.snapshot()] == ["Kept"]
            assert not recs.isHidden() and recs.title.isChecked()
        else:
            assert len(w.cfg.sounds) == sounds + 1 and w.cfg.sounds[-1].name == "Kept"
    finally:
        e.mic_stream = None
        RecordDialog.last_source = "mic"


def test_a_star_in_the_voice_picker_works_once_the_voice_tab_went(window):  # noqa: F811
    from engine.dsp import voicefx
    w = window
    _built(w, "voice")
    cat = w.editctl.voice_catalog()
    name = next(n for n in voicefx.PRESETS if n not in w.voice.fx.favorites)
    _let_go(w)
    assert not w.tabctl.loaded("voice")
    cat.star_fx(name, True)   # (made a piece at a time first)
    end = time.monotonic() + 15
    while not w.tabctl.loaded("voice") and time.monotonic() < end:
        QApplication.processEvents()
    assert name in w.voice.fx.favorites


def test_edit_voice_and_a_training_keep_the_voice_tab(window, monkeypatch):  # noqa: F811
    """Both are the app window's or run on their own: the tab went, Edit voice closed by
    itself and the training stopped."""
    from soundboard.features.voice.ai.trainvoicesection import TrainControl
    w = window
    _built(w, "voice")
    w.voice.fx.open_tweak()
    _let_go(w)
    assert w.tabctl.loaded("voice") and w.voice.fx.dlg.isVisible()
    w.voice.fx.dlg.close()
    w.voice.ai.sec_trained.open_wizard(None)
    _let_go(w)
    assert w.tabctl.loaded("voice")
    w.voice.ai.sec_trained.wizard.hide()
    with monkeypatch.context() as patch:
        patch.setattr(TrainControl, "busy", lambda _s: True)
        _let_go(w)
        assert w.tabctl.loaded("voice")
    _let_go(w)
    assert not w.tabctl.loaded("voice")


def test_an_open_share_window_keeps_the_community_tab(window):  # noqa: F811
    from PySide6.QtWidgets import QDialog
    w = window
    _built(w, "store")
    d = QDialog(w.store)   # (as StoreTab.share makes its own, from a pad's menu too)
    d.show()
    _let_go(w, "store")
    assert w.tabctl.loaded("store") and isValid(d)
    d.close()
    _let_go(w, "store")
    assert not w.tabctl.loaded("store")
