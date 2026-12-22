"""The in-game overlay: its key layer, pages, open/close rules and settings. Runs on
Qt's offscreen platform with a fake host, so no window appears and no global
hotkey is registered."""
import pytest

from conftest import process_events
from soundboard.control.hotkeys import winkeys
from soundboard.sounds.library import Config, SoundMeta
from soundboard.features.sounds.overlays import overlay as ovl
from soundboard.features.sounds.overlays.overlay import Overlay, OverlaySettings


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
    assert (s.mode, s.keys, s.scale) == ("hold", "numpad", 160)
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
    assert ov.blind and ov.layer() and ov._window is None   # keys yes, window no
    ov.flip(1)
    ov.close()
    assert ov.host.cues[0] == "start" and ov.host.cues[-1] == "stop"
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
        assert d.ov_monitor.findData("game") >= 0 and d.ov_monitor.findData("primary") >= 0
        d.ov_monitor.setCurrentIndex(d.ov_monitor.findData("primary"))
        assert window.overlay.s.monitor == "primary" and window.cfg.overlay["monitor"] == "primary"
        window.overlay.s.position, window.overlay.s.monitor = "custom", "Gone@9999,0"
        for cb in window.overlay.listeners:
            cb()
        assert d.ov_position.currentData() == "custom"
        assert d.ov_monitor.currentData() == "Gone@9999,0"
        assert "not connected" in d.ov_monitor.currentText()
    finally:
        d.accept()                                       # Done
    assert d.keys._ov_dragged not in window.overlay.listeners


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
