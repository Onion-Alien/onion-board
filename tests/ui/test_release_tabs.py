"""Release RAM puts the built Store, Radio, Pocket and Voice tabs back to their circle when
they're out of sight and idle (TabControl.drop_idle_tabs): they're made again when next
opened. The one open, a station playing and a Store add in progress are left alone."""
import linecache
import time

from PySide6.QtCore import QCoreApplication, QEvent, QSize, Qt
from PySide6.QtGui import QColor, QImage, QResizeEvent
from PySide6.QtWidgets import QApplication

from soundboard.features.sounds.youtube import ytsearch
from soundboard.ui.window import taboff
from soundboard.ui.window.tabs import tabcontrol
from soundboard.ui.rail.tabinfo import TAB_INDEX
from test_mainwindow import window  # noqa: F401  (the real MainWindow)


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
    assert res._idle.interval() == int(tabcontrol.DROP_AFTER_S * 1000)
    res._idle.stop()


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
    from PySide6.QtTest import QTest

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
