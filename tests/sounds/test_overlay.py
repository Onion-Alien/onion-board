"""The in-game overlay: its key layer, pages, open/close rules and settings. Runs on
Qt's offscreen platform with a fake host, so no window appears and no global
hotkey is registered."""
import pytest

from conftest import process_events
from soundboard.control.hotkeys import winkeys
from soundboard.sounds.library import Config, SoundMeta
from soundboard.features.sounds.overlays import overlay as ovl
from soundboard.features.sounds.overlays.overlay import Overlay, OverlaySettings
from soundboard.features.sounds.overlays.overlayeditor import open_editor


class Host:
    """Stands in for MainWindow: just the calls the overlay makes."""

    def __init__(self, n=12, hotkey="`"):
        sounds = [SoundMeta(id=f"s{i}", name=f"Sound {i}", file="x.wav") for i in range(n)]
        self.cfg = Config(sounds=sounds, overlay_hotkey=hotkey)
        self.audio = {m.id: object() for m in sounds}
        self.played, self.actions, self.cues = [], [], []
        self.registered = 0
        self.hkctl = self   # the window's hotkey controller: on_hotkey, register_hotkeys
        self.playctl = self   # the window's playback controller: press, cue
        self.tabctl = self.engine = self.voice = self
        self.sending, self.voices, self.voice_tab, self.only = True, False, True, False
        self.back = ["fx"]

    def set_sending(self, on):
        self.sending = on

    def tab_on(self, _tab):
        return self.voice_tab

    def voices_on(self):
        return self.voices

    def back_keys(self):
        return self.back

    def mic_only(self):
        return self.only

    def press(self, sid):
        self.played.append(sid)

    def on_hotkey(self, action):
        self.actions.append(action)
        if action == "__mic__":
            self.cfg.mic_enabled = not self.cfg.mic_enabled
        elif action == "__voices__":
            self.voices = not self.voices

    def register_hotkeys(self):
        self.registered += 1

    def cue(self, kind):
        self.cues.append(kind)


@pytest.fixture
def make(qapp, monkeypatch):
    monkeypatch.setattr(winkeys, "exclusive_fullscreen", lambda: False)
    made = []

    def build(settings=None, **host_kw):
        ov = Overlay(Host(**host_kw), settings)
        made.append(ov)
        return ov
    yield build
    for ov in made:
        ov.shutdown()


def test_settings_round_trip_and_reject_junk():
    s = OverlaySettings.from_dict({"mode": "hold", "keys": "numpad", "scale": 500,
                                   "opacity": "lots", "position": "moon", "autohide": True,
                                   "close_after_play": 1})
    assert (s.mode, s.keys, s.scale) == ("hold", "numpad", 300)
    assert s.opacity == 85 and s.position == "top" and s.autohide == 4
    assert s.close_after_play is True                    # 1 isn't a bool: default kept
    assert OverlaySettings.from_dict(s.to_dict()) == s
    assert OverlaySettings.from_dict(None) == OverlaySettings()


def test_config_keeps_overlay_settings():
    raw = Config(overlay={"mode": "hold"}, overlay_hotkey="f9").to_raw()
    cfg = Config.from_raw(raw)
    assert cfg.overlay == {"mode": "hold"} and cfg.overlay_hotkey == "f9"


def test_every_overlay_key_parses():
    for ks in ovl.KEYSETS.values():
        for key in ks["slots"] + [ks["prev"], ks["next"], ks["stop"], ks["pause"], "esc"]:
            assert winkeys.parse(key), key


def test_keys_are_claimed_only_while_open(make):
    ov = make()
    assert ov.layer() == {}
    ov.handle(Overlay.ACTION)
    assert ov.is_open and ov.host.registered == 1
    layer = ov.layer()
    assert layer["1"] == "__ov:slot:0" and layer["9"] == "__ov:slot:8"
    assert layer["q"] == "__ov:prev" and layer["esc"] == "__ov:close"
    ov.handle(Overlay.ACTION)                           # toggle: again = close
    assert not ov.is_open and ov.layer() == {} and ov.host.registered == 2


def test_numpad_tiles_follow_the_numpad_layout(make):
    ov = make({"keys": "numpad"})
    ov.open()
    layer = ov.layer()
    assert layer["num 7"] == "__ov:slot:0"             # top-left tile
    assert layer["num 3"] == "__ov:slot:8"             # bottom-right tile
    assert "1" not in layer


def test_pick_plays_from_the_current_page_and_closes(make, qapp):
    ov = make()
    ov.open()
    ov.handle("__ov:next")
    ov.handle("__ov:slot:1")
    assert ov.host.played == ["s10"]
    assert ov.is_open                                   # closes a moment later…
    process_events(qapp, lambda: not ov.is_open, timeout=2)
    assert not ov.is_open                               # …so the pick is seen


def test_empty_tile_does_nothing(make):
    ov = make(n=3)
    ov.open()
    ov.handle("__ov:slot:5")
    assert ov.host.played == [] and ov.is_open


def test_pages_wrap_both_ways(make):
    ov = make(n=20)                                      # 3 pages
    ov.open()
    ov.flip(-1)
    assert ov.page == 2 and [m.id for m in ov.page_sounds()] == ["s18", "s19"]
    ov.flip(1)
    assert ov.page == 0


def test_stop_and_pause_go_to_the_host(make):
    ov = make()
    ov.open()
    ov.handle("__ov:stop")
    ov.handle("__ov:pause")
    assert ov.host.actions == ["__stop__", "__pause__"]


def test_foreign_actions_are_left_alone(make):
    ov = make()
    assert ov.handle("s3") is False and ov.handle("__stop__") is False
    assert ov.handle("__ov:slot:0") is True and ov.host.played == []   # closed: dropped


def test_hold_mode_closes_on_release_and_claims_modified_keys(make, monkeypatch, qapp):
    held = {"down": True}
    monkeypatch.setattr(winkeys, "is_down", lambda vk: held["down"])
    ov = make({"mode": "hold", "close_after_play": True}, hotkey="ctrl+alt+o")
    ov.open()
    layer = ov.layer()
    assert layer["1"] == layer["ctrl+alt+1"] == "__ov:slot:0"
    ov.handle(Overlay.ACTION)                           # repeat press: stays open
    ov.handle("__ov:slot:0")
    process_events(qapp, lambda: False, timeout=0.4)
    assert ov.is_open                                   # hold mode ignores close-after-play
    held["down"] = False
    process_events(qapp, lambda: not ov.is_open, timeout=2)
    assert not ov.is_open


def test_open_button_works_in_hold_mode_without_a_held_key(make, monkeypatch, qapp):
    monkeypatch.setattr(winkeys, "is_down", lambda vk: False)   # nothing is held
    ov = make({"mode": "hold", "autohide": 0}, hotkey="ctrl+alt+o")
    ov.open_by_click()
    process_events(qapp, lambda: False, timeout=0.3)
    assert ov.is_open and ov.layer()["1"] == "__ov:slot:0"   # stays up, keys claimed
    ov.handle(Overlay.ACTION)                           # the hotkey closes it, like toggle
    assert not ov.is_open
    ov.open_by_click()
    ov.open_by_click()                                  # the button again closes it
    assert not ov.is_open


def test_autohide(make, qapp):
    ov = make({"autohide": 1})
    ov.open()
    process_events(qapp, lambda: not ov.is_open, timeout=3)
    assert not ov.is_open


def test_exclusive_fullscreen_opens_blind_with_beeps(make, monkeypatch):
    monkeypatch.setattr(winkeys, "exclusive_fullscreen", lambda: True)
    ov = make(n=20)
    ov.open()
    assert ov.blind and ov.layer() and ov.window.isVisible()   # some games let it show
    ov.flip(1)
    ov.close()
    assert ov.host.cues[0] == ovl.HIDDEN_CUE and ov.host.cues[-1] == "stop"
    assert ov.host.cues[1] == (1175, 0, 1175, 0)         # two beeps: page 2


def test_window_shows_and_paints(make, qapp):
    ov = make()
    ov.open()
    w = ov.window
    assert w.isVisible()
    ov.tick({"s0": (0.5, False)})
    w.grab()                                             # runs paintEvent
    ov.apply({"scale": 140, "position": "bottom"})
    assert w.size() == w.sizeHint()
    ov.close()
    process_events(qapp, lambda: not w.isVisible(), timeout=2)
    assert not w.isVisible()


def test_ticks_repaint_only_tiles_that_moved(make, qapp, monkeypatch):
    """A tick repaints just the tiles whose bar moved a pixel; a paused sound, or a bar
    that moved less, costs nothing. The static parts are drawn once, not per frame."""
    ov = make()
    ov.open()
    w = ov.window
    ov.tick({"s0": (0.1, False), "s4": (0.5, True)})
    w.grab()                                             # draws the cached layers
    updates, rebuilt = [], []
    monkeypatch.setattr(w, "update", lambda *a: updates.append(a))
    orig = w._paint_under
    monkeypatch.setattr(w, "_paint_under", lambda *a: (rebuilt.append(1), orig(*a)))
    ov.tick({"s0": (0.1, False), "s4": (0.5, True)})   # nothing moved
    ov.tick({"s0": (0.102, False), "s4": (0.5, True)})  # well under a pixel
    assert updates == []
    ov.tick({"s0": (0.3, False), "s4": (0.5, True)})
    assert len(updates) == 1 and updates[0][0] == w._scaled(w._tile_rect(0))
    w.grab()
    assert rebuilt == []                                 # bars only: layers reused
    updates.clear()
    ov.tick({"s4": (0.5, True)})                         # s0 ended: footer says Resume
    assert updates == [()]                               # a full repaint
    w.grab()
    assert rebuilt == [1]


def test_clicks_play_tiles_and_pause_stop(make, qapp):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    ov = make({"close_after_play": False})
    ov.open()
    w = ov.window
    k = w._k()

    def at(r):
        return QPoint(round(r.center().x() * k), round(r.center().y() * k))
    QTest.mouseClick(w, Qt.LeftButton, pos=at(w._tile_rect(4)))
    btns = w._buttons()
    QTest.mouseClick(w, Qt.LeftButton, pos=at(btns["pause"]))
    QTest.mouseClick(w, Qt.LeftButton, pos=at(btns["stop"]))
    assert ov.host.played == ["s4"]
    assert ov.host.actions == ["__pause__", "__stop__"]
    ov.tick({"s4": (0.3, True)})
    assert w._all_paused()
    w.grab()                                             # paints the Resume state


def test_preview_claims_no_keys(make, qapp):
    ov = make()
    ov.preview(seconds=0.2)
    assert ov.window.isVisible() and ov.layer() == {} and ov.host.registered == 0
    process_events(qapp, lambda: not ov.window.isVisible(), timeout=2)
    assert not ov.window.isVisible()


def test_any_click_or_key_ends_the_preview(make, qapp):
    """It's only to look at: under the modal Settings a click on it dinged."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QPushButton
    ov = make()
    ov.preview(seconds=30)
    assert ov._previewing and ov.window.isVisible()
    other = QPushButton("x")
    other.show()
    QTest.mouseClick(other, Qt.LeftButton)
    process_events(qapp, lambda: not ov.window.isVisible(), timeout=2)
    assert not ov.window.isVisible() and not ov._previewing
    ov.preview(seconds=30)
    QTest.keyClick(other, Qt.Key_A)
    process_events(qapp, lambda: not ov.window.isVisible(), timeout=2)
    assert not ov.window.isVisible()
    other.close()


def test_changing_the_look_as_a_preview_ends_does_not_bring_it_back(make, qapp):
    """A slider dragged while it faded out put it back up, with nothing left to end it."""
    ov = make({"presets": [{"id": "a", "name": "A", "cols": 5, "rows": 1, "slots": []}]})
    for change in (lambda: ov.apply({**ov.s.to_dict(), "scale": 140}),
                   lambda: ov.set_preset("a")):
        ov.preview(seconds=30)
        process_events(qapp, lambda: ov.window.windowOpacity() == 1.0, timeout=2)
        ov._end_preview()
        change()
        process_events(qapp, lambda: not ov.window.isVisible(), timeout=2)
        assert not ov.window.isVisible()


def test_the_preview_button_closes_the_preview_it_opened(make, qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QPushButton
    ov, button = make(), QPushButton("Preview")
    ov.preview_button(button)
    button.show()
    for __ in range(2):
        QTest.mouseClick(button, Qt.LeftButton)
        assert ov._previewing and ov.window.isVisible()
        QTest.mousePress(button, Qt.LeftButton)
        qapp.processEvents()                             # the press ends it ...
        QTest.mouseRelease(button, Qt.LeftButton)        # ... and the click leaves it shut
        process_events(qapp, lambda: not ov.window.isVisible(), timeout=2)
        assert not ov._previewing and not ov.window.isVisible()
    button.close()


@pytest.mark.parametrize("monitor", ["game", "primary"])
def test_a_preview_shows_on_the_apps_monitor(make, monkeypatch, monitor):
    """The app on the second monitor: it came up on the main one."""
    from PySide6.QtCore import QRect
    from PySide6.QtWidgets import QPushButton

    from soundboard.ui.kit.layout import fit

    class Second:
        def geometry(self):
            return QRect(5000, 0, 1920, 1080)
        availableGeometry = geometry
    ov, button, second = make({"monitor": monitor}), QPushButton("Preview"), Second()
    monkeypatch.setattr(fit, "screen_of", lambda w: second)
    ov.preview_button(button)
    button.click()
    assert second.geometry().contains(ov.window.geometry())
    ov.apply({**ov.s.to_dict(), "scale": 140})           # and it stays there
    assert second.geometry().contains(ov.window.geometry())
    ov._end_preview()
    # the editor's Show on screen: the monitor picked for it, if one was
    placed = QPushButton("Show on screen")
    ov.preview_button(placed, in_place=True)
    placed.click()
    assert second.geometry().contains(ov.window.geometry()) == (monitor == "game")


# ---------------------------------------------------------------- wired into the app

from test_mainwindow import window  # noqa: E402,F401  (the real MainWindow fixture)


def test_main_window_hotkey_opens_overlay_and_claims_keys(window, monkeypatch):  # noqa: F811
    monkeypatch.setattr(winkeys, "exclusive_fullscreen", lambda: False)
    sent, played = [], []
    monkeypatch.setattr(window.hotkeys, "register", lambda m: sent.append(dict(m)))
    monkeypatch.setattr(window.playctl, "play", played.append)
    window.hkctl.on_hotkey("__overlay__")
    assert window.overlay.is_open and sent[-1]["1"] == "__ov:slot:0"
    assert sent[-1]["`"] == "__overlay__"
    window.hkctl.on_hotkey("__ov:slot:1")
    assert played == ["s1"]
    window.hkctl.on_hotkey("__ov:close")
    assert not window.overlay.is_open and "1" not in sent[-1]


def test_settings_overlay_tab_saves_changes(window):  # noqa: F811
    from PySide6.QtWidgets import QComboBox

    from soundboard.features.settings.settings import SettingsDialog
    d = SettingsDialog(window, "overlay")
    assert d.tabs.tabText(d.tabs.currentIndex()).endswith("Overlay")
    page = d.tabs.currentWidget()
    keys = next(cb for cb in page.findChildren(QComboBox) if cb.findData("numpad") >= 0)
    keys.setCurrentIndex(keys.findData("numpad"))
    assert window.overlay.s.keys == "numpad" and window.cfg.overlay["keys"] == "numpad"
    d.close()


def test_monitor_and_custom_spot_settings_round_trip_and_reject_junk():
    s = OverlaySettings.from_dict({"monitor": "Side@-1920,0", "position": "custom",
                                   "x": 0.25, "y": 7})
    assert (s.monitor, s.position, s.x, s.y) == ("Side@-1920,0", "custom", 0.25, 1.0)
    assert OverlaySettings.from_dict(s.to_dict()) == s
    junk = OverlaySettings.from_dict({"monitor": 3, "x": float("nan"), "y": True})
    assert (junk.monitor, junk.x, junk.y) == ("game", 0.5, 0.0)


class _Screen:
    def __init__(self, name, x, y, w, h):
        from PySide6.QtCore import QRect
        self._name, self._geo = name, QRect(x, y, w, h)

    def name(self):
        return self._name

    def geometry(self):
        return self._geo


def test_dropping_it_remembers_the_spot_and_saves(make):
    from PySide6.QtCore import QRect
    ov = make()
    saved, told = [], []
    ov.host.set_option = lambda key, value: saved.append((key, value))
    ov.listeners.append(lambda: told.append(True))
    main, side = _Screen("Main", 0, 0, 1920, 1080), _Screen("Side", 1920, 0, 1280, 1024)
    # dropped on the monitor it opened on: still follows the game, at the new spot
    ov.dropped(QRect(1520, 780, 400, 300), main, main)
    assert (ov.s.position, ov.s.x, ov.s.y, ov.s.monitor) == ("custom", 1.0, 1.0, "game")
    assert saved[-1] == ("overlay", ov.s.to_dict()) and told == [True]
    # dragged onto the other monitor: that one becomes its monitor
    ov.dropped(QRect(1920 + 440, 362, 400, 300), side, main)
    assert ov.s.monitor == "Side@1920,0" and (ov.s.x, ov.s.y) == (0.5, 0.5)
    # a picked monitor always follows the drop
    ov.dropped(QRect(0, 0, 400, 300), main, main)
    assert ov.s.monitor == "Main@0,0" and (ov.s.x, ov.s.y) == (0.0, 0.0)


def test_dragging_the_window_moves_it_and_a_click_on_a_tile_still_plays(make, qapp):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    ov = make({"close_after_play": False})
    ov.open()
    w = ov.window
    drops = []
    ov.dropped = lambda rect, sc, placed: drops.append(rect)
    start = w.pos()

    def send(kind, local, buttons):
        glob = QPointF(w.mapToGlobal(QPoint(*local)))
        btn = Qt.LeftButton
        qapp.sendEvent(w, QMouseEvent(kind, QPointF(*local), glob, btn, buttons, Qt.NoModifier))
    grip = (w.width() - 6, 6)                            # the top-right corner: empty
    send(QMouseEvent.MouseButtonPress, grip, Qt.LeftButton)
    send(QMouseEvent.MouseMove, (grip[0] - 60, grip[1] + 40), Qt.LeftButton)
    send(QMouseEvent.MouseButtonRelease, (grip[0] - 60, grip[1] + 40), Qt.NoButton)
    assert len(drops) == 1 and ov.host.played == []
    moved = w.pos() - start
    assert moved.x() <= 0 and moved.y() >= 0 and moved != QPoint(0, 0)   # clamped to screen
    # a tiny wobble is still a click, not a drag
    k = w._k()
    tile = w._tile_rect(0).center()
    at = (round(tile.x() * k), round(tile.y() * k))
    send(QMouseEvent.MouseButtonPress, at, Qt.LeftButton)
    send(QMouseEvent.MouseButtonRelease, at, Qt.NoButton)
    assert ov.host.played == ["s0"] and len(drops) == 1


def test_settings_overlay_tab_shows_a_drag(window):  # noqa: F811
    from soundboard.features.settings.settings import SettingsDialog
    d = SettingsDialog(window, "overlay")
    try:
        d.keys._ov_set("monitor", "primary")
        assert window.cfg.overlay["monitor"] == "primary"
        assert dict(ovl.POSITIONS)[window.overlay.s.position] in d.ov_place.text()
        window.overlay.s.position, window.overlay.s.monitor = "custom", "Gone@9999,0"
        for cb in window.overlay.listeners:
            cb()
        assert dict(ovl.POSITIONS)["custom"] in d.ov_place.text()
        assert "not connected" in d.ov_monitor.text()
        window.overlay.s.spot = [0, 0, 0.1, 0.1]
        d.keys._ov_changed()
        assert "Always the same spot" in d.ov_place.text()
    finally:
        d.accept()                                       # Done
    assert d.keys._ov_changed not in window.overlay.listeners


def test_sounds_are_kept_until_the_list_or_category_changes(make):
    """A paint asks for sounds() several times: it's worked out once, and again after
    a sound is added or a category is picked or edited."""
    ov = make(n=3)
    first = ov.sounds()
    assert ov.sounds() is first and len(first) == 3
    ov.host.cfg.sounds.append(ov.host.cfg.sounds[0].__class__(id="new", name="N", file="x"))
    assert len(ov.sounds()) == 4                         # a new sound shows
    ov.host.cfg.categories = ["Memes"]
    ov.host.cfg.sounds[1].tags.append("Memes")
    ov.host.cfg.category = "Memes"
    assert [m.id for m in ov.sounds()] == ["s1"]         # the category changed
    ov.host.cfg.sounds[2].tags.append("Memes")
    ov.sounds_changed()                                  # SearchControl.apply_filter
    assert [m.id for m in ov.sounds()] == ["s1", "s2"]


# ---------------------------------------------------------------- the switches
def test_switch_keys_flip_live_mic_and_voices(make, monkeypatch):
    counted = []
    monkeypatch.setattr(ovl.usage, "used", counted.append)
    ov = make()
    ov.open()
    layer = ov.layer()
    assert (layer["l"], layer["m"], layer["v"]) == ("__ov:live", "__ov:mic", "__ov:voice")
    ov.handle("__ov:live")
    assert ov.host.sending is False and ov.host.cues == ["stop"]
    ov.handle("__ov:live")
    assert ov.host.sending is True
    ov.handle("__ov:mic")
    ov.handle("__ov:voice")
    assert ov.host.actions == ["__mic__", "__voices__"]
    assert counted == ["overlay-opened", "overlay-live", "overlay-live",
                       "overlay-mic", "overlay-voice"]
    assert ov.is_open                                    # a switch doesn't close it


def test_no_voice_switch_with_the_voice_tab_off(make):
    ov = make()
    ov.host.voice_tab = False
    ov.open()
    assert "v" not in ov.layer() and "voice" not in ov.window._buttons()
    ov.handle("__ov:voice")
    assert ov.host.actions == []


def test_voice_switch_only_once_there_is_a_voice_to_turn_on(make):
    ov = make()
    ov.host.back = []
    assert "voice" not in ov.switches()
    ov.host.voices = True
    assert ov.switches()["voice"] is True


def test_switches_click_even_on_an_empty_board(make):
    ov = make(n=0)
    ov.open()
    w = ov.window
    w.resize(w.sizeHint())
    assert w._hit(w._buttons()["mic"].center()) == "mic"
    assert "pause" not in w._buttons()
    assert all(w.rect().contains(r.toAlignedRect()) for r in w._buttons().values())


def test_a_switch_flipped_elsewhere_repaints(make):
    ov = make()
    ov.open()
    w = ov.window
    w.resize(w.sizeHint())
    w.grab()
    assert w._static_key() == w._cache_key
    ov.host.cfg.mic_enabled = not ov.host.cfg.mic_enabled
    asked = []
    w.update = lambda *a: asked.append(a)
    w.set_playing({})
    assert asked


def test_long_names_show_whole_lines(qapp):
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QFontMetrics, QPainter, QPixmap
    from soundboard.features.sounds.overlays.overlaywindow import OverlayWindow
    pm = QPixmap(200, 200)
    real = QPainter(pm)
    drawn = []

    class Spy:
        font = real.font

        def drawText(self, r, _flags, text):   # noqa: N802 - Qt's name
            drawn.append((r, text))
    box = QRectF(0, 0, 100, QFontMetrics(real.font()).lineSpacing() * 2.6)
    OverlayWindow._name(Spy(), box, "\U0001f525\U0001f525 " + "a long name " * 12)
    real.end()
    assert len(drawn) == 2 and all(r.bottom() <= box.bottom() for r, _t in drawn)
    assert drawn[0][1].startswith("\U0001f525\U0001f525") and drawn[1][1].endswith("\u2026")


def test_a_switch_whose_words_do_not_fit_says_the_short_one(make):
    from PySide6.QtGui import QFont
    from PySide6.QtCore import QRectF
    ov = make()
    w = ov.window
    w.resize(w.sizeHint())
    drawn = []

    class Spy:
        def __init__(self, font):
            self.f = font

        def fontMetrics(self):   # noqa: N802 - Qt's name
            from PySide6.QtGui import QFontMetrics
            return QFontMetrics(self.f)

        def drawText(self, r, _flags, text):   # noqa: N802 - Qt's name
            drawn.append(text)

        def __getattr__(self, _name):
            return lambda *a: None
    f = QFont(w.font())
    for text in ("ab", "a very long state in some language " * 3):
        w._button(Spy(f), f, "mic", "mic", text, "M", True, "accent_text", "On")
    assert isinstance(w._buttons()["mic"], QRectF)
    assert [t for t in drawn if t != "M"] == ["ab", "On"]


def test_a_slow_windows_shell_doesnt_hold_the_overlay_up(monkeypatch):
    """Windows' shell answers the fullscreen question, and can take seconds: the overlay
    (and the whole app) froze on it. It opens without the answer, and asks once at a time."""
    import threading
    import time
    let_go, asked = threading.Event(), []

    def slow(_state):
        asked.append(1)
        let_go.wait(5)
        return 1

    class Shell:
        SHQueryUserNotificationState = staticmethod(slow)

    class Dlls:
        shell32 = Shell

    monkeypatch.setattr(winkeys.ctypes, "windll", Dlls)
    try:
        t0 = time.monotonic()
        assert winkeys.exclusive_fullscreen() is False
        assert winkeys.exclusive_fullscreen() is False
        assert time.monotonic() - t0 < 3 and asked == [1]
    finally:
        let_go.set()
        if (ask := getattr(winkeys, "_fullscreen_ask", None)) is not None:
            ask.join(5)


def test_exclusive_fullscreen_is_told_from_the_shells_answer(monkeypatch):
    def answer(hr, value):
        def ask(state):
            state._obj.value = value
            return hr
        return type("Dlls", (), {"shell32": type("S", (), {
            "SHQueryUserNotificationState": staticmethod(ask)})})

    for hr, value, want in ((0, 3, True), (0, 5, False), (1, 3, False)):
        monkeypatch.setattr(winkeys.ctypes, "windll", answer(hr, value))
        assert winkeys.exclusive_fullscreen() is want


def _red_picture(tmp_path):
    from PySide6.QtGui import QImage, QColor
    img = QImage(64, 64, QImage.Format.Format_RGB32)
    img.fill(QColor("#ff0000"))
    path = str(tmp_path / "red.png")
    assert img.save(path)
    return path


def test_a_tile_shows_its_sounds_picture_and_the_name_stays_on_it(make, tmp_path):
    ov = make()
    ov.host.cfg.sounds[0].image = _red_picture(tmp_path)
    ov.open()
    w = ov.window
    shot = w.grab().toImage()
    k = w._k() * shot.devicePixelRatio()
    with_pic, plain = w._tile_rect(0), w._tile_rect(1)
    # the bottom right of a tile: neither the key badge nor the name is there
    at = lambda r: shot.pixelColor(round((r.right() - 6) * k), round((r.bottom() - 6) * k))
    red = at(with_pic)
    assert red.red() > 40 and red.red() > 2 * red.green() and red.red() > 2 * red.blue()
    other = at(plain)
    assert not (other.red() > 2 * other.green() and other.red() > 40)   # no picture there


def test_a_picture_that_comes_in_later_is_drawn(make, tmp_path, monkeypatch):
    from soundboard.sounds.boards import thumbs
    path = _red_picture(tmp_path)
    ov = make()
    ov.host.cfg.sounds[0].image = path
    ov.open()
    w = ov.window
    is_in = [False]   # still being read
    real_ready, real_fitted = thumbs.ready, thumbs.fitted
    monkeypatch.setattr(thumbs, "ready", lambda p: is_in[0] and real_ready(p))
    monkeypatch.setattr(thumbs, "fitted", lambda *a, **kw: real_fitted(*a, **kw)
                        if is_in[0] else None)
    w.grab()
    before = w._cache_key
    is_in[0] = True   # it's in now
    thumbs.pixmap(path)
    assert w._static_key() != before   # so the cached layers are drawn again, with it


# ---------------------------------------------------------------------------- presets
def _with_presets(ov, active="a"):
    ov.s.presets = [{"id": "a", "name": "Game night", "cols": 3, "rows": 3,
                     "slots": ["s5", None, "s9", None, "s2", None, None, None, "gone"]},
                    {"id": "b", "name": "Quiet", "cols": 3, "rows": 3, "slots": [None] * 9}]
    ov.s.preset = active
    ov.sounds_changed()


def test_presets_round_trip_and_junk_is_dropped():
    s = OverlaySettings.from_dict({
        "presets": [{"id": "a", "name": " Game night ", "slots": ["s1", 5, None]},
                    {"id": "a", "name": "twin"}, {"name": "no id"}, "junk",
                    {"id": "b", "name": "x" * 99, "slots": "nope"}],
        "preset": "a"})
    assert [p["id"] for p in s.presets] == ["a", "b"]
    assert s.presets[0]["name"] == "Game night"
    assert s.presets[0]["slots"] == ["s1"] + [None] * 8
    assert s.presets[1]["slots"] == [None] * 9 and len(s.presets[1]["name"]) == 40
    assert OverlaySettings.from_dict(s.to_dict()) == s
    assert OverlaySettings.from_dict({"presets": [], "preset": "a"}).preset == ""
    assert OverlaySettings.from_dict({}).presets == []   # old settings: Follow Sounds


def test_a_preset_puts_each_sound_on_its_number(make):
    ov = make()
    _with_presets(ov)
    ids = [m and m.id for m in ov.tiles()]
    assert ids == ["s5", None, "s9", None, "s2", None, None, None, None]   # "gone": empty
    ov.apply({**ov.s.to_dict(), "keys": "numpad"})   # numpad 7 sits top left
    ids = [m and m.id for m in ov.tiles()]
    assert ids == [None, None, None, None, "s2", None, "s5", None, "s9"]
    ov.open()
    ov.handle("__ov:slot:6")                         # numpad 1
    assert ov.host.played == ["s5"]
    ov.open()
    ov.handle("__ov:slot:1")                         # an empty slot does nothing
    assert ov.host.played == ["s5"]


def test_preset_keys_q_e_and_p(make):
    ov = make()
    ov.open()
    assert "p" not in ov.layer()                     # no presets: P stays the game's
    _with_presets(ov, active="")
    ov.host.cfg.categories = ["Memes"]
    layer = ov.layer()
    assert layer["p"] == "__ov:preset" and layer["r"] == "__ov:cat"
    ov.handle("__ov:next")                           # Follow Sounds: E flips the page
    assert ov.page == 1 and ov.s.preset == ""
    ov.handle("__ov:preset")                         # P: the first preset
    assert ov.s.preset == "a" and ov.page == 0 and "r" not in ov.layer()
    for key in ("__ov:next", "__ov:prev"):           # one page: Q / E never leave it...
        ov.handle(key)
        assert ov.s.preset == "a" and ov.page == 0
    assert not {"q", "e"} & set(ov.layer())          # ...and the game keeps them
    ov.handle("__ov:preset")                         # P: the next one, then Follow Sounds
    assert ov.s.preset == "b"
    ov.handle("__ov:preset")
    assert ov.s.preset == "" and {"q", "e"} <= set(ov.layer())
    ov.handle("__ov:prev")                           # back in Follow Sounds, Q flips pages
    assert ov.s.preset == "" and ov.page == 1
    ov.handle("__ov:preset-back")                    # (the arrow by the name)
    assert ov.s.preset == "b"
    ov.apply({**ov.s.to_dict(), "keys": "numpad"})
    assert ov.layer()["num /"] == "__ov:preset"


def test_switching_preset_saves_and_tells_settings(make):
    ov = make()
    _with_presets(ov, active="")
    saved, told = [], []
    ov.host.set_option = lambda k, v: saved.append((k, v["preset"]))
    ov.listeners.append(lambda: told.append(ov.s.preset))
    ov.open()
    ov.handle("__ov:preset")
    assert saved == [("overlay", "a")] and told == ["a"]


def test_preset_switch_beeps_when_blind(make, monkeypatch):
    monkeypatch.setattr(winkeys, "exclusive_fullscreen", lambda: True)
    ov = make()
    _with_presets(ov, active="")
    ov.open()
    ov.handle("__ov:preset")                          # the first preset: 2 beeps
    assert ov.host.cues[-1] == (880, 0, 880, 0)


def test_window_draws_a_preset(make, tmp_path):
    ov = make()
    _with_presets(ov)
    ov.open()
    w = ov.window
    w.grab()
    assert "Game night" in w._static_key()
    assert w._hit(QPointF_center(w, 0)) == "slot:0" and w._hit(QPointF_center(w, 1)) is None
    ov.s.presets[0]["slots"] = [None] * 9             # an empty preset still paints
    ov.sounds_changed()
    w.update()
    w.grab()
    assert not ov.has_sounds()


def QPointF_center(w, i):
    from PySide6.QtCore import QPoint
    r = w._tile_rect(i)
    k = w._k()
    return QPoint(round(r.center().x() * k), round(r.center().y() * k))


def test_settings_presets_card_makes_fills_swaps_and_deletes(window, monkeypatch):  # noqa: F811
    from soundboard.features.settings.settings import SettingsDialog
    from soundboard.features.sounds.overlays import presetedit
    from soundboard.ui.kit import busy
    from soundboard.ui.kit.dialogs import modalframe
    monkeypatch.setattr(modalframe, "ask_text", lambda *a, **k: "Game night")
    d = SettingsDialog(window, "overlay")
    try:
        card = open_editor(window, "sounds").presets
        assert card.pick.currentData() == "" and card.grid_box.isHidden()
        card.starters.populate.setChecked(False)
        card.add()
        ov = window.overlay
        assert [p["name"] for p in ov.s.presets] == ["Game night"]
        assert ov.s.preset == ov.s.presets[0]["id"] == card.pick.currentData()
        assert window.cfg.overlay["preset"] == ov.s.preset          # saved
        sid0, sid1 = window.cfg.sounds[0].id, window.cfg.sounds[1].id
        picks = iter([(True, sid0), (True, sid1)])
        monkeypatch.setattr(presetedit, "pick_sound", lambda *a, **k: next(picks))
        card.choose(1)
        card.choose(5)
        assert ov.s.presets[0]["slots"][:5] == [sid0, None, None, None, sid1]
        assert card.slots[1].meta.id == sid0 and card.slots[2].meta is None
        card.swap(1, 5)
        assert ov.s.presets[0]["slots"][0] == sid1 and ov.s.presets[0]["slots"][4] == sid0
        card.duplicate()
        assert [p["name"] for p in ov.s.presets] == ["Game night", "Game night copy"]
        undo = []
        monkeypatch.setattr(busy, "toast", lambda *a, **k: undo.append(k["action"][1]))
        card.delete()
        assert len(ov.s.presets) == 1 and ov.s.preset == ""
        assert len(window.cfg.sounds) >= 2                       # no sound was deleted
        undo[0]()
        assert len(ov.s.presets) == 2 and ov.s.presets[1]["name"] == "Game night copy"
        ov.set_preset("")                                        # switched in a game
        assert card.pick.currentData() == ""
    finally:
        d.accept()


def test_sound_pick_ticks_one_and_clears(window):  # noqa: F811
    from soundboard.features.sounds.overlays.presetedit import SoundPick
    sounds = window.cfg.sounds[:3]
    dlg = SoundPick(window, sounds, sounds[0].id, "1")
    try:
        rows = dlg.ticks.rows()
        rows[1].setCheckState(rows[1].checkState().Checked)
        assert dlg.ticks.ids() == [rows[1].data(0x0100)]          # just the one
        dlg._clear()
        assert dlg.picked() is None
    finally:
        dlg.deleteLater()


def test_any_grid_size_lays_tiles_in_number_order(make):
    ov = make()
    _with_presets(ov)
    s = OverlaySettings.from_dict({"presets": [
        {"id": "a", "name": "x"}, {"id": "b", "name": "y", "cols": 4, "rows": 11},
        {"id": "c", "name": "z", "cols": 2, "rows": 2, "slots": ["s1"] * 130}]})
    assert [(p["cols"], p["rows"]) for p in s.presets] == [(3, 3), (4, 3), (2, 2)]
    assert len(s.presets[1]["slots"]) == 12 and len(s.presets[2]["slots"]) == 100  # kept
    ov.s.presets[0].update(cols=9, rows=1)                    # one row of nine
    ov.apply({**ov.s.to_dict(), "keys": "numpad"})
    ov.open()
    w = ov.window
    assert len({w._tile_rect(i).top() for i in range(9)}) == 1
    assert [w._tile_rect(i).left() for i in range(9)] == sorted(w._tile_rect(i).left()
                                                                 for i in range(9))
    assert ov.layer()["num 1"] == "__ov:slot:0"               # numpad 1: the first tile
    ov.handle("__ov:slot:0")
    assert ov.host.played == ["s5"]
    hint = w.sizeHint()
    assert hint.width() > 2.5 * hint.height()
    for i in range(9):                                        # square tiles
        r = w._tile_rect(i)
        assert r.width() == r.height()


def test_a_big_grid_has_click_only_tiles_past_nine(make):
    ov = make()
    _with_presets(ov)
    p = ov.s.presets[0]
    p.update(cols=4, rows=4, slots=p["slots"] + [None] * 6 + ["s11"])
    ov.apply(ov.s.to_dict())
    ov.open()
    assert len(ov.tiles()) == 16 and ov.tiles()[15].id == "s11"
    assert ov.tile_key(8) == "9" and ov.tile_key(9) is None
    assert "__ov:slot:9" not in ov.layer().values()
    ov.click("slot:15")
    assert ov.host.played == ["s11"]


def test_switching_grid_sizes_resizes_and_fits_the_screen(make):
    ov = make()
    _with_presets(ov, active="")
    ov.s.presets[0].update(cols=10, rows=10, slots=[None] * 100)
    ov.apply({**ov.s.to_dict(), "scale": 300})
    ov.open()
    w = ov.window
    grid = w.size()
    ov.set_preset("a")
    room = w._placed_on.availableGeometry()
    assert w.size() != grid and w.size() == w.sizeHint()
    assert w.width() <= room.width() and w.height() <= room.height()   # shrunk to fit


def test_overlay_can_follow_the_mouse(make, monkeypatch):
    from PySide6.QtCore import QPoint, QRect, QSize
    from soundboard.features.sounds.overlays import overlaysettings as ovs
    s = OverlaySettings.from_dict({"monitor": "cursor", "position": "cursor"})
    assert (s.monitor, s.position) == ("cursor", "cursor")
    geo = QRect(0, 0, 1920, 1080)
    at = ovs.place(geo, QSize(400, 300), s, 20, QPoint(1000, 500))
    assert (at.x(), at.y()) == (800, 350)                     # centred on the mouse
    at = ovs.place(geo, QSize(400, 300), s, 20, QPoint(1910, 5))
    assert (at.x(), at.y()) == (1500, 20)                     # kept on the screen
    assert "cursor" in dict(ovs.monitor_choices([], None))


def test_settings_grid_size_choice(window, monkeypatch):  # noqa: F811
    from soundboard.features.settings.settings import SettingsDialog
    from soundboard.ui.kit.dialogs import modalframe
    monkeypatch.setattr(modalframe, "ask_text", lambda *a, **k: "Big one")
    d = SettingsDialog(window, "overlay")
    try:
        card = d.ov_presets
        card.starters.populate.setChecked(False)
        card.add()
        ov = window.overlay
        assert ov.grid() == (3, 3) and len(card.slots) == 9
        card.set_slot(9, window.cfg.sounds[0].id)
        card.cols.setValue(5)
        card.rows.setValue(2)
        assert ov.grid() == (5, 2) and len(card.slots) == 10
        assert window.cfg.overlay["presets"][0]["cols"] == 5                # saved
        assert card.slots[10].key == "" and card.slots[9].key == "9"
        b = card.slots[1]
        assert b.width() == b.height()                                    # square
        card.rows.setValue(1)                                             # 5 x 1
        assert len(card.slots) == 5
        card.rows.setValue(2)                                             # slot 9 is back
        assert ov.preset()["slots"][8] == window.cfg.sounds[0].id
        card.duplicate()
        assert ov.grid() == (5, 2)
    finally:
        d.accept()


def test_preset_size_override_switch_and_reset(make):
    from soundboard.features.sounds.overlays.presetedit import PresetsCard
    ov = make()
    _with_presets(ov)
    ov.s.presets[1]["scale"] = 999
    ov.apply({**ov.s.to_dict(), "scale": 90})
    card = PresetsCard(ov, ov.apply)
    card.appearance.click()
    card.looks.sliders["scale"].setValue(60)
    assert ov.scale() == 60
    ov.open()
    small = ov.window.size()
    ov.set_preset("b")
    assert ov.scale() == 90 and ov.window.width() > small.width()
    ov.set_preset("a")
    assert ov.window.size() == small
    card.duplicate()
    assert ov.scale() == 60
    card.looks.resets["scale"].click()
    assert ov.scale() == 90 and ov.s.presets[0]["scale"] == 60
    card.deleteLater()


def test_bulk_fill_in_selection_order_and_undo_keeps_later_edits(make, monkeypatch):
    from PySide6.QtCore import Qt
    from soundboard.features.sounds.overlays import presetedit
    ov = make()
    _with_presets(ov)
    card = presetedit.PresetsCard(ov, ov.apply)
    card.set_grid(2, 2)

    def choose(dlg):
        assert dlg.limit == 2 and not dlg.add.isEnabled()
        rows = dlg.ticks.rows()
        for i in (4, 3, 1):
            rows[i].setCheckState(Qt.CheckState.Checked)
        assert not dlg.add.isEnabled()
        rows[3].setCheckState(Qt.CheckState.Unchecked)
        assert dlg.add.isEnabled()
        return dlg.DialogCode.Accepted

    monkeypatch.setattr(presetedit.FillSlots, "exec", choose)
    card.fill.click()
    assert ov.preset()["slots"][:5] == ["s5", "s4", "s9", "s1", "s2"]
    assert not card.fill.isEnabled()
    undo = []
    monkeypatch.setattr(presetedit.busy, "toast", lambda *a, **kw: undo.append(kw["action"][1]))
    card.delete()
    ov.set_preset("b")
    card.refresh()
    card.set_slot(1, "s3")
    undo[0]()
    assert ov.s.presets[1]["slots"][0] == "s3"
    assert ov.s.preset == "a"
    card.deleteLater()


def test_big_preset_fits_a_short_logical_screen(make, monkeypatch):
    from types import SimpleNamespace
    from PySide6.QtCore import QRect
    ov = make()
    _with_presets(ov)
    ov.s.presets[0].update(cols=10, rows=10, slots=[None] * 100, scale=300)
    room = QRect(0, 0, 960, 540)
    sc = SimpleNamespace(geometry=lambda: room, availableGeometry=lambda: room)
    monkeypatch.setattr(ov.window, "_screen", lambda: sc)
    ov.window._place(None)
    assert room.contains(ov.window.geometry())


# ---------------------------------------------------------------- its look, and switching
def test_colours_and_opacity_round_trip_and_junk_is_dropped():
    s = OverlaySettings.from_dict({
        "bg": "#AABBCC", "tile": "red",
        "presets": [{"id": "a", "name": "A", "bg": "#112233", "tile": 5, "opacity": 10},
                    {"id": "b", "name": "B", "bg": "nope", "opacity": 50}]})
    assert (s.bg, s.tile) == ("#aabbcc", "")
    assert s.presets[0]["bg"] == "#112233"
    assert not {"tile", "opacity"} & set(s.presets[0]) and "bg" not in s.presets[1]
    assert s.presets[1]["opacity"] == 50
    assert OverlaySettings.from_dict(s.to_dict()) == s


def test_a_presets_own_look_wins_and_the_words_read_on_any_colour(make):
    from soundboard.features.sounds.overlays.overlaylook import look
    from soundboard.ui.kit.appearance import theme
    ov = make({"bg": "#ffffff", "opacity": 70})
    _with_presets(ov)
    ov.s.presets[0].update(bg="#102040", tile="#ffb020", opacity=40)
    assert ov.colours() == ("#102040", "#ffb020") and ov.opacity() == 40
    ov.open()
    ov.window.grab()
    key = ov.window._static_key()
    ov.set_preset("b")
    assert ov.colours() == ("#ffffff", "") and ov.opacity() == 70
    assert ov.window._static_key() != key
    for c in ("#000000", "#ffffff", "#ff0000", "#777777", "#13ce66", "#7c5cff", "#808000"):
        ov.s.bg = ov.s.tile = c
        L = look(ov)
        for part in ("panel", "tile"):
            for ink in ("text", "muted"):
                assert theme._contrast(L[f"{part}_{ink}"], L[part]) >= 4.5, (c, part, ink)
    ov.s.bg = ov.s.tile = ""
    assert look(ov)["panel"] == theme.T["bg"]


def test_the_arrows_by_the_name_switch_presets(make):
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtTest import QTest
    ov = make()
    assert ov.window._switcher() == {}          # no presets: nothing to switch
    _with_presets(ov)
    ov.open()
    w = ov.window

    def click(part):
        c = w._switcher()[part].center() * w._k()
        assert w._hit(QPointF(c)) == part
        QTest.mouseClick(w, Qt.MouseButton.LeftButton, pos=c.toPoint())
        return ov.s.preset
    at = w._switcher()
    assert [click("preset"), click("preset"), click("preset")] == ["b", "", "a"]
    assert [click("preset-back"), click("preset-back")] == ["", "b"]
    assert click("preset-name") == ""
    assert w._switcher() == at                  # they stay under the mouse
    assert ov.is_open and ov.host.played == []
    w.grab()


def _in_category(ov, n, cat="Memes"):
    ov.host.cfg.categories = [cat]
    for m in ov.host.cfg.sounds[:n]:
        m.tags = [cat]


def test_add_category_grows_the_grid_skips_whats_there_and_undoes(make, monkeypatch):
    from soundboard.features.sounds.overlays import presetedit
    said = []
    monkeypatch.setattr(presetedit.busy, "toast", lambda w, text, *a, **k: said.append((text, k)))
    ov = make(n=40)
    _with_presets(ov)
    _in_category(ov, 20)
    before = dict(ov.preset())
    card = presetedit.PresetsCard(ov, ov.apply)
    menu = card.category_menu()
    assert [a.text() for a in menu.actions()] == ["All sounds  (40)", "Memes  (20)"]
    menu.actions()[1].trigger()
    p = ov.preset()
    assert (p["cols"], p["rows"]) == (5, 5)                # 20 and the deleted one's slot
    shown = p["slots"][:25]
    assert shown[0] == "s5" and shown[2] == "s9" and shown[4] == "s2"   # left where they were
    assert {f"s{i}" for i in range(20)} <= set(shown)
    assert len([s for s in shown if s]) == len({s for s in shown if s})    # none twice
    assert said[-1][0].startswith("Added 17 sounds from Memes.")
    said[-1][1]["action"][1]()
    assert ov.preset() == before
    card.add_category("Memes", "", "Memes")
    card.add_category("Memes", "", "Memes")
    assert said[-1][0] == "Everything in Memes is already in this preset."
    card.deleteLater()


def test_a_category_comes_off_again(make, monkeypatch):
    """There was no way to take one off but a sound at a time."""
    from soundboard.features.sounds.overlays import presetedit
    said, seen = [], []
    monkeypatch.setattr(presetedit.busy, "toast", lambda w, text, *a, **k: said.append((text, k)))
    monkeypatch.setattr(presetedit.usage, "used", seen.append)
    ov = make(n=40)
    _with_presets(ov)
    _in_category(ov, 20)
    card = presetedit.PresetsCard(ov, ov.apply)

    def row():
        return card.category_menu().actions()[1]
    assert row().isCheckable() and not row().isChecked()   # only some of it is on
    row().trigger()
    assert row().isChecked() and not card.category_menu().actions()[0].isChecked()
    ov.apply({**ov.s.to_dict(), "presets": [
        {**p, "slots": [*p["slots"], "s1", "s30"]} for p in ov.s.presets]})   # past the grid
    before = dict(ov.preset())
    row().trigger()
    p = ov.preset()
    its = {f"s{i}" for i in range(20)}
    assert not its & set(p["slots"]) and "s30" in p["slots"]    # the others stay
    assert (p["cols"], p["rows"]) == (before["cols"], before["rows"])
    assert said[-1][0] == "Took 20 sounds out of Memes" and not row().isChecked()
    assert seen == ["overlay-preset-category", "overlay-preset-category-off"]
    said[-1][1]["action"][1]()
    assert ov.preset() == before and row().isChecked()
    card.deleteLater()


def test_a_category_too_big_to_fit_comes_off_too(make, monkeypatch):
    from soundboard.features.sounds.overlays import presetedit
    monkeypatch.setattr(presetedit.busy, "toast", lambda *a, **k: None)
    ov = make(n=130)
    _with_presets(ov, active="b")
    card = presetedit.PresetsCard(ov, ov.apply)
    card.add_category("", "", "All sounds")
    every = card.category_menu().actions()[0]
    assert every.isChecked()
    every.trigger()
    assert not any(ov.preset()["slots"])
    card.deleteLater()


def test_add_category_stops_at_the_biggest_grid(make, monkeypatch):
    from soundboard.features.sounds.overlays import presetedit
    said = []
    monkeypatch.setattr(presetedit.busy, "toast", lambda w, text, *a, **k: said.append(text))
    ov = make(n=130)
    _with_presets(ov, active="b")
    card = presetedit.PresetsCard(ov, ov.apply)
    card.add_category("", "", "All sounds")
    p = ov.preset()
    assert (p["cols"], p["rows"]) == (10, 10)
    assert p["slots"] == [f"s{i}" for i in range(100)]
    assert "30 didn't fit" in said[-1]
    card.deleteLater()


def test_colour_menu_sets_the_preset_or_the_whole_overlay(make):
    from soundboard.features.sounds.overlays.presetedit import PresetsCard
    ov = make()
    _with_presets(ov)
    card = PresetsCard(ov, ov.apply)

    def pick(key, text):
        next(a for a in card.looks.colour_menu(key).actions() if a.text() == text).trigger()
    pick("bg", "Black")
    pick("tile", "Purple")
    assert ov.colours() == ("#000000", "#7c5cff") and ov.s.bg == ""
    pick("bg", "Default")
    assert "bg" not in ov.preset()
    card.pick.setCurrentIndex(0)                 # Follow Sounds: the whole overlay's
    pick("bg", "White")
    assert ov.s.bg == "#ffffff" and ov.colours() == ("#ffffff", "")
    ov.set_preset("b")
    assert ov.colours()[0] == "#ffffff"          # and presets without one of their own
    card.deleteLater()


def test_controls_hold_their_words_and_never_move(window):  # noqa: F811
    """Changing the active preset or its appearance keeps the controls in place."""
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QPushButton
    preset = {"id": "a", "name": "A", "cols": 4, "rows": 4, "slots": [None] * 16}
    window.cfg.overlay = {"presets": [preset, {**preset, "id": "b", "name": "B" * 40}],
                          "preset": "a"}       # as saved by the last run
    window.overlay.apply(window.cfg.overlay)
    window.resize(1000, 760)
    window.show()
    open_editor(window, "sounds")
    QTest.qWait(100)
    from soundboard.features.sounds.overlays.presetedit import PresetsCard, SlotButton
    card = window.findChild(PresetsCard)
    card.appearance.click()

    def places():
        QTest.qWait(20)
        return {id(w): (w.mapTo(card, QPoint(0, 0)).toTuple(), w.size().toTuple())
                for w in (card.pick, card.new, card.shape, card.cols, card.rows,
                          *card.looks.sliders.values(), *card.looks.values.values(),
                          *card.looks.colours.values(),
                          card.fill, card.whole,
                          card.detail, card.slots[1], card.slots[16])}
    at = places()
    for value in card.looks.values.values():
        assert value.width() >= value.fontMetrics().horizontalAdvance("300%")
    for b in card.findChildren(QPushButton):
        if b.isVisible() and b.text() and not isinstance(b, SlotButton):
            assert b.width() >= b.sizeHint().width(), b.text()
    card.set_look("scale", 60)
    card.set_look("opacity", 100)
    card.set_look("bg", "#ffffff")
    assert places() == at
    card.describe(card.slots[1])
    assert places() == at
    card.set_slot(1, window.cfg.sounds[0].id)
    assert places() == at
    window.overlay.set_preset("b")
    assert places() == at


def test_sounds_tab_icon_opens_the_overlay_and_switches_presets(window, monkeypatch):  # noqa: F811
    from PySide6.QtTest import QTest
    ov = window.overlay
    _with_presets(ov, active="")
    window.tabs.setCurrentWidget(window.sounds_page)
    window.show()
    QTest.qWait(50)
    btn, menu = window.btn_overlay, window._overlay_menu
    assert btn.isVisible() and btn.text() == "Overlay"
    btn.click()
    try:
        texts = [a.text() for a in menu.actions() if not a.isSeparator()]
        assert texts[0].startswith("Open overlay\t")
        assert texts[1:] == ["Edit overlay", "Overlay builder", "Follow Sounds", "Game night",
                             "Quiet"]
        assert [a.text() for a in menu.actions() if a.isChecked()] == ["Follow Sounds"]
    finally:
        menu.close()
    menu.actions()[5].trigger()
    assert ov.s.preset == "a" and window.cfg.overlay["preset"] == "a"
    pages = []
    monkeypatch.setattr(window.setctl, "show_settings", pages.append)
    menu.actions()[2].trigger()
    assert pages == ["overlay"]
    monkeypatch.setattr(winkeys, "exclusive_fullscreen", lambda: False)
    menu.actions()[0].trigger()
    assert ov.is_open
    ov.close()


@pytest.mark.parametrize("width", [900, 460, 360])
def test_every_control_stays_inside_the_card(make, width):
    """On a narrow window New preset ran out past the card's edge, cut off."""
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QComboBox, QPushButton
    from soundboard.features.sounds.overlays.presetedit import PresetsCard
    ov = make()
    _with_presets(ov)
    ov.s.presets[0].update(name="A very long name for a preset, longer", cols=10, rows=10,
                           slots=[None] * 100)
    card = PresetsCard(ov, ov.apply)
    card.resize(width, 900)
    card.show()
    QTest.qWait(50)
    for w in card.findChildren(QPushButton) + card.findChildren(QComboBox):
        if w.isVisible():
            left = w.mapTo(card, QPoint(0, 0)).x()
            assert left >= 0 and left + w.width() <= width, (type(w).__name__, left, w.width())
    card.deleteLater()


def test_dropping_a_tile_on_another_swaps_them(make):
    from PySide6.QtCore import QMimeData, QPointF, Qt
    from PySide6.QtGui import QDragEnterEvent, QDropEvent
    from soundboard.features.sounds.overlays.presetedit import MIME, PresetsCard
    ov = make()
    _with_presets(ov)
    card = PresetsCard(ov, ov.apply)
    mime = QMimeData()
    mime.setData(MIME, b"1")
    how = (Qt.DropAction.MoveAction, mime, Qt.MouseButton.LeftButton,
           Qt.KeyboardModifier.NoModifier)
    over = QDragEnterEvent(QPointF(5, 5).toPoint(), *how)
    card.slots[2].dragEnterEvent(over)
    assert over.isAccepted()
    card.slots[2].dropEvent(QDropEvent(QPointF(5, 5), *how))
    assert ov.preset()["slots"][:3] == [None, "s5", "s9"]
    card.deleteLater()


def test_starters_copy_visible_sounds_and_custom_can_start_blank(make, monkeypatch):
    from soundboard.features.sounds.overlays.presetedit import PresetsCard
    from soundboard.features.sounds.overlays.presetparts import GridSample
    ov = make({"keys": "numpad"})
    card = PresetsCard(ov, ov.apply)
    names = iter([None, "First", "Second", "Blank"])
    monkeypatch.setattr(card, "_name", lambda *a: next(names))
    card.starters.create_btn.click()
    assert not ov.s.presets
    card.starters.create_btn.click()
    first = ov.preset()
    assert first["slots"] == ["s6", "s7", "s8", "s3", "s4", "s5", "s0", "s1", "s2"]
    assert card.starters.isHidden()
    card.new.click()
    assert not card.starters.isHidden()
    strip = next(b for b in card.findChildren(GridSample) if b.rows == 1)
    strip.click()
    assert ov.preset() == first
    card.starters.create_btn.click()
    assert ov.grid() == (6, 1)
    assert ov.preset()["slots"][:6] == [f"s{i}" for i in range(6)]
    card.new.click()
    card.starters.custom.click()
    card.starters.cols.setValue(7)
    card.starters.rows.setValue(3)
    card.starters.populate.setChecked(False)
    card.starters.create_btn.click()
    assert ov.grid() == (7, 3) and ov.preset()["slots"] == [None] * 21
    card.set_slot(1, "s2")
    assert ov.s.presets[0] == first
    card.deleteLater()


def test_copy_sounds_tick_box_wraps_when_narrow(qapp):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from soundboard.features.sounds.overlays.presetparts import Starters
    starters = Starters(True)
    box = starters.populate
    box.setText("Kopyahin ang mga tunog sa kategoryang ito")   # Filipino, the longest
    starters.show()
    one = box.sizeHint()
    for width, wraps in ((one.width() + 20, False), (one.width() - 20, True)):
        starters.resize(width, 600)
        for _ in range(4):   # moved, then laid out
            qapp.processEvents()
        assert box.parentWidget().width() == width
        assert box.geometry().right() < width   # never past the card's edge
        assert (box.height() > one.height()) is wraps
        assert box.height() >= box.heightForWidth(box.width())
    was = box.isChecked()   # a click on the words of the second line ticks it too
    QTest.mouseClick(box, Qt.MouseButton.LeftButton, pos=QPoint(40, box.height() - 6))
    assert box.isChecked() is not was
    starters.deleteLater()


def test_pick_sounds_choice_goes_under_its_words_when_narrow(qapp):
    from PySide6.QtWidgets import QLabel
    from soundboard.features.settings.keys import _PickRows
    from soundboard.ui.kit.controls.cutcombo import CutCombo
    choice, auto = CutCombo(), CutCombo()
    choice.addItem("Number row 1–9")
    choice.setMinimumWidth(60)   # (as in Settings: it may be squeezed)
    rows = _PickRows(QLabel("Pick sounds"), choice, QLabel("Q / E"), QLabel("Hide"), auto)
    rows.show()
    beside = (choice.sizeHint().width() + 60
              + rows.words[0].fontMetrics().horizontalAdvance("Pick sounds"))
    for width, under in ((beside, False), (choice.sizeHint().width() + 10, True),
                         (beside, False)):
        rows.resize(width, 200)
        for _ in range(4):   # moved, then laid out
            qapp.processEvents()
        assert rows.under[0] is under
        assert choice.width() >= choice.sizeHint().width()   # never cut
    rows.deleteLater()


def test_overlay_shared_settings_and_preset_overrides(window):  # noqa: F811
    from soundboard.features.settings.settings import SettingsDialog
    d = SettingsDialog(window, "overlay")
    try:
        card, ov = d.ov_presets, window.overlay
        card.appearance.click()
        card.looks.sliders["opacity"].setValue(73)
        assert ov.s.opacity == 73
        card._name = lambda *args: "Solo"
        card.starters.create_btn.click()
        assert not card.looks.resets["opacity"].isEnabled()
        assert "Q / E" not in card.hint.text()
        assert d.keys.key_choice.currentText() == "Number row 1–9"
        assert d.keys.key_extras.isHidden()   # a preset has no pages or categories
        card.looks.sliders["opacity"].setValue(92)
        assert ov.s.opacity == 73 and ov.opacity() == 92
        card.pick.setCurrentIndex(0)
        assert d.keys.key_choice.currentText() == "Number row 1–9"
        assert not d.keys.key_extras.isHidden() and "Q / E flip pages" in d.keys.key_extras.text()
        assert card.looks.sliders["opacity"].value() == 73
        card.looks.sliders["opacity"].setValue(65)
        card.pick.setCurrentIndex(1)
        assert card.looks.sliders["opacity"].value() == 92
        card.looks.resets["opacity"].click()
        assert ov.opacity() == 65 and "opacity" not in window.cfg.overlay["presets"][0]
        assert d.ov_modes["toggle"].isChecked()   # tap, unless you pick the other
        d.ov_modes["hold"].click()
        assert ov.s.mode == window.cfg.overlay["mode"] == "hold"
        assert all(w.isHidden() for w in d.ov_toggle_only)
        ov.apply({**ov.s.to_dict(), "mode": "toggle"})   # changed somewhere else: it says so
        d.keys._ov_changed()
        assert d.ov_modes["toggle"].isChecked() and not d.ov_modes["hold"].isChecked()
        assert all(not w.isHidden() for w in d.ov_toggle_only)
    finally:
        d.close()


def test_switching_in_a_game_never_changes_another_preset(make, monkeypatch):
    """A rename or a colour picked in Settings stays with the preset it was for, when a key
    switched presets while its box was open."""
    from soundboard.features.sounds.overlays.presetedit import PresetsCard
    ov = make()
    _with_presets(ov)
    card = PresetsCard(ov, ov.apply)
    ids = [p["id"] for p in ov.s.presets]
    ov.set_preset(ids[0])
    black = next(a for a in card.looks.colour_menu("bg").actions() if a.text() == "Black")
    ov.set_preset(ids[1])
    black.trigger()
    assert all("bg" not in p for p in ov.s.presets)

    def name(*args):
        ov.set_preset(ids[0])
        return "Renamed"
    monkeypatch.setattr(card, "_name", name)
    card.rename()
    assert ov.s.presets[1]["name"] == "Renamed" and ov.s.preset == ids[0]
    card.deleteLater()


def test_one_change_in_settings_refreshes_the_builder_once(window, monkeypatch):  # noqa: F811
    from soundboard.features.settings.settings import SettingsDialog
    from soundboard.features.sounds.overlays.presetedit import PresetsCard
    seen = []
    real = PresetsCard.refresh
    monkeypatch.setattr(PresetsCard, "refresh", lambda c: (seen.append(1), real(c))[1])
    d = SettingsDialog(window, "overlay")
    try:
        card = d.ov_presets
        for change in (lambda: card.looks.sliders["opacity"].setValue(61),
                       lambda: card.set_look("bg", "#000000")):
            seen.clear()
            change()
            assert len(seen) == 1
        assert window.overlay.s.opacity == 61
    finally:
        d.close()


def test_reset_and_create_keep_the_keyboard_in_the_builder(window, monkeypatch):  # noqa: F811
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from soundboard.features.sounds.overlays.presetedit import PresetsCard
    window.show()
    window.setctl.open_settings("overlay")
    window.activateWindow()
    QTest.qWait(100)
    card = window.findChild(PresetsCard)
    monkeypatch.setattr(card, "_name", lambda *a: "Solo")
    card.starters.create_btn.setFocus()
    card.starters.create_btn.click()
    assert QApplication.focusWidget() is card.slots[1]
    card.appearance.click()
    card.looks.sliders["scale"].setValue(130)
    card.looks.resets["scale"].setFocus()
    card.looks.resets["scale"].click()
    assert QApplication.focusWidget() is card.looks.sliders["scale"]
    card.appearance.click()
    assert QApplication.focusWidget() is card.appearance
    card.slots[2].setFocus()
    card.new.click()
    assert QApplication.focusWidget() is card.new
    card.new.click()
    card.slots[2].setFocus()
    window.overlay.set_preset("")          # as its key in a game does
    assert QApplication.focusWidget() is card.pick


@pytest.mark.parametrize("switches", (("live", "mic"),))
def test_footer_buttons_line_up(make, switches):
    ov = make()
    b = ov.window._buttons()
    for up, low in zip(("pause", "stop"), switches):
        assert (b[up].left(), b[up].right()) == (b[low].left(), b[low].right())
