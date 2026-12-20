"""The window's background work stays cheap: polls whose answer nobody uses are
skipped or slowed down, and animations stop while nobody can see them."""
import threading
import time
import pytest

from conftest import process_events
from test_voicepanel import panel  # noqa: F401
from test_mainwindow import window  # noqa: F401 - the real window, offscreen

from soundboard.ui.kit import appstate
from soundboard.audio import appaudio
from soundboard.mic import directmic
from soundboard.ui.window import tickcontrol


def test_windows_default_output_is_only_asked_while_followed(window, monkeypatch, qapp):  # noqa: F811
    asked = []
    monkeypatch.setattr(appaudio, "default_output_name",
                        lambda: asked.append(threading.current_thread())
                        or "Speakers (Realtek Audio)")
    followed = []
    monkeypatch.setattr(window.devctl, "_follow_default_output", lambda *a: followed.append(a))

    def tick():
        window.devctl._default_tick()
        process_events(qapp, lambda: not window.devctl._default_asking, timeout=5)
    window._default_timer.stop()
    process_events(qapp, lambda: not window.devctl._default_asking, timeout=5)
    asked.clear()
    followed.clear()
    window.cfg.cable_default_ok = True   # (a PC with VB-Cable asks for that too: not here)
    window.cfg.mon_follows_default = False
    tick()
    assert not asked                                  # a device picked by hand: not used
    window.cfg.mon_follows_default = True
    window._ui_live = True
    tick()
    tick()
    assert len(asked) == 2                            # on screen: every tick
    assert threading.main_thread() not in asked       # asked on a thread, not the UI's
    assert followed == [("Speakers (Realtek Audio)",)] * 2   # the answer back on the UI's
    window._ui_live = False
    tick()
    assert len(asked) == 2                            # in the tray: every few seconds
    window.devctl._default_at -= 10
    tick()
    assert len(asked) == 3
    # one thread kept for it: a new one each tick kept the window waiting in
    # Thread.start (2.0.4's freezes at mainwindow.py:2848)
    assert len(set(asked)) == 1


def test_a_slow_default_output_answer_isnt_asked_twice(window, monkeypatch, qapp):  # noqa: F811
    go, asked = threading.Event(), []
    monkeypatch.setattr(appaudio, "default_output_name",
                        lambda: asked.append(1) or go.wait(5) and None)
    window._default_timer.stop()
    window.cfg.mon_follows_default = True
    window._ui_live = True
    window.devctl._default_tick()
    window.devctl._default_tick()                            # the first is still asking
    go.set()
    process_events(qapp, lambda: not window.devctl._default_asking, timeout=5)
    assert len(asked) == 1


def recover(w, qapp):
    """One device check, and its answer (it asks Windows on the device thread)."""
    w.devctl._recover_devices()
    process_events(qapp, lambda: not w.engine.devices.busy, timeout=5)


def test_an_unplugged_device_is_looked_for_less_often(window, monkeypatch, qapp):  # noqa: F811
    e = window.engine
    monkeypatch.setitem(e.names, "mic", "Microphone (USB Mic)")
    monkeypatch.setitem(e.errors, "mic", "device not found")
    e.mic_stream = None
    looks = []
    monkeypatch.setattr(appaudio, "endpoint_names", lambda kind: looks.append(kind) or set())
    for _ in range(10):
        recover(window, qapp)
    assert len(looks) == 4                            # a few quick looks, then it waits
    window.devctl._recover_at = 0.0
    recover(window, qapp)
    assert len(looks) == 5


def test_whos_listening_poll_slows_down_while_hidden(window, monkeypatch):  # noqa: F811
    polls = []
    monkeypatch.setattr(window.appsetctl, "_poll_voice", lambda: polls.append(1))
    window.cfg.dest = {"mode": "off", "auto": False}
    window._ui_live = True
    window.appsetctl._voice_tick()
    window.appsetctl._voice_tick()
    assert len(polls) == 2
    window._ui_live = False
    window.appsetctl._voice_tick()
    assert len(polls) == 2                            # nobody sees the hint
    window.cfg.dest = {"mode": "off", "auto": True}
    window.appsetctl._voice_tick()
    assert len(polls) == 3                            # it switches by itself: keeps up


def test_ui_tick_goes_over_only_the_pads_showing_a_sound(window, monkeypatch):  # noqa: F811
    """Nothing playing: no pad is looked at (all of them, 30 times a second, cost more
    than the rest of the tick on a big board). One that stops is cleared on the next
    tick, then left alone."""
    looked = []

    class Pads(dict):
        def get(self, sid, default=None):
            looked.append(sid)
            return super().get(sid, default)
    monkeypatch.setattr(window, "pads", Pads(window.pads))
    pad = window.pads["s0"]
    now = time.monotonic()
    window.tickctl._tick_visuals({}, now)
    assert looked == []
    window.tickctl._tick_visuals({"s0": (0.25, False)}, now)
    assert pad.progress == 0.25 and looked == ["s0"]
    window.tickctl._tick_visuals({"s0": (0.5, True)}, now)    # paused: still shown
    assert pad.progress == 0.5 and pad.paused
    looked.clear()
    window.tickctl._tick_visuals({}, now)                     # it stopped
    assert looked == ["s0"] and pad.progress is None
    looked.clear()
    window.tickctl._tick_visuals({}, now)
    assert looked == []


def test_chips_skip_the_board_scan_when_at_most_one_sound_plays(window, monkeypatch):  # noqa: F811
    scans = []

    class Pads(dict):
        def __iter__(self):
            scans.append(1)
            return super().__iter__()

    monkeypatch.setattr(window, "pads", Pads(window.pads))
    live = (0.25, False)
    for voices, chips in (({}, []), ({"preview": live}, []), ({"s1": live}, ["s1"])):
        window.playctl._update_chips(voices)
        assert list(window._chips) == chips
    assert not scans

    # Simultaneous chips keep their original pad order regardless of playback order.
    window.playctl._update_chips({"s1": live, "s0": live})
    assert list(window._chips) == ["s0", "s1"]


def test_the_ui_tick_slows_down_while_nothing_moves(window, monkeypatch, qapp):  # noqa: F811
    assert process_events(qapp, lambda: "s0" in window.audio)
    e = window.engine
    playing = {}
    monkeypatch.setattr(e, "playing", lambda: dict(playing))
    monkeypatch.setattr(appstate, "active", lambda: True)   # the app is in front
    monkeypatch.setattr(window, "isVisible", lambda: True)
    window._ui_live = True
    e.level_play = e.level_main = e.level_mic = 0.0
    window.tickctl.tick()
    assert window.timer.interval() == tickcontrol.TICK_QUIET_MS    # 10 a second, not 30
    window.playctl.play("s0")                                       # back to full pace at once
    assert window.timer.interval() == tickcontrol.TICK_MS
    playing["s0"] = (0.5, True)                             # paused: nothing moves
    e.level_play = e.level_main = 0.0
    window.tickctl._tick_busy = False
    window.tickctl.tick()
    assert window.timer.interval() == tickcontrol.TICK_QUIET_MS
    playing["s0"] = (0.5, False)
    window.tickctl.tick()
    assert window.timer.interval() == tickcontrol.TICK_MS
    playing.clear()
    e.level_main = 0.5                                      # a meter still falling
    window.tickctl.tick()
    assert window.timer.interval() == tickcontrol.TICK_MS
    for _ in range(80):                                     # ...until it shows nothing
        window.tickctl.tick()
    assert window.timer.interval() == tickcontrol.TICK_QUIET_MS


def test_unfocused_playback_keeps_visible_meters_at_full_pace(window, monkeypatch, qapp):  # noqa: F811
    from PySide6.QtCore import Qt


    monkeypatch.setattr(window, "isVisible", lambda: True)
    monkeypatch.setattr(window, "isMinimized", lambda: False)
    monkeypatch.setattr(appstate, "active", lambda: True)
    window._ui_live = True
    window.tickctl._tick_busy = True
    window.tickctl._set_tick_rate()
    assert window.timer.interval() == tickcontrol.TICK_MS

    monkeypatch.setattr(appstate, "active", lambda: False)
    qapp.applicationStateChanged.emit(Qt.ApplicationInactive)
    assert window.timer.interval() == tickcontrol.TICK_MS
    window.tickctl._tick_busy = False
    window.tickctl._wake()  # playback starts while the game already has focus
    assert window.timer.interval() == tickcontrol.TICK_MS

    window.tickctl._tick_busy = False   # behind a game, nothing moving: the background pace
    window.tickctl._set_tick_rate()
    assert window.timer.interval() == tickcontrol.TICK_IDLE_MS
    monkeypatch.setattr(appstate, "active", lambda: True)   # back in front: 10 a second
    qapp.applicationStateChanged.emit(Qt.ApplicationActive)
    assert window.timer.interval() == tickcontrol.TICK_QUIET_MS
    monkeypatch.setattr(window, "isMinimized", lambda: True)
    window.tickctl._tick_busy = True
    window.tickctl._set_tick_rate()
    assert window.timer.interval() == tickcontrol.TICK_IDLE_MS


def test_waiting_queues_do_not_keep_paused_playback_busy(window, monkeypatch):  # noqa: F811

    playing = {"s0": (0.5, True)}
    monkeypatch.setattr(window.engine, "playing", lambda: dict(playing))
    monkeypatch.setattr(window.radio, "is_active", lambda: False)
    monkeypatch.setattr(window.linkbar, "up_next", lambda: ["https://example.com/song"])
    monkeypatch.setattr(appstate, "active", lambda: True)
    window.playctl._queue[:] = ["s1"]
    window.engine.level_play = window.engine.level_main = window.engine.level_mic = 0.0
    monkeypatch.setattr(window.engine, "aux", ())
    window._ui_live = True
    window.tickctl.tick()
    assert not window.tickctl._tick_busy
    assert window.timer.interval() == tickcontrol.TICK_QUIET_MS
    assert window.playctl._queue == ["s1"]

    window._ui_live = False
    window.tickctl.tick()
    assert window.timer.interval() == tickcontrol.TICK_IDLE_MS
    playing["s0"] = (0.5, False)
    window._ui_live = True
    window.tickctl.tick()
    assert window.tickctl._tick_busy
    assert window.timer.interval() == tickcontrol.TICK_MS

    advanced = []
    monkeypatch.setattr(window.playctl, "_next_in_queue", lambda: advanced.append(True))
    monkeypatch.setattr(window.linkbar, "play_next", lambda: False)
    playing.clear()
    window.tickctl.tick()
    assert advanced == [True]
    assert not window.tickctl._tick_busy


def test_what_others_hear_shows_your_voice_before_the_mic_effect(window, monkeypatch):  # noqa: F811
    e = window.engine
    monkeypatch.setattr(window, "isVisible", lambda: True)
    monkeypatch.setattr(e, "mic_stream", object())
    e.level_main, e.level_mic = 0.0, 0.6
    window.cfg.route, e.main_direct = "mic", False   # into the mic, effect not set up:
    window.tickctl._tick_visuals({}, 0.0)                    # apps take the real mic as it is
    assert window.out_meter.level == 0.6
    e.level_main = 0.9                               # a sound playing: sent to nobody yet
    window.tickctl._tick_visuals({}, 0.0)
    assert window.out_meter.level == 0.6
    e.level_main = 0.0
    e.main_direct = True                             # in the mic: only what's sent
    window.tickctl._tick_visuals({}, 0.0)
    assert window.out_meter.level == 0.0
    window.cfg.route, e.main_direct = "cable", False
    window.tickctl._tick_visuals({}, 0.0)
    assert window.out_meter.level == 0.0


def test_unticking_others_hear_it_warns_when_the_mic_effect_isnt_on(window, monkeypatch):  # noqa: F811
    from soundboard.ui.kit.dialogs import modalframe

    attached, shown = [], []
    monkeypatch.setattr(modalframe.ModalDialog, "exec",   # closed, as with Esc
                        lambda dlg: shown.append(dlg.windowTitle()) or 0)
    monkeypatch.setattr(modalframe, "_opened", lambda dlg: None)   # (answered in exec)
    monkeypatch.setattr(window.micctl, "attach_mic", lambda *a, **k: attached.append(1))
    works = [False]
    monkeypatch.setattr(directmic, "works", lambda _s: works[0])
    window.cfg.route = "mic"
    window.routectl._warn_mute_does_nothing(True)             # ticked back on: nothing to say
    assert shown == []
    window.routectl._warn_mute_does_nothing(False)            # unticked, effect not on the mic
    assert len(shown) == 1 and attached == []        # closed: nothing set up
    works[0] = True                                  # on the mic: the box really mutes
    window.routectl._warn_mute_does_nothing(False)
    window.cfg.route, works[0] = "cable", False      # the cable: it mutes there too
    window.routectl._warn_mute_does_nothing(False)
    assert len(shown) == 1


def test_mute_warning_can_be_turned_off_for_good(window, monkeypatch):  # noqa: F811
    from PySide6.QtWidgets import QCheckBox

    from soundboard.ui.kit.dialogs import modalframe
    shown = []

    def answer(box):
        shown.append(box.windowTitle())
        box.findChild(QCheckBox).setChecked(True)   # Don't show this again
        return 0
    monkeypatch.setattr(modalframe.ModalDialog, "exec", answer)
    monkeypatch.setattr(modalframe, "_opened", lambda dlg: None)   # (answered in exec)
    monkeypatch.setattr(directmic, "works", lambda _s: False)
    window.cfg.route = "mic"
    window.routectl._warn_mute_does_nothing(False)
    assert len(shown) == 1 and window.cfg.mute_warning_off
    window.routectl._warn_mute_does_nothing(False)            # the next untick says nothing
    assert len(shown) == 1


def test_mini_mic_shows_its_state_with_an_icon(window):  # noqa: F811
    window.cfg.mic_enabled = False
    window._sync_mini_mic()
    off = window.mini_mic.icon().cacheKey()
    assert window.mini_mic.text() == "Mic muted" and window.mini_mic.accessibleName() == "My mic"
    window.cfg.mic_enabled = True
    window._sync_mini_mic()
    assert window.mini_mic.text() == "Mic on" and window.mini_mic.isChecked()
    assert window.mini_mic.icon().cacheKey() != off   # a struck-through mic only when muted


def test_say_bar_layout_settles(panel):  # noqa: F811
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtTest import QTest

    voice, _engine = panel
    voice.show()
    bar = voice.speech.say_bar
    assert bar.isVisible()
    QTest.qWait(200)

    class Counter(QObject):
        requests = 0

        def eventFilter(self, obj, event):
            if event.type() == QEvent.Type.LayoutRequest:
                self.requests += 1
            return False

    counter = Counter()
    bar.installEventFilter(counter)
    QTest.qWait(300)
    assert counter.requests == 0


def test_your_voice_alone_behind_another_program_ticks_at_the_quiet_pace(
        window, monkeypatch, qapp):  # noqa: F811
    """Talking with the board behind a game: the meters follow your voice 10 times a
    second, not 24 (each meter repaint also repaints what's under it). A sound playing
    there keeps the full pace, and back in front the voice does too."""
    from PySide6.QtCore import Qt

    e = window.engine
    playing = {}
    monkeypatch.setattr(e, "playing", lambda: dict(playing))
    monkeypatch.setattr(window.radio, "is_active", lambda: False)
    monkeypatch.setattr(e, "aux", ())
    monkeypatch.setattr(e, "mic_stream", object())
    monkeypatch.setattr(window, "isVisible", lambda: True)
    monkeypatch.setattr(window, "isMinimized", lambda: False)
    window._ui_live = True

    def tick_talking():
        e.level_play = 0.0
        e.level_mic = e.level_main = 0.1   # -20 dB: someone talking
        window.tickctl.tick()
        return window.timer.interval()

    monkeypatch.setattr(appstate, "active", lambda: True)
    assert tick_talking() == tickcontrol.TICK_MS                 # in front: smooth
    monkeypatch.setattr(appstate, "active", lambda: False)
    qapp.applicationStateChanged.emit(Qt.ApplicationInactive)
    assert window.timer.interval() == tickcontrol.TICK_QUIET_MS  # behind: at once
    assert tick_talking() == tickcontrol.TICK_QUIET_MS
    assert window.mic_meter.level == pytest.approx(0.1)          # (still followed)
    window.tickctl._wake()                                       # a sound starts there
    assert window.timer.interval() == tickcontrol.TICK_MS
    playing["s0"] = (0.5, False)
    assert tick_talking() == tickcontrol.TICK_MS                 # ...and plays: full pace
    playing.clear()
    assert tick_talking() == tickcontrol.TICK_QUIET_MS
    monkeypatch.setattr(appstate, "active", lambda: True)        # back in front
    qapp.applicationStateChanged.emit(Qt.ApplicationActive)
    assert window.timer.interval() == tickcontrol.TICK_MS


def test_a_sound_under_a_game_or_maximised_program_ticks_like_minimised(
        window, monkeypatch, qapp):  # noqa: F811
    """A sound playing with a full-screen game (or a maximised program) over the whole
    window: Qt still calls the window visible, but nobody sees its meters or pads, so the
    tick slows to the minimised pace and skips them. Once the window shows again (the
    other program goes, or the board comes to the front), the full pace is back."""
    from PySide6.QtCore import Qt

    e = window.engine
    playing = {"s0": (0.5, False)}
    monkeypatch.setattr(e, "playing", lambda: dict(playing))
    monkeypatch.setattr(window.radio, "is_active", lambda: False)
    monkeypatch.setattr(window, "isVisible", lambda: True)
    monkeypatch.setattr(window, "isMinimized", lambda: False)
    under = [False]
    monkeypatch.setattr(tickcontrol, "_covered", lambda mw: under[0])
    visuals = []
    real_visuals = window.tickctl._tick_visuals
    monkeypatch.setattr(window.tickctl, "_tick_visuals",
                        lambda *a: visuals.append(1) or real_visuals(*a))
    window._ui_live = True

    monkeypatch.setattr(appstate, "active", lambda: False)
    qapp.applicationStateChanged.emit(Qt.ApplicationInactive)
    window.tickctl.tick()
    assert window.timer.interval() == tickcontrol.TICK_MS      # beside a game: smooth
    assert visuals

    under[0] = True                                            # the game goes over it
    window.tickctl.tick()
    assert window.timer.interval() == tickcontrol.TICK_IDLE_MS
    assert not window._ui_live
    assert window.out_meter.level == 0.0                       # no level left mid-fall
    visuals.clear()
    window.tickctl.tick()
    assert not visuals                                         # nothing drawn under it

    under[0] = False                                           # the game is gone
    window.tickctl.tick()
    assert window.timer.interval() == tickcontrol.TICK_MS
    assert window._ui_live

    under[0] = True
    window.tickctl.tick()
    assert window.timer.interval() == tickcontrol.TICK_IDLE_MS
    monkeypatch.setattr(appstate, "active", lambda: True)      # the board clicked to front
    qapp.applicationStateChanged.emit(Qt.ApplicationActive)
    assert window.timer.interval() == tickcontrol.TICK_MS
    assert window._ui_live
