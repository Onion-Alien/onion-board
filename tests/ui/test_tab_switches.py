"""Settings > Tabs: switching the Radio, Apps, Triggers, Voice and Store tabs off and on
(Config.tabs_off, ui/window/taboff.py). A switched-off tab is hidden and never built."""
import pytest
from conftest import process_events
from PySide6.QtCore import QPoint, Qt
from test_mainwindow import window as main_window  # noqa: F401  (the real MainWindow)

from soundboard.control.api import remote
from soundboard.sounds.library import Config, clean_setting
from soundboard.features.settings.settings import SettingsDialog
from soundboard.ui.window import mainwindow as main
from soundboard.ui.window import taboff
from soundboard.features.apps.appspanel import AppsTab
from soundboard.features.radio.radiopanel import RadioTab
from soundboard.features.store.storetab import StoreTab
from soundboard.ui.rail.tabinfo import TAB_INDEX, TABS
from soundboard.features.triggers.triggerstab import TriggersTab
from soundboard.features.autoplay.tab import AutoplayTab
from soundboard.features.pocket.pockettab import PocketTab
from soundboard.features.upnext.tab import UpNextTab
from soundboard.features.voice.voicepanel import VoicePanel

REAL = {"radio": RadioTab, "apps": AppsTab, "triggers": TriggersTab, "voice": VoicePanel,
        "store": StoreTab, "pocket": PocketTab, "autoplay": AutoplayTab,
        "upnext": UpNextTab}


def test_saved_tab_numbers_keep_their_original_meaning():
    # Config.tab stores an integer even when the user reorders the rail.
    saved = ("sounds", "radio", "apps", "triggers", "voice", "setup", "store", "pocket", "autoplay",
             "upnext")
    for index, key in enumerate(saved):
        assert TAB_INDEX[key] == index



@pytest.fixture
def window(main_window):  # noqa: F811
    return main_window


def test_off_hides_the_tab_and_on_builds_it_again(window):
    w = window
    for key, cls in REAL.items():
        i = TAB_INDEX[key]
        assert isinstance(getattr(w, key), cls) and w.tabs.isTabVisible(i)
        w.tabctl.set_tab_on(key, False)
        assert not isinstance(getattr(w, key), cls)
        assert not w.tabs.isTabVisible(i)
        assert key in w.cfg.tabs_off
    # the voices went with the tab; the chain stays for Clean mic (Settings → Audio)
    assert w.engine.voice_chain is w.voice_chain and not w.voice_chain.changes_voice
    assert w.tabs.count() == len(TABS)    # every tab keeps its place
    for key, cls in REAL.items():
        w.tabctl.set_tab_on(key, True)
        w.tabctl.load_tab(key)   # (Radio, Apps, Store, Pocket: made when first opened)
        i = TAB_INDEX[key]
        assert isinstance(getattr(w, key), cls) and w.tabs.isTabVisible(i)
        page = w.radio_page if key == "radio" else getattr(w, key)
        assert w.tabs.widget(i) is page
        # no description on hover: just the name, and only while the tab is icon-only
        assert w.tabs.tabToolTip(i) in ("", TABS[i][0])
    assert w.cfg.tabs_off == []
    assert w.engine.voice_chain is w.voice_chain is w.voice.chain


def test_switching_tabs_doesnt_write_the_settings_each_time(window):
    """The open tab was saved 0.1 s after every switch: the whole settings file
    written for each click. It's saved with the next save (or a while later)."""
    w = window
    w._save_timer.stop()
    w._quiet_save.stop()
    for key in ("voice", "triggers", "sounds"):
        w.tabs.setCurrentIndex(TAB_INDEX[key])
    assert w.cfg.tab == TAB_INDEX["sounds"]
    assert not w._save_timer.isActive() and w._quiet_save.isActive()
    w._save_now()   # any other save takes it along
    assert not w._quiet_save.isActive()


def test_switching_off_the_open_tab_goes_to_sounds(window):
    w = window
    w.tabs.setCurrentIndex(TAB_INDEX["voice"])
    w.tabctl.set_tab_on("voice", False)
    assert w.tabs.currentIndex() == 0 and w.cfg.tab == 0


def test_switching_another_tab_keeps_the_open_one(window):
    w = window
    w.tabs.setCurrentIndex(TAB_INDEX["setup"])
    w.tabctl.set_tab_on("apps", False)
    w.tabctl.set_tab_on("apps", True)
    assert w.tabs.currentIndex() == TAB_INDEX["setup"]


def test_stand_ins_answer_the_window(window):
    """What the window does with every tab still works with them off."""
    w = window
    for key in taboff.KEYS:
        w.tabctl.set_tab_on(key, False)
    w.playctl.stop_all()
    w.retheme() if hasattr(w, "retheme") else None
    w.hkctl._set_voice(True)            # the voice hotkey: nothing to switch on
    assert not w.voice.fx.btn_power.isChecked()
    w.resize(500, 400)
    w.fitctl._refit()
    assert remote.dispatch(w, "voice", {"on": "1"}) == (409, remote.VOICE_OFF)
    assert remote.dispatch(w, "radio", {}) == (409, remote.RADIO_OFF)


def test_a_switched_off_tab_is_never_built(qapp, app_dir, monkeypatch):
    """Off from the last run: the real tab's class isn't even called."""
    from PySide6.QtCore import QEvent

    from engine.playback import engine
    from soundboard.control.hotkeys import winkeys
    for name in ("set_main_device", "set_mon_device", "set_mic_device"):
        monkeypatch.setattr(engine.Engine, name, lambda self, n: None)
    monkeypatch.setattr(winkeys.Hotkeys, "register", lambda self, m: None)
    Config(tabs_off=list(taboff.KEYS), tab=TAB_INDEX["voice"], mic_first=True).save()
    for cls in REAL.values():
        monkeypatch.setattr(cls, "__init__", lambda *a, **k: pytest.fail("built"))
    w = main.MainWindow()
    try:
        w.soundctl._load_thread.join(15)
        w.load_triggers()
        assert w.cfg.tabs_off == list(taboff.KEYS)
        assert w.tabs.isTabVisible(w.tabs.currentIndex())   # not the saved, hidden one
        assert [w.tabs.isTabVisible(i) for i in range(w.tabs.count())] == [
            True, False, False, False, False, True, False, False, False, False]
        assert w.engine.voice_chain is w.voice_chain and not w.voice_chain.changes_voice
    finally:
        w.close()
        w.soundctl._load_thread.join(15)
        w.deleteLater()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)


def test_settings_page_switches_them(window):
    d = SettingsDialog(window, "tabs")
    assert set(d.tab_boxes) == set(taboff.KEYS)
    d.tab_boxes["triggers"].setChecked(False)
    assert "triggers" in window.cfg.tabs_off
    assert not window.tabs.isTabVisible(TAB_INDEX["triggers"])
    d.tab_boxes["triggers"].setChecked(True)
    assert window.tabctl.tab_on("triggers")
    d.close()
    d.deleteLater()


def test_settings_pages_build_with_every_tab_off(window):
    for key in taboff.KEYS:
        window.tabctl.set_tab_on(key, False)
    d = SettingsDialog(window, "tabs")   # not lazy: every page, Add-ons and Audio too
    assert not any(b.isChecked() for b in d.tab_boxes.values())
    d.close()
    d.deleteLater()


def test_saved_list_keeps_a_newer_versions_tabs():
    assert clean_setting("tabs_off", ["voice", "", 3, "future", "voice"]) == ["voice", "future"]


# ---------------------------------------------------------------- what still talks to a
# switched-off (or swapped) tab

def _flush_deletes(qapp):
    from PySide6.QtCore import QEvent
    qapp.sendPostedEvents(None, QEvent.DeferredDelete)
    qapp.processEvents()


def test_an_open_settings_window_follows_the_triggers_tab(window, qapp):
    """Settings stays open while a tab is switched off from its Tabs page: the Add-ons
    page must not keep the old (deleted) Triggers tab and crash on a click."""
    d = SettingsDialog(window, "tabs")
    d.tab_boxes["triggers"].setChecked(False)
    _flush_deletes(qapp)
    for key in ("get", "check", "reinstall", "report", "remove"):
        d.watch_buttons[key].click()
    assert all(b.isHidden() for b in d.watch_buttons.values())
    assert "switched off" in d.addon_label.text()
    d.tab_boxes["triggers"].setChecked(True)
    _flush_deletes(qapp)
    assert not d.watch_buttons["get"].isHidden()   # back: Onion Watch can be got again
    d.close()
    d.deleteLater()


def test_an_open_settings_window_follows_the_voice_tab(window, qapp, monkeypatch):
    """The Audio page's Custom voices card belongs to the Voice tab: it goes with it,
    comes back with it, and its buttons reach the tab that's there now."""
    window.cfg.settings_advanced = True   # (an expert card: Show advanced)
    d = SettingsDialog(window, "tabs")
    card = d.voices_card
    assert not card.isHidden()
    d.tab_boxes["voice"].setChecked(False)
    _flush_deletes(qapp)
    assert card.isHidden()
    d.tab_boxes["voice"].setChecked(True)
    _flush_deletes(qapp)
    assert not card.isHidden()
    from soundboard.features.voice.speech.speechpanel import SpeechPanel
    shown = []
    monkeypatch.setattr(SpeechPanel, "show_custom_voices",
                        lambda self: shown.append(self))
    d.voices_show.click()
    # (switched on again, the tab is made a piece at a time)
    assert process_events(qapp, lambda: shown, timeout=15)
    assert shown == [window.voice.speech]          # the new tab's, not the deleted one's
    assert window.tabs.currentWidget() is window.voice
    d.close()
    d.deleteLater()


def test_settings_built_with_voice_off_has_the_card_once_it_is_on(window, qapp):
    window.tabctl.set_tab_on("voice", False)
    window.cfg.settings_advanced = True   # (an expert card: Show advanced)
    d = SettingsDialog(window, "tabs")
    assert d.voices_card.isHidden()
    d.tab_boxes["voice"].setChecked(True)
    assert not d.voices_card.isHidden()
    d.close()
    d.deleteLater()


def test_a_long_voice_job_finishing_after_the_tab_is_off(window, qapp, monkeypatch):
    """A module install, AI voices download or translation download runs for minutes
    on a worker thread; switching the Voice tab off meanwhile must not end in a crash
    report when it finishes."""
    import threading

    from soundboard.addons import aiaddon, modules
    from soundboard.speech.realtime import translation
    go = threading.Event()
    started = []

    def slow(*_a, **_k):
        started.append(threading.current_thread())
        go.wait(10)
        return True
    monkeypatch.setattr(modules, "install", slow)
    monkeypatch.setattr(aiaddon, "latest", lambda *a, **k: slow() and None)
    monkeypatch.setattr(translation, "download", lambda m, progress, cancelled: slow())
    sp, ai = window.voice.speech, window.voice.ai
    jobs = 1
    ai._get()
    if sp.module is not None:
        sp.installs._install()
        jobs += 1
    lang = next((m for m in window.voice.modules if m.kind == "translation"), None)
    if lang is not None:
        monkeypatch.setattr(type(sp), "_lang", lambda self: lang)
        sp.installs._download()
        jobs += 1
    assert process_events(qapp, lambda: len(started) >= jobs, timeout=5)
    window.tabctl.set_tab_on("voice", False)
    _flush_deletes(qapp)
    go.set()
    for t in started:
        t.join(10)
    qapp.processEvents()


def test_an_ai_voices_download_that_fails_is_said_not_reported(window, qapp, monkeypatch):
    """The connection dropping mid-download (UpdateError) is said on the tab, never
    saved as a crash report (2.0.2's error at updates.py:376)."""
    import threading

    from soundboard.addons import aiaddon
    from soundboard.core.diagnostics import applog
    from soundboard.core.upkeep import updates
    reported, ran = [], []

    def offline(*_a, **_k):
        ran.append(threading.current_thread())
        raise updates.UpdateError("the download failed (the connection dropped)")
    monkeypatch.setattr(aiaddon, "latest", offline)
    monkeypatch.setattr(applog, "report", lambda *a, **k: reported.append(a))
    window.voice.ai._get()
    assert process_events(qapp, lambda: bool(ran), timeout=5)
    ran[0].join(10)
    qapp.processEvents()
    assert not reported


def test_onion_watch_download_finishing_after_the_tab_is_off(window, qapp, monkeypatch):
    import threading

    from soundboard.addons import watchaddon
    go, started = threading.Event(), []

    def slow(cancelled=None):
        started.append(threading.current_thread())
        go.wait(10)
        return None   # "no release": the download ends with an error
    monkeypatch.setattr(watchaddon, "latest", slow)
    window.triggers.get()
    assert process_events(qapp, lambda: bool(started), timeout=5)
    window.tabctl.set_tab_on("triggers", False)
    _flush_deletes(qapp)
    go.set()
    started[0].join(10)
    qapp.processEvents()


def test_the_onion_watch_fix_banner_with_the_tab_off(window):
    """Onion Watch's updates are checked for while its Triggers tab is switched off: an
    urgent one's banner shows on that tab only, so it doesn't show at all then (its
    button once raised AttributeError, reaching for the stand-in tab's offer)."""
    from types import SimpleNamespace
    w = window
    w.tabctl.set_tab_on("triggers", False)
    w.watch_offer = SimpleNamespace(version="9.9.9", urgent="a fix")
    assert w.alertctl._urgent_now() is None
    w.alertctl._show_urgent()
    assert w.urgent_bar.isHidden()


def test_a_newer_onion_watch_with_the_tab_off_and_auto_updates_on(window, monkeypatch):
    """The start's update check finds a newer Onion Watch while its Triggers tab is
    switched off and add-ons update by themselves: nothing happens (the tab isn't
    there), where the stand-in once raised AttributeError for auto_update."""
    from soundboard.addons import autoupdate, watchaddon
    w = window
    w.tabctl.set_tab_on("triggers", False)
    monkeypatch.setattr(autoupdate, "wanted", lambda cfg: True)
    w.updctl._addons_auto = True
    w.updctl._on_watch_update(watchaddon.Offer("9.9.9", notes="Fixes."))
    w.updctl._on_watch_update(watchaddon.Offer("9.9.9", urgent="triggers stop firing"))
    assert w.urgent_bar.isHidden()


def test_importing_settings_switches_the_tabs_live(window, qapp):
    """A settings backup carries tabs_off: the window follows it at once, never a
    saved list that says one thing while the window shows another."""
    window.impctl._apply_backup_settings({"tabs_off": ["voice", "radio"]})
    assert isinstance(window.voice, taboff.VoiceOff)
    assert not isinstance(window.radio, RadioTab)
    assert not window.tabs.isTabVisible(TAB_INDEX["voice"])
    assert window.engine.voice_chain is window.voice_chain   # (kept: Clean mic)
    window.impctl._apply_backup_settings({"tabs_off": []})
    assert isinstance(window.radio, taboff.TabLoading)   # made when it's first opened
    window.tabctl.load_tab("radio")
    assert isinstance(window.voice, taboff.TabLoading)
    window.tabctl.load_tab("voice")
    assert isinstance(window.voice, VoicePanel) and isinstance(window.radio, RadioTab)
    assert window.tabs.isTabVisible(TAB_INDEX["voice"])
    assert window.engine.voice_chain is window.voice.chain
    d = SettingsDialog(window, "tabs")   # every page builds with what's there now
    d.close()
    d.deleteLater()


def test_the_voice_hotkey_beeps_fail_with_the_tab_off(window, monkeypatch):
    cues = []
    monkeypatch.setattr(window.playctl, "cue", lambda kind: cues.append(kind))
    window.tabctl.set_tab_on("voice", False)
    window.hkctl.on_hotkey("__voice__")
    window.hkctl.on_hotkey("__voicehold__")
    window.hkctl.on_hotkey_released("__voicehold__")
    assert cues == ["fail"]
    assert not window.voice.fx.btn_power.isChecked()


def test_apps_switched_off_right_after_it_is_built(window, qapp):
    """With remembered programs the Apps tab starts itself 1.5 s after it's made."""
    import time
    window.cfg.apps_paths = {"c:\\games\\x.exe": {"exe": "x.exe"}}
    window.tabctl.set_tab_on("apps", False)
    window.tabctl.set_tab_on("apps", True)
    window.tabctl.set_tab_on("apps", False)
    _flush_deletes(qapp)
    end = time.monotonic() + 2.0
    while time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.02)


def test_keyboard_never_lands_on_a_hidden_tab(window, qapp):
    from PySide6.QtTest import QTest
    for key in taboff.KEYS:
        window.tabctl.set_tab_on(key, False)
    window.tabs.setCurrentIndex(0)
    for _ in range(4):
        QTest.keyClick(window.tabs, Qt.Key_Tab, Qt.ControlModifier)
        assert window.tabs.isTabVisible(window.tabs.currentIndex())
    window.tabs.setCurrentIndex(TAB_INDEX["setup"])
    QTest.keyClick(window.tabs.tabBar(), Qt.Key_Left)
    assert window.tabs.isTabVisible(window.tabs.currentIndex())


@pytest.fixture
def fake_watch(app_dir, request):
    """A made-up Onion Watch installed where the window looks for it."""
    from test_triggers_module import make_module
    from test_triggerstab import PANEL

    from soundboard.addons import modules
    name = f"fakewatch_tabs_{abs(hash(request.node.name)) % 10**8}"
    make_module(app_dir / "modules" / "onion-watch", package=name, board=PANEL)
    yield name
    modules._forget(name)


def test_off_on_cycles_leave_nothing_behind(window, qapp, fake_watch):
    """off -> on -> off -> on, again and again: one of each tab, no extra signal
    connections, no Onion Watch or voice chain left running."""
    import gc

    from PySide6.QtWidgets import QApplication

    from soundboard.online.network import net
    from soundboard.features.voice.ai.aivoicepanel import AiVoicePanel
    from soundboard.features.radio.radiopanel import RadioOff
    from soundboard.features.triggers.triggershost import BoardHost
    from soundboard.features.voice.voicepanel import SpeechPanel
    from engine.dsp.voicefx import VoiceChain
    w = window
    counted = (*REAL.values(), BoardHost, VoiceChain, SpeechPanel, AiVoicePanel,
               taboff.TabOff, RadioOff)
    # Only what this test makes is counted. An earlier test's window can still be
    # around, held by something outside Python's view (a pending timer's lambda keeps
    # one until it fires), and let go in the middle of this test: its tabs and
    # listeners going then changed the numbers. So whatever is already here is held
    # until the end, and left out.
    gc.collect()
    already = [o for o in gc.get_objects() if isinstance(o, counted)]
    already_ids = {id(o) for o in already}
    old_listeners = list(net._listeners)
    old_listener_ids = {id(ref) for ref in old_listeners}
    for key in taboff.KEYS:   # once round, so every count below is a settled one
        w.tabctl.set_tab_on(key, False)
        w.tabctl.set_tab_on(key, True)
        w.tabctl.load_tab(key)   # (Radio, Apps, Store, Pocket: as if opened)
    w.load_triggers()         # (already in: does nothing)

    def counts():
        # a tab that's just gone can take a few collections to really let go
        # (how many depends on the machine), so look again until the numbers stop
        last = None
        for _ in range(10):
            _flush_deletes(qapp)
            gc.collect()
            _flush_deletes(qapp)
            now = snapshot()
            if now == last:
                break
            last = now
        return now

    def snapshot():
        alive = sum(ref() is not None for ref in net._listeners
                    if id(ref) not in old_listener_ids)
        objs = [o for o in gc.get_objects() if id(o) not in already_ids]
        return {"net listeners": alive, "fit steps": len(w.fitctl._fit.steps),
                "stack": len(w.fitctl._stack_cols), "tabs": w.tabs.count(),
                "radio pages": w.radio_page.count(),
                "watch panels": sum(type(x).__name__ == "Panel"
                                    for x in QApplication.allWidgets()),
                # nothing still holds an old tab (a hook, a closure, the host)
                **{cls.__name__: sum(isinstance(o, cls) for o in objs) for cls in counted}}
    before = counts()
    assert before["watch panels"] == 1
    calls = []   # each Onion Watch panel's log (not the panel: that would keep it)
    for _ in range(4):
        for key in taboff.KEYS:
            if key == "triggers":
                calls.append(w.triggers.panel.calls)
            w.tabctl.set_tab_on(key, False)
            assert w.engine.voice_chain is w.voice_chain   # (Clean mic's: never goes)
            w.tabctl.set_tab_on(key, True)
            w.tabctl.load_tab(key)   # (Radio, Apps, Store, Pocket: as if opened)
            assert isinstance(getattr(w, key), REAL[key])
            if key == "triggers":   # switched back on: Onion Watch is loaded again at once
                assert not w.triggers.pending and w.triggers.panel is not None
        assert w.engine.voice_chain is w.voice_chain is w.voice.chain
        assert w.triggers.panel is not None
        assert counts() == before
    assert len(calls) == 4 and all("shutdown" in c for c in calls)


def test_the_onion_watch_nudge_is_hooked_once(window, monkeypatch):
    """Watching was on before Onion Watch became an add-on: the tab is tinted until
    it's opened. Switching it off and on again mustn't stack up a hook each time."""
    window.cfg.screen = {"on": True, "triggers": [{"id": "a", "name": "Died"}]}
    window.tabs.setCurrentIndex(0)
    for _ in range(3):
        window.tabctl.set_tab_on("triggers", False)
        window.tabctl.set_tab_on("triggers", True)
        assert window.triggers.needs_nudge()
    nudged = []
    monkeypatch.setattr(window.triggers, "nudged", lambda: nudged.append(1))
    window.tabs.setCurrentIndex(TAB_INDEX["triggers"])
    window.tabs.setCurrentIndex(0)
    window.tabs.setCurrentIndex(TAB_INDEX["triggers"])
    assert nudged == [1]


def test_off_from_the_start_then_on_and_off_again(qapp, app_dir, monkeypatch, fake_watch):
    from PySide6.QtCore import QEvent

    from engine.playback import engine
    from soundboard.control.hotkeys import winkeys
    for name in ("set_main_device", "set_mon_device", "set_mic_device"):
        monkeypatch.setattr(engine.Engine, name, lambda self, n: None)
    monkeypatch.setattr(winkeys.Hotkeys, "register", lambda self, m: None)
    Config(tabs_off=list(taboff.KEYS), mic_first=True).save()
    w = main.MainWindow()
    try:
        w.soundctl._load_thread.join(15)
        w.load_triggers()
        steps = len(w.fitctl._fit.steps)
        for _ in range(2):
            for key, cls in REAL.items():
                w.tabctl.set_tab_on(key, True)
                if key in w.tabctl.LAZY:   # made when it's first opened
                    assert isinstance(getattr(w, key), taboff.TabLoading)
                    w.tabctl.load_tab(key)
                assert isinstance(getattr(w, key), cls)
                assert w.tabs.isTabVisible(TAB_INDEX[key])
            assert w.engine.voice_chain is w.voice_chain is w.voice.chain
            assert not w.triggers.pending   # switched on: Onion Watch loads at once
            assert w.triggers.panel is not None
            for key in REAL:
                w.tabctl.set_tab_on(key, False)
            assert w.engine.voice_chain is w.voice_chain and not w.voice_chain.changes_voice
            assert len(w.fitctl._fit.steps) == steps
        w.resize(500, 400)
        w.fitctl._refit()
    finally:
        w.close()
        w.soundctl._load_thread.join(15)
        w.deleteLater()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)


def test_a_new_user_starts_with_the_basic_tabs():
    cfg = Config.first_start()
    # Sounds, Voice, Store and Setup
    assert cfg.tabs_off == ["radio", "apps", "triggers", "pocket", "upnext", "chat"]
    assert Config().tabs_off == []   # settings saved before keep every tab they had


def test_more_tabs_lists_the_switched_off_ones_and_adds_one(window, monkeypatch):
    w = window
    steps = []
    monkeypatch.setattr(main.usage, "step", lambda cfg, name, saved=None: steps.append(name))
    assert w.btn_more_tabs.isHidden()                      # every tab on: nothing to add
    w.tabctl.set_tab_on("radio", False)
    w.tabctl.set_tab_on("triggers", False)
    assert not w.btn_more_tabs.isHidden()
    menu = w.more_menu
    menu.aboutToShow.emit()
    texts = [a.text() for a in menu.actions() if not a.isSeparator() and a.text()]
    assert texts[0].startswith("Radio: ") and texts[1].startswith("Triggers: ")
    assert texts[-1] == "Choose tabs in Settings" and len(texts) == 3
    opened = []
    monkeypatch.setattr(w.setctl, "open_settings", lambda page="privacy": opened.append(page))
    menu.actions()[-1].trigger()
    assert opened == ["tabs"]
    [a for a in menu.actions() if a.text().startswith("Triggers")][0].trigger()
    assert w.tabctl.tab_on("triggers") and w.tabs.currentIndex() == TAB_INDEX["triggers"]
    assert steps == ["added-triggers-tab"]   # counted now, not with tomorrow's count
    w.tabctl.set_tab_on("radio", True)
    assert w.btn_more_tabs.isHidden()


def test_right_click_hides_a_tab_and_more_tabs_brings_it_back(window, monkeypatch):
    w = window
    shown = []
    monkeypatch.setattr(w, "toast", lambda text, kind="": shown.append(text))
    w.tabs.setCurrentIndex(TAB_INDEX["radio"])
    w.tabctl.hide_tab("radio")
    assert not w.tabctl.tab_on("radio") and w.tabs.currentIndex() == 0
    assert "More tabs" in shown[0]
    assert w.rail.isAncestorOf(w.btn_more_tabs)   # under the tabs on the rail
    assert not w.btn_more_tabs.isHidden()
    menu = w.more_menu
    menu.aboutToShow.emit()
    [a for a in menu.actions() if a.text().startswith("Radio")][0].trigger()
    assert w.tabctl.tab_on("radio")


def test_more_tabs_counts_opened_added_and_closed(window, qapp, monkeypatch):
    from soundboard.core.reports import usage
    w = window
    seen = []
    monkeypatch.setattr(usage, "used", seen.append)
    w.tabctl.set_tab_on("radio", False)
    w.tabctl.set_tab_on("voice", False)
    menu = w.more_menu
    menu.aboutToShow.emit()                  # looked, closed, added nothing
    menu.aboutToHide.emit()
    process_events(qapp, lambda: "more-tabs-closed" in seen)
    assert seen == ["more-tabs-opened", "more-tabs-closed"]
    seen.clear()
    menu.aboutToShow.emit()                  # a card picked: the menu hides first
    menu.aboutToHide.emit()
    from soundboard.ui.window.tabs.moretabs import TabCard
    [c for c in menu.findChildren(TabCard)][0].picked.emit()
    process_events(qapp, lambda: False, timeout=0.2)   # the closed check runs, and passes
    assert seen == ["more-tabs-opened", "more-tabs-added-radio"] and w.tabctl.tab_on("radio")
    w.tabctl.hide_tab("voice")
    assert seen[-1] == "tab-hidden-voice"
    assert all(k in usage.FEATURES for k in seen)


def test_more_tabs_cards_all_say_what_the_tab_is_for():
    """Every tab that can be hidden has its + More tabs card text (Community had none)."""
    from soundboard.ui.rail import tabinfo
    from soundboard.ui.window import taboff
    assert set(tabinfo.PITCH) == set(taboff.KEYS)


def test_more_tabs_menu_opens_clear_of_its_button(window, qapp):
    """+ More tabs' menu opens beside the button on the rail, a few px clear of it, not
    down over the tabs (and with no menu arrow's room, the + is centred like the rest)."""
    from soundboard.ui.window.tabs import moretabs
    w = window
    w.rail.set_open(False)   # the offscreen screen is small: room for the menu beside
    w.show()
    w.tabctl.set_tab_on("radio", False)
    btn, menu = w.btn_more_tabs, w.more_menu
    assert isinstance(menu, moretabs.Menu)
    assert btn.menu() is None
    btn.click()
    process_events(qapp, menu.isVisible)
    try:
        at = btn.mapToGlobal(QPoint(0, 0))
        assert menu.x() == at.x() + btn.width() + moretabs.GAP and menu.y() == at.y()
    finally:
        menu.close()


def test_a_rail_packed_once_stays_put_across_setup(window):
    """The rail packed for a short while (a bar showing for a moment) came back only once
    the window grew, and the side kept for the other tabs held it packed: switching into
    Setup (fitted fresh) and out again made the rail's buttons jump on every switch."""
    w = window
    w.resize(1330, 1340)
    w.show()
    w.tabs.setCurrentIndex(TAB_INDEX["radio"])
    fit = w.fitctl._fit
    i = next(i for i, s in enumerate(fit.steps) if s[2] == w.rail.compact)
    fit._apply(i, True)
    fit._at[i] = (1330, 1340, False)
    w.fitctl._note_side()
    for key in ("setup", "radio", "setup", "voice"):
        w.tabs.setCurrentIndex(TAB_INDEX[key])
        assert not w.rail._compact, key


def test_a_small_window_and_setup_leave_nothing_collapsed_for_good(window, qapp, monkeypatch):
    """With a voice's bar showing, going into Setup moved the bar back, which asked for a
    fit in the middle of undoing the rest. That fit's choices were then forgotten: the
    window measured everything twice (a 6 s freeze on a slower, busy PC), and Say's Stop
    and the mixer's Listen never came back, not even in a big window."""
    w = window
    fit_ctl = w.fitctl
    w.resize(1700, 950)
    w.show()
    w.tabs.setCurrentIndex(TAB_INDEX["voice"])
    bar = w.voice.lang_bar
    monkeypatch.setattr(bar, "_is_on", lambda: True)
    bar.show_picked_row(True)
    process_events(qapp, lambda: False, 0.3)
    stop = w.voice.speech.say_stop
    assert stop.isVisible()
    gave_way, mixer = dict(fit_ctl._fit.applied()), w.mixer.minimumSizeHint().width()
    w.resize(700, 600)
    process_events(qapp, lambda: False, 0.3)
    assert bar.picked.property("pinned") is True   # stays pinned even in a short window
    fits = []
    real = fit_ctl._refit_layout
    monkeypatch.setattr(fit_ctl, "_refit_layout", lambda: (fits.append(1), real())[1])
    fit_ctl._tab_fits = {}   # nothing kept for this size: the slow way in
    w.tabs.setCurrentIndex(TAB_INDEX["setup"])
    assert len(fits) == 1
    w.tabs.setCurrentIndex(TAB_INDEX["voice"])
    process_events(qapp, lambda: False, 0.2)
    w.resize(1700, 950)
    process_events(qapp, lambda: False, 0.5)
    assert stop.isVisible()
    assert w.mixer.minimumSizeHint().width() == mixer
    assert set(fit_ctl._fit.applied()) == set(gave_way)


def test_more_tabs_groups_hold_every_tab_once_and_tag_the_new_ones(window):
    from PySide6.QtWidgets import QLabel
    from soundboard.ui.window.tabs import moretabs
    from soundboard.ui.window import taboff
    keys = [k for _title, some in moretabs.GROUPS for k in some]
    assert sorted(keys) == sorted(taboff.KEYS)   # (one left out would never be offered)
    w = window
    for key in ("radio", "voice", "autoplay"):
        w.tabctl.set_tab_on(key, False)
    menu = w.more_menu
    menu.aboutToShow.emit()

    def words(name):
        return [x.text() for x in menu.findChildren(QLabel) if x.objectName() == name]
    assert words("section") == ["More sounds", "Plays by itself", "Voice and phone"]
    assert words("pill") == ["Beta"]   # Autoplay's
    for key in ("radio", "voice"):
        w.tabctl.set_tab_on(key, True)
    menu.aboutToShow.emit()
    assert words("section") == []   # one group: no name over it
