"""Hotkeys that would fight each other: the overlay's own
keys and the keyboard layout under the default overlay key. Headless (the real
MainWindow on Qt's offscreen platform, no hotkeys registered)."""
from test_mainwindow import window  # noqa: F401  (the real MainWindow fixture)

from soundboard.control.hotkeys import winkeys
from soundboard.sounds.library import Config
from soundboard.ui.window import hotkeycontrol, tickcontrol
from soundboard.ui.window import mainwindow as main
from soundboard.ui.kit.tabhelp import TabHelpPopup


def registered(window, monkeypatch):  # noqa: F811
    sent = []
    monkeypatch.setattr(window.hotkeys, "register", lambda m: sent.append(dict(m)))
    window.hkctl.register_hotkeys()
    return sent[-1]


def test_the_overlay_follows_whats_playing_with_the_window_in_the_tray(window, monkeypatch):  # noqa: F811
    monkeypatch.setattr(winkeys, "exclusive_fullscreen", lambda: False)
    monkeypatch.setattr(window.hotkeys, "register", lambda m: None)
    window.show()                 # offscreen: nothing appears
    window.hide()                 # into the tray
    assert not window._ui_live
    window.hkctl.on_hotkey("__overlay__")
    seen = []
    monkeypatch.setattr(window.overlay, "tick", seen.append)
    window.tickctl.tick()
    assert seen and window.timer.interval() == tickcontrol.TICK_QUIET_MS   # nothing playing
    monkeypatch.setattr(window.engine, "playing", lambda: {"s0": (0.5, False)})
    window.tickctl.tick()
    assert window.timer.interval() == tickcontrol.TICK_MS   # full pace for the overlay
    window.hkctl.on_hotkey("__ov:close")
    window.tickctl.tick()
    assert window.timer.interval() == tickcontrol.TICK_IDLE_MS


def test_a_numpad_overlay_key_still_closes_it(window, monkeypatch):  # noqa: F811
    monkeypatch.setattr(winkeys, "exclusive_fullscreen", lambda: False)
    window.cfg.overlay_hotkey = "num 0"
    window.overlay.s.keys = "numpad"
    window.hkctl.on_hotkey("__overlay__")
    assert registered(window, monkeypatch)["num 0"] == "__overlay__"
    window.hkctl.on_hotkey("__ov:close")


def test_the_default_overlay_key_moves_off_a_letter_on_other_layouts(qapp, app_dir, monkeypatch):
    for name in ("set_main_device", "set_mon_device", "set_mic_device"):
        monkeypatch.setattr(main.Engine, name, lambda self, n: None)
    monkeypatch.setattr(winkeys.Hotkeys, "register", lambda self, m: None)
    monkeypatch.setattr(winkeys, "key_char", lambda vk: "ö" if vk == 0xC0 else "")  # German
    Config().save()
    w = main.MainWindow()
    try:
        w.soundctl._load_thread.join(15)
        assert w.cfg.overlay_hotkey == "alt+`" and w.cfg.overlay_key_checked
        w.cfg.overlay_hotkey = "`"               # picked again on purpose: left alone
        w.hkctl._fit_overlay_key()
        assert w.cfg.overlay_hotkey == "`"
    finally:
        w.close()
        w.soundctl._load_thread.join(15)
        w.deleteLater()


def test_a_us_layout_keeps_the_backtick(window):  # noqa: F811
    assert window.cfg.overlay_hotkey == "`" and window.cfg.overlay_key_checked


def test_a_sound_brought_back_gives_up_a_key_an_action_took_meanwhile(window, qapp):  # noqa: F811
    """F9 went to Stop all while the pad was on the Undo bar / in Recently deleted:
    the pad comes back without it, rather than showing a key that never plays it."""
    from conftest import process_events

    from soundboard.core.userdata import trash
    assert process_events(qapp, lambda: all(m.id in window.audio for m in window.cfg.sounds))
    for sid, done in (("s0", window.rmctl.undo_remove), ("s1", None)):
        window.meta(sid).hotkey = "f9"
        window.rmctl.remove_sound(sid)
        window.hkctl.set_global_hotkey("stop_hotkey", "f9")
        if done is None:   # from Recently deleted
            window.rmctl._finish_removals()
            window.rmctl._wait_bin()
            [it] = trash.items(trash.SOUND)
            assert window.rmctl._restore_deleted(trash.take(it.id))
        else:
            done()
        assert window.meta(sid).hotkey == "" and window.cfg.stop_hotkey == "f9"
        window.cfg.stop_hotkey = ""


def test_the_sounds_tab_quick_hotkeys_menu(window, monkeypatch):  # noqa: F811
    from PySide6.QtWidgets import QMenu
    window.hkctl.set_global_hotkey("stop_hotkey", "f9")
    menu = QMenu()
    window.hkctl._fill_quick_hotkeys(menu)
    texts = [a.text() for a in menu.actions()]
    assert "Stop everything\tF9" in texts and texts[-1] == "All hotkeys"

    class Picked:   # the key capture, answered with F10
        result_combo = "f10"

        def __init__(self, *a, **k):
            pass

        def exec(self):
            return True
    monkeypatch.setattr(hotkeycontrol, "HotkeyDialog", Picked)
    monkeypatch.setattr(hotkeycontrol, "free_dialog", lambda d: None)
    next(a for a in menu.actions() if a.text().startswith("Stop")).trigger()
    assert window.cfg.stop_hotkey == "f10"
    pages = []
    monkeypatch.setattr(window.setctl, "open_settings", pages.append)
    menu.actions()[-1].trigger()
    assert pages == ["hotkeys"]


def test_the_hotkeys_icon_ends_the_categories_row_and_opens_the_menu(window, qapp):  # noqa: F811
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from soundboard.ui.kit.wheelguard import DROP_GAP
    btn, menu, hold = window.btn_keys, window._keys_menu, window._toolbar_hold
    window.tabs.setCurrentWidget(window.sounds_page)
    window.show()

    def left_of(w):
        return w.mapTo(window, QPoint(0, 0)).x()
    for width, cats in ((1280, 3), (560, 3), (560, 14)):   # 14: more than fit beside it
        window.cfg.categories = [f"Category {i}" for i in range(cats)]
        window.catctl._fill_categories()
        window.resize(width, 800)
        QTest.qWait(50)
        assert btn.isVisible() and (btn.width(), btn.height()) == (28, 36)
        add = window.catctl.btn_cat_add
        assert left_of(btn) + btn.width() <= left_of(window.btn_view)   # before the order
        tools, bar = window.view_tools, window.sounds_toolbar
        if width == 1280:   # beside the tabs; in a narrow window on a line of their own
            assert left_of(add) + add.width() <= left_of(btn)
        else:
            assert tools.mapTo(window, QPoint(0, 0)).y() >= \
                add.mapTo(window, QPoint(0, 0)).y() + add.height()
        assert left_of(tools) + tools.width() == left_of(bar) + bar.width()
    assert hold.isVisible()
    QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
    try:
        assert menu.isVisible() and menu.actions()[-1].text() == "All hotkeys"
        end = btn.mapToGlobal(QPoint(btn.width(), btn.height()))
        # back over the page, not past it (wider than the room: from the screen's edge)
        assert menu.x() == max(btn.screen().availableGeometry().left(), end.x() - menu.width())
        assert menu.y() == end.y() + DROP_GAP
        assert btn.isDown()
    finally:
        menu.close()
    assert not btn.isDown()
    window.themectl._apply_theme("Light")   # the first open after a switch sat on the icon
    btn.click()
    try:
        assert menu.y() == btn.mapToGlobal(QPoint(0, btn.height())).y() + DROP_GAP
    finally:
        menu.close()


def test_tab_goes_from_the_categories_to_the_hotkeys_icon_to_the_pads(window):  # noqa: F811
    from soundboard.ui.kit.layout import focuschain
    w, seen = window.catctl.btn_cat_add, []
    for _i in range(12):
        w = focuschain.next_in_focus(w)
        seen.append(w)
    assert seen.index(window.btn_keys) < seen.index(window.grid.pads[0])


def test_tab_explanations_are_in_each_tabs_right_click_menu(window, monkeypatch):  # noqa: F811
    shown = []
    monkeypatch.setattr(TabHelpPopup, "exec", lambda box: shown.append(box.windowTitle()))
    for page, title in ((window.apps, "Send a program's sound"),
                        (window.sounds_page, "Your sounds")):
        menu = window.tabctl.tab_menu(window.tabs.indexOf(page))
        about = menu.actions()[0]
        assert about.text() == "About this tab"
        about.trigger()
        assert shown[-1] == title


def test_every_tab_has_an_about_this_tab(window):  # noqa: F811
    """Community's right-click had no About this tab: every other tab did."""
    for i in range(window.tabs.count()):
        menu = window.tabctl.tab_menu(i)
        assert menu.actions()[0].text() == "About this tab", window.tabs.widget(i)


def test_playing_a_sound_never_presses_a_key(window, qapp, monkeypatch):  # noqa: F811
    """Auto push-to-talk (pressing a key while a sound played) was removed: holding a
    key from another program could leave the whole PC unusable. Playing and ticking
    send no key at all."""
    from conftest import process_events
    assert process_events(qapp, lambda: "s0" in window.audio)
    sent = []
    monkeypatch.setattr(winkeys, "_send_all", lambda ev: sent.append(ev) or True)
    window.engine.sending = True

    class _Out:   # an open "send to others" output, so the sound really starts
        def stop(self):
            pass
        close = stop
    monkeypatch.setattr(window.engine, "main_stream", _Out())
    window.playctl.play("s0")
    window.tickctl.tick()
    assert sent == []


def test_the_overlay_page_names_its_hotkey(window, qapp):  # noqa: F811
    """Settings > Overlay is built after Hotkeys: its hotkey button still says the key
    (it was blank)."""
    from soundboard.features.settings.keys import pretty_key
    window.cfg.overlay_hotkey = "alt+`"
    d = window.setctl.open_settings("hotkeys")
    d.show_page("overlay")
    qapp.processEvents()
    buttons = d.hk_buttons["overlay_hotkey"]
    assert buttons and all(b.text() == pretty_key("alt+`") for b in buttons)


def test_narrow_hotkey_rows_put_the_key_under_the_words(window, qapp):  # noqa: F811
    """Settings > Hotkeys in a narrow window: each key button goes under its words (beside
    them, the words got a word a line); wide, back beside them."""
    from PySide6.QtWidgets import QApplication
    window.show()
    d = window.setctl.open_settings("hotkeys")
    b = d.hk_buttons["stop_hotkey"][0] if "stop_hotkey" in d.hk_buttons \
        else next(iter(d.hk_buttons.values()))[0]
    for width, under in ((440, True), (1280, False)):
        window.resize(width, 700)
        for _ in range(20):
            QApplication.processEvents()
        row = b.parentWidget()
        words = row.layout().itemAt(0).layout().itemAt(0).widget()
        assert (b.y() > words.y() + words.height() - 1) == under, width


def test_a_dead_hotkey_is_said_once_with_its_true_reason(window, monkeypatch, caplog):  # noqa: F811
    """It was said again at every register (each category, the overlay opening), and blamed
    another program whatever the reason. The key is never in the word that's counted."""
    said = []
    monkeypatch.setattr(window, "say", lambda text, *a, **k: said.append(text))
    results = {"windows+l": "windows", "f8": ""}
    window.hkctl.on_hotkeys_failed(results)
    window.hkctl.on_hotkeys_failed({})          # paused while a key is picked
    window.hkctl.on_hotkeys_failed(results)
    assert len(said) == 1 and "Windows keeps Windows+L for itself" in said[0]
    assert "nother program" not in said[0]
    warned = [r for r in caplog.records if r.funcName == "on_hotkeys_failed"]
    assert [r.why for r in warned] == ["windows"]
    window.hkctl.on_hotkeys_failed({**results, "foo": "unreadable"})   # only the new one
    assert len(said) == 2 and "foo" in said[1] and "Windows+L" not in said[1]
    window.hkctl.on_hotkeys_failed({"foo": ""})                        # works, then not again
    window.hkctl.on_hotkeys_failed({"foo": "unreadable"})
    assert len(said) == 3
