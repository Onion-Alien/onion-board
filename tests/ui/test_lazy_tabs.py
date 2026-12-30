"""Voice, Radio, Apps, Store, Pocket and Autoplay are made the first time they are opened
(TabControl.LAZY): a circle going round stands in until then, and a board that never opens them
never builds them."""
import time

import shiboken6
import pytest
from PySide6.QtWidgets import QApplication, QLabel

from soundboard.ui.window import taboff
from soundboard.ui.window.tabs.tabcontrol import TabControl
from soundboard.ui.rail.tabinfo import TAB_INDEX
from test_mainwindow import window  # noqa: F401  (the real MainWindow)

LAZY_TABS = True   # (test_mainwindow.window: leave them unmade)


def _wait(cond, secs=3.0):
    end = time.monotonic() + secs
    while not cond() and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.005)
    assert cond()


def test_lazy_tabs_wait_for_first_open(window):  # noqa: F811
    w = window
    for key in ("apps", "store", "pocket", "radio", "voice"):
        w.set_option("tabs_off", [k for k in w.cfg.tabs_off if k != key])
    for key in ("apps", "store", "pocket", "autoplay"):
        w.tabctl._swap_tab(key)
    w.netctl._radio_follow_switch()
    for key in w.tabctl.LAZY:
        assert isinstance(getattr(w, key), taboff.TabLoading), key
    assert not w.tabctl.loaded("voice")
    assert not isinstance(w.triggers, taboff.TabLoading)
    for key in ("apps", "store", "pocket", "radio", "voice"):
        page = w.radio_page if key == "radio" else getattr(w, key)
        w.tabs.setCurrentWidget(page)
        # (Radio: behind its circle until its stations are in, RadioTab.prepare)
        _wait(lambda k=key: not isinstance(getattr(w, k), taboff.TabLoading), 15)
        assert w.tabs.currentIndex() == TAB_INDEX[key], key   # still on it once made
        made = getattr(w, key)
        QApplication.processEvents()
        assert getattr(w, key) is made   # made once, kept


def test_autoplay_waits_for_its_first_open(window):  # noqa: F811
    """It was built at every start, for people who never open it."""
    w = window
    w.set_option("tabs_off", [k for k in w.cfg.tabs_off if k != "autoplay"])
    w.cfg.autoplays = [{"name": "Mine", "picks": ["Old"]}]
    w.tabctl._swap_tab("autoplay")
    assert isinstance(w.autoplay, taboff.TabLoading) and not w.tabctl.loaded("autoplay")
    assert "autoplay" in w.tab_info   # (About this tab, before it's made)
    # a category renamed meanwhile: the saved ones follow it
    w.catctl._retag_autoplays(lambda tag: "New" if tag == "Old" else tag)
    w.tabs.setCurrentWidget(w.autoplay)
    _wait(lambda: w.tabctl.loaded("autoplay"), 15)
    assert [(a.name, a.picks) for a in w.autoplay.run.items] == [("Mine", ["New"])]
    assert len(w.autoplay.cards) == 1


def test_remote_poll_stays_light_until_a_voice_request(window):  # noqa: F811
    from soundboard.control.api import remote

    w = window
    w.show()
    QApplication.processEvents()
    code, state = remote.dispatch(w, "status", {})
    assert code == 200 and not state["voice"] and not state["voices_on"]
    assert isinstance(w.voice, taboff.VoiceLoading)
    assert w.setctl._settings_kept is None and w.setctl._spare_editor is None
    code, state = remote.dispatch(w, "voices", {})
    assert code == 200 and state["voices"] and w.tabctl.loaded("voice")


@pytest.fixture
def voice_keys(window, monkeypatch):  # noqa: F811
    """The voices' keys, the Voice tab not made yet: {voice: what its key does}, and how
    many times the tab was made."""
    w = window
    registered, made = {}, []
    monkeypatch.setattr(w.hotkeys, "register", registered.update)
    w.cfg.voice_hotkeys = {"Robot": "ctrl+7", "Chipmunk": "ctrl+8"}
    w.hkctl.register_hotkeys()
    real = w._new_tab
    monkeypatch.setattr(w, "_new_tab", lambda key: (made.append(key), real(key))[1])
    assert isinstance(w.voice, taboff.VoiceLoading)
    return {"Robot": registered["ctrl+7"], "Chipmunk": registered["ctrl+8"]}, made


def _all_done(w):
    """The Voice tab in, and every key that waited for it carried out."""
    _wait(lambda: w.tabctl.loaded("voice"), 15)
    for _ in range(20):
        QApplication.processEvents()


def test_voice_key_loads_once_without_switching_tabs(window, voice_keys):  # noqa: F811
    w, (keys, made) = window, voice_keys
    before = w.tabs.currentIndex()
    w.hkctl.on_hotkey(keys["Robot"])
    _all_done(w)
    assert w.voice.fx.btn_power.isChecked() and w.voice.fx.preset == "Robot"
    assert w.tabs.currentIndex() == before and made == ["voice"]
    assert w.tabctl.load_tab("voice") is w.voice


@pytest.mark.parametrize("presses, on, voice", [
    (("Robot", "Robot"), True, "Robot"),
    (("Robot", "Chipmunk"), True, "Chipmunk"),
    (("Chipmunk", "Robot"), True, "Robot"),
    (("Robot", "__voice__"), False, "Robot"),            # the voice changer's own key: off again
    (("Robot", "__voice__", "Chipmunk"), True, "Chipmunk"),
    (("Robot", "__stop__"), False, "Robot"),             # Stop all has the last word
    (("Robot", "__stop__", "Chipmunk"), True, "Chipmunk"),
    (("Robot", "__voicehold__", "let go"), True, "Robot"),   # held and let go: as it was
])
def test_keys_pressed_before_the_voice_tab_is_made_count_in_their_order(
        window, voice_keys, presses, on, voice):  # noqa: F811
    w, (keys, made) = window, voice_keys
    before = w.tabs.currentIndex()
    for press in presses:
        if press == "let go":
            w.hkctl.on_hotkey_released("__voicehold__")
        else:
            w.hkctl.on_hotkey(keys.get(press, press))
    _all_done(w)
    assert (w.voice.fx.btn_power.isChecked(), w.voice.fx.preset) == (on, voice)
    assert w.tabs.currentIndex() == before and made == ["voice"]


def test_hotkeys_switched_off_right_after_a_voice_key_keep_its_press(window, voice_keys):  # noqa: F811
    w, (keys, _made) = window, voice_keys
    w.hkctl.on_hotkey(keys["Robot"])
    w.hkctl.set_hotkeys_on(False, remote=True)
    _all_done(w)
    assert w.voice.fx.btn_power.isChecked() and w.voice.fx.preset == "Robot"


def test_a_voice_picked_in_the_tray_after_a_voice_key_is_the_one_that_stays(
        window, voice_keys):  # noqa: F811
    w, (keys, made) = window, voice_keys
    w.hkctl.on_hotkey(keys["Robot"])
    w._tray_pick_voice("Chipmunk")
    _all_done(w)
    assert w.voice.fx.preset == "Chipmunk" and made == ["voice"]


@pytest.mark.parametrize("key, stop", [("radio", "stop"), ("apps", "stop_all")])
def test_stop_all_also_stops_what_still_waits_for_its_tab(window, monkeypatch, key, stop):  # noqa: F811
    """A phone's station or program asked for just before Stop all doesn't start after it."""
    w, order = window, []
    if not isinstance(getattr(w, key), taboff.TabLoading):
        w.netctl._radio_follow_switch() if key == "radio" else w.tabctl._swap_tab(key)
    assert w.tabctl.when_made(key, lambda: (order.append("asked"), monkeypatch.setattr(
        getattr(w, key), stop, lambda: order.append("stopped"))))
    w.playctl.stop_all()
    _wait(lambda: w.tabctl.loaded(key) and "asked" in order, 15)
    _wait(lambda: order == ["asked", "stopped"], 2)


def test_one_waiting_call_that_fails_is_reported_and_the_rest_still_go_on(window, monkeypatch):  # noqa: F811
    w, done, told = window, [], []
    monkeypatch.setattr("sys.excepthook", lambda kind, e, tb: told.append((kind, str(e), bool(tb))))

    def fails():
        raise ValueError("no such voice")
    for call in (fails, lambda: done.append("next")):
        assert w.tabctl.when_made("voice", call)
    _all_done(w)
    assert done == ["next"] and told == [(ValueError, "no such voice", True)]


def test_first_open_makes_it_a_piece_at_a_time(window, monkeypatch):  # noqa: F811
    """A first open makes the tab over many short turns of the event loop, after its
    circle is drawn, so the circle keeps turning: in one go it held the window for
    seconds on a busy PC.
    Each turn runs pieces for about STEP_S, so on a fast PC a small tab (Pocket: about
    10 ms in all) can fit in one turn, as it should. A tiny STEP_S here makes every
    tab take many turns on any PC, so what's checked is that its making goes back to
    the event loop between turns, not how fast the PC is."""
    from soundboard.ui.window.tabs import tabcontrol

    monkeypatch.setattr(tabcontrol, "STEP_S", 0.0005)
    w = window
    for key in w.tabctl.LAZY:
        w.set_option("tabs_off", [k for k in w.cfg.tabs_off if k != key])
    for key in ("apps", "store", "pocket", "autoplay"):
        w.tabctl._swap_tab(key)
    w.netctl._radio_follow_switch()
    turns = []
    step = w.tabctl._step
    monkeypatch.setattr(w.tabctl, "_step", lambda k: (turns.append(k), step(k)))
    for key in w.tabctl.LAZY:
        turns.clear()
        loading = getattr(w, key)
        page = w.radio_page if key == "radio" else loading
        w.tabs.setCurrentWidget(page)
        assert not turns   # nothing made before the circle is drawn
        _wait(lambda k=key: not isinstance(getattr(w, k), taboff.TabLoading), 15)
        assert len(turns) > 1, key
        assert w.tabs.currentIndex() == TAB_INDEX[key] and not getattr(w, key).isHidden()


def test_every_lazy_tab_is_made_in_pieces(window):  # noqa: F811
    """Each one's own making yields many times (the Voice tab was one piece: its circle
    stood still for over half a second), and comes out as the whole tab."""
    w = window
    for key in w.tabctl.LAZY:
        making, pieces = w._new_tab(key), 0
        while True:
            try:
                next(making)
                pieces += 1
            except StopIteration as done:
                tab = done.value
                break
        assert pieces >= 5, key
        assert not hasattr(tab, "build_steps"), key
        tab.shutdown()
        tab.deleteLater()


# (Radio: its last pieces wait for the stations, the test below)
@pytest.mark.parametrize("key", [k for k in TabControl.LAZY if k != "radio"])
def test_the_window_resized_and_drawn_while_a_tab_is_made(window, key):  # noqa: F811
    """Between any two pieces the half-made tab can get a resize or be drawn. (A test a tab:
    900 resizes in one took up to 78 s on a busy PC, near the limit for a hung test.)"""
    w, widths = window, (640, 1180, 900, 1700)
    w.show()
    w.set_option("tabs_off", [k for k in w.cfg.tabs_off if k != key])
    for n, _piece in enumerate(w.tabctl._make_steps(key)):
        w.resize(widths[n % 4], 720)
        if n % 10 == 0:
            w.grab()
        QApplication.processEvents()
    assert key in w.tabctl.made


def _pieces(w, monkeypatch, key):
    """(the pieces of a `key` tab being made, the tab itself: a list, empty until begun)"""
    begun = []
    home = w._home_tab
    monkeypatch.setattr(w, "_home_tab", lambda k, tab: (home(k, tab), begun.append(tab)))
    return w._new_tab(key), begun


def test_every_lazy_tab_can_be_sized_between_its_pieces(window, monkeypatch):  # noqa: F811
    """A tab being made is hidden, so Qt keeps its resize back until something takes a
    picture of the page (the window's edge dragged: LiveResize): the half-made Store tab
    then fitted itself, and its Share button wasn't there yet."""
    w = window
    w.show()
    for key in w.tabctl.LAZY:
        making, begun = _pieces(w, monkeypatch, key)
        for n, _piece in enumerate(making):
            for tab in begun:
                tab.resize((500, 1180, 900, 1700)[n % 4], 720)
                tab.grab()   # (its resize comes now, and raises here)
        begun[0].shutdown()
        begun[0].deleteLater()


def test_the_edge_dragged_while_the_store_tab_is_made(window, monkeypatch):  # noqa: F811
    """As a user does it: at whichever piece the drag starts, nothing raises."""
    w = window
    w.show()
    at, done = 0, False
    while not done:
        making, begun = _pieces(w, monkeypatch, "store")
        done = True
        for n, _piece in enumerate(making):
            if n == at:
                done = False
                w.liveresize.drag(True)
                w.resize(900 + 10 * (at % 2), 720)   # pictures the page
                assert w.liveresize._still is not None
                w.liveresize.drag(False)
        begun[0].shutdown()
        begun[0].deleteLater()
        at += 1
    assert at > 5


def _store_look(tab):
    tab.layout().activate()
    return (tab._one_row, tab._share_words, tab.btn_share.text(), tab.bun.isHidden(),
            [chip.text() for chip in tab.sources.values()], tab.toolbar.minimumWidth())


def test_the_store_tab_sized_while_made_is_laid_out_for_its_last_size(
        window, monkeypatch):  # noqa: F811
    from soundboard.ui.kit.layout.steps import finish

    w = window
    looks = []
    for last, before in ((420, 1700), (1700, 420)):
        whole = finish(w._new_tab("store"))
        whole.resize(last, 720)
        whole.grab()
        making, begun = _pieces(w, monkeypatch, "store")
        for _piece in making:
            for tab in begun:
                for width in (before, last):
                    tab.resize(width, 720)
                    tab.grab()
        looks.append(_store_look(begun[0]))
        assert looks[-1] == _store_look(whole), last
        for tab in (whole, begun[0]):
            tab.shutdown()
            tab.deleteLater()
    assert looks[0] != looks[1]   # (narrow and wide do differ)


def test_a_switch_flipped_while_a_tab_is_made(window, caplog):  # noqa: F811
    """Offline mode switched on between any two pieces of a tab: nothing reaches a widget
    that isn't made yet, and the made tab follows it."""
    from soundboard.online.network import net

    w = window
    try:
        for key in ("voice", "store"):
            on = False
            making = w._new_tab(key)
            while True:
                try:
                    next(making)
                except StopIteration as done:
                    tab = done.value
                    break
                on = not on
                net.configure_features((), on)
                QApplication.processEvents()
            net.configure_features((), True)
            QApplication.processEvents()
            if key == "voice":
                assert tab._tabs["ai"].isHidden() != tab.ai.ready()
            assert "listener failed" not in caplog.text, key
            tab.shutdown()
            tab.deleteLater()
    finally:
        net.configure_features((), False)


def test_load_tab_mid_make_finishes_it(window):  # noqa: F811
    w = window
    w.set_option("tabs_off", [k for k in w.cfg.tabs_off if k != "apps"])
    w.tabctl._swap_tab("apps")
    w.tabs.setCurrentWidget(w.apps)
    _wait(lambda: "apps" in w.tabctl._make_start)   # begun, not done
    apps = w.tabctl.load_tab("apps")
    assert type(apps).__name__ == "AppsTab" and apps is w.apps
    assert "apps" not in w.tabctl._making and "apps" not in w.tabctl.made
    QApplication.processEvents()
    assert w.apps is apps   # the steps left over don't make a second one


def test_switched_off_while_made_drops_it(window):  # noqa: F811
    w = window
    w.set_option("tabs_off", [k for k in w.cfg.tabs_off if k != "apps"])
    w.tabctl._swap_tab("apps")
    w.tabs.setCurrentWidget(w.apps)
    _wait(lambda: "apps" in w.tabctl._make_start)
    w.tabctl.set_tab_on("apps", False)
    _wait(lambda: "apps" not in w.tabctl._making)
    assert type(w.apps) is taboff.TabOff and not w.tabctl.made


def test_load_tab_makes_it_at_once(window):  # noqa: F811
    w = window
    w.set_option("tabs_off", [k for k in w.cfg.tabs_off if k != "store"])
    w.tabctl._swap_tab("store")
    assert isinstance(w.store, taboff.TabLoading)
    store = w.tabctl.load_tab("store")
    assert store is w.store and type(store).__name__ == "StoreTab"
    assert w.tabctl.load_tab("store") is store


def test_switched_off_lazy_tab_is_the_off_stand_in(window):  # noqa: F811
    w = window
    w.tabctl.set_tab_on("apps", False)
    assert type(w.apps) is taboff.TabOff
    assert w.tabctl.load_tab("apps") is w.apps


def test_circle_shows_a_moment_even_when_the_tab_is_quick(window):  # noqa: F811
    """A tab made in a few ms still shows its circle for MIN_LOADING_S: it was up for
    a frame or none, and the tab seemed to come on with no loading screen at all."""
    from soundboard.ui.window.taboff import MIN_LOADING_S
    w = window
    w.set_option("tabs_off", [k for k in w.cfg.tabs_off if k != "store"])
    w.tabctl._swap_tab("store")
    t0 = time.monotonic()
    w.tabs.setCurrentWidget(w.store)
    _wait(lambda: not isinstance(w.store, taboff.TabLoading))
    assert time.monotonic() - t0 >= MIN_LOADING_S - 0.02


def test_radio_waits_behind_its_circle_till_ready(window, monkeypatch):  # noqa: F811
    """Radio's stations and map are fetched and drawn behind its circle (RadioTab.prepare):
    it comes on whole, not as an empty tab the map pops into seconds later."""
    from soundboard.features.radio.radiopanel import RadioTab
    from soundboard.ui.kit.layout.steps import WAITING
    w = window
    w.set_option("tabs_off", [k for k in w.cfg.tabs_off if k != "radio"])
    w.netctl._radio_follow_switch()
    ready = {"now": False}

    def prepare(self, size):
        while not ready["now"]:
            yield WAITING
    monkeypatch.setattr(RadioTab, "prepare", prepare)
    w.tabs.setCurrentWidget(w.radio_page)
    end = time.monotonic() + 1.0
    while time.monotonic() < end:   # well past MIN_LOADING_S: still the circle
        QApplication.processEvents()
        time.sleep(0.005)
    assert isinstance(w.radio, taboff.TabLoading)
    ready["now"] = True
    _wait(lambda: not isinstance(w.radio, taboff.TabLoading))
    assert w.tabs.currentWidget() is w.radio_page and not w.radio.isHidden()


def test_load_tab_while_radio_waits_puts_it_in_as_it_is(window, monkeypatch):  # noqa: F811
    """Wanted at once (a phone's ask, a link) while Radio waits on its stations: it's put
    in now, as it is, not after the wait (nor stuck in it)."""
    from soundboard.features.radio.radiopanel import RadioTab
    from soundboard.ui.kit.layout.steps import WAITING
    w = window
    w.set_option("tabs_off", [k for k in w.cfg.tabs_off if k != "radio"])
    w.netctl._radio_follow_switch()

    def prepare(self, size):
        while True:
            yield WAITING
    monkeypatch.setattr(RadioTab, "prepare", prepare)
    w.tabs.setCurrentWidget(w.radio_page)
    _wait(lambda: "radio" in w.tabctl.made)   # made, waiting
    t0 = time.monotonic()
    radio = w.tabctl.load_tab("radio")
    assert time.monotonic() - t0 < 1 and type(radio).__name__ == "RadioTab"
    assert w.radio is radio and "radio" not in w.tabctl._making


def test_tab_circle_turns_with_windows_animations_off(qapp, monkeypatch):
    """A tab's loading circle goes round although Windows' animation effects are off
    (a still one looked hung); Lite mode still stops it."""
    from soundboard.ui.kit import toast
    from soundboard.ui.kit import lite
    monkeypatch.setattr(toast, "ANIMATE", False)   # as with animation effects off
    page = taboff.TabLoading("radio")
    page.resize(200, 200)
    page.show()
    assert page.spinner._timer.isActive()
    page.hide()
    monkeypatch.setattr(lite, "on", lambda: True)
    page.show()
    assert not page.spinner._timer.isActive()
    page.close()


def test_remote_radio_and_apps_requests_make_their_tab(window):  # noqa: F811
    """A phone or Stream Deck request for the radio or the Apps tab, before either was
    opened, makes the tab as opening it would and does what it asked: it answered
    "switched off in Settings" while the tab was still its loading circle. A status read
    still makes nothing, and a radio really switched off still says so."""
    from soundboard.control.api import remote

    w = window
    for key in ("apps", "radio"):
        w.set_option("tabs_off", [k for k in w.cfg.tabs_off if k != key])
    w.tabctl._swap_tab("apps")
    w.netctl._radio_follow_switch()
    assert remote.dispatch(w, "status", {})[0] == 200
    assert isinstance(w.radio, taboff.TabLoading) and isinstance(w.apps, taboff.TabLoading)

    code, body = remote.dispatch(w, "radio_random", {})
    assert code != 409, body
    assert type(w.radio).__name__ == "RadioTab"
    code, body = remote.dispatch(w, "radio_volume", {"set": "30"})
    assert code == 200 and body["volume"] == 30

    code, body = remote.dispatch(w, "apps", {})
    assert code == 200 and isinstance(body, list)
    assert type(w.apps).__name__ == "AppsTab"

    w.tabctl.drop_idle_tabs()   # Release RAM: Radio back to its circle
    assert isinstance(w.radio, taboff.TabLoading)
    code, body = remote.dispatch(w, "setup", {"tab": "radio", "name": ""})
    assert code == 200 and body["on"]["radio"] == ""

    w.tabctl.set_tab_on("radio", False)
    assert remote.dispatch(w, "radio_random", {}) == (409, remote.RADIO_OFF)


def test_a_widget_freed_while_a_tab_is_styled(window, monkeypatch):  # noqa: F811
    """A tab is styled a widget at a time after it's made, with the app running in
    between: one of its widgets freed meanwhile is passed over, not touched (it raised
    "already deleted" and the tab never came in)."""
    w, made = window, {}
    real = w._new_tab

    def spy(key):
        tab = yield from real(key)
        made["tab"] = tab
        return tab
    monkeypatch.setattr(w, "_new_tab", spy)
    after = 0
    for _piece in w.tabctl._make_steps("apps"):
        if "tab" in made:
            after += 1
            if after == 2:   # (its widgets listed, the first one styled)
                labels = made["tab"].findChildren(QLabel)
                assert labels
                shiboken6.delete(labels[0])   # (styled last: innermost first)
    assert after > 2 and w.tabctl.made.get("apps") is made["tab"]
