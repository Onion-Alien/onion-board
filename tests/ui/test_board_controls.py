"""Hotkeys and per-sound options other soundboards are asked for: replay the last sound,
switch category, louder / quieter, mic and voice changer keys, all hotkeys off, a set
of hotkeys per category, a sound's queue / wait / cooldown / "only others hear it",
playing a whole category and one-click pads."""
from conftest import said, unsay
from pathlib import Path

import pytest

import numpy as np
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (QApplication, QLabel, QPushButton, QStyle, QWidget,
                               QStyleOptionButton)

from soundboard.ui.kit.plaintext import plain_tip
from engine.dsp import voicefx
from engine.playback.engine import SR
from soundboard.speech.realtime.live import TTS_SID

from soundboard.ui.kit.layout import responsive
from soundboard.ui.window.appearance.fitcontrol import MINI_SIZE
from soundboard.ui.kit import toast
from soundboard.core.userdata import backup
from soundboard.win import thumbbar
from soundboard.sounds.library import Config, SoundMeta
from soundboard.ui.kit.widgets import Pad
from test_mainwindow import window as main_window  # noqa: F401  (the real MainWindow)


@pytest.fixture
def window(main_window):  # noqa: F811
    w = main_window
    for sid in ("s0", "s1"):
        w.audio[sid] = np.zeros((480, 2), np.float32)
    return w


@pytest.fixture
def calls(window, monkeypatch):
    """What reached the engine: (sid, keyword arguments) per play."""
    got = []
    monkeypatch.setattr(window.engine, "play",
                        lambda sid, data, gain, **kw: got.append((sid, kw)))
    return got


def playing(monkeypatch, w, sids):
    monkeypatch.setattr(w.engine, "playing", lambda: {s: (0.5, False) for s in sids})


def test_last_sound_hotkey_plays_it_again(window, calls):
    w = window
    w.hkctl.on_hotkey("__last__")            # nothing yet: just the fail beep
    assert calls == []
    w.playctl.play("s1")
    w.hkctl.on_hotkey("__last__")
    assert [c[0] for c in calls] == ["s1", "s1"]


def test_category_keys_cycle_through_all_and_the_categories(window):
    w = window
    w.catctl.new_category(name="Memes")
    w.catctl.new_category(name="Music")
    w.catctl.set_category("")
    w.hkctl.on_hotkey("__nextcat__")
    assert w.cfg.category == "Memes"
    w.hkctl.on_hotkey("__nextcat__")
    w.hkctl.on_hotkey("__nextcat__")
    assert w.cfg.category == ""        # wraps round to All
    w.hkctl.on_hotkey("__prevcat__")
    assert w.cfg.category == "Music"


def test_volume_keys_step_the_sounds_volume_by_ten(window):
    w = window
    w.vol_sound.spin.setValue(95)
    w.vol_mon.spin.setValue(64)
    w.hkctl.on_hotkey("__volup__")
    assert w.cfg.sound_vol == pytest.approx(1.1)
    # the headphones slider moves too, so a press shows even with nothing playing
    assert w.cfg.mon_vol == pytest.approx(0.7)
    assert w.vol_mon.slider.value() == 70
    w.vol_sound.spin.setValue(0)
    w.vol_mon.spin.setValue(0)
    w.hkctl.on_hotkey("__voldown__")
    assert w.cfg.sound_vol == 0.0
    assert w.cfg.mon_vol == 0.0


def test_mic_and_voice_changer_keys(window):
    w = window
    was = w.cfg.mic_enabled
    w.hkctl.on_hotkey("__mic__")
    assert w.cfg.mic_enabled is (not was)
    power = w.voice.fx.btn_power
    assert not power.isChecked()
    w.hkctl.on_hotkey("__voice__")
    assert power.isChecked()
    w.hkctl.on_hotkey("__voice__")
    assert not power.isChecked()
    w.hkctl.on_hotkey("__voicehold__")      # on while held, back as it was when let go
    assert power.isChecked()
    w.hkctl.on_hotkey_released("__voicehold__")
    assert not power.isChecked()
    w.hkctl.on_hotkey("__voicerandom__")       # the Random voice key: a voice, on
    first = w.voice.fx.preset
    assert power.isChecked() and first in voicefx.PRESETS
    w.hkctl.on_hotkey("__voicerandom__")
    assert power.isChecked() and w.voice.fx.preset != first


def test_all_voices_key_pauses_and_brings_back_the_same_voice(window, monkeypatch):
    """The All voices key is the Voice tab's Voices switch, from in a game."""
    w = window
    registered = []
    monkeypatch.setattr(w.hotkeys, "register", lambda m: registered.append(dict(m)))
    w.hkctl.set_global_hotkey("voices_hotkey", "f9")
    assert registered[-1]["f9"] == "__voices__"
    cues = []
    monkeypatch.setattr(w.playctl, "cue", cues.append)
    power = w.voice.fx.btn_power
    w.voice.fx.pick("Robot")
    w.hkctl.on_hotkey("__voices__")
    assert not power.isChecked() and not w.voice.bar.master.isChecked()
    w.hkctl.on_hotkey("__voices__")
    assert power.isChecked() and w.voice.fx.preset == "Robot"
    assert w.voice.bar.master.isChecked()
    assert cues == ["stop", "start"]


def test_clean_mic_key_switches_it_without_asking(window, monkeypatch):
    """Off for music played into the mic, back on after: pressed in a game, so no question."""
    from soundboard.ui.kit.dialogs import modalframe
    w, clean = window, window.clean_mic
    registered, cues, wanted = [], [], []
    monkeypatch.setattr(w.hotkeys, "register", lambda m: registered.append(dict(m)))
    monkeypatch.setattr(w.playctl, "cue", cues.append)
    monkeypatch.setattr(modalframe, "confirm", lambda *a, **k: pytest.fail("it asked"))
    monkeypatch.setattr(clean, "ok", True)   # as if RNNoise were there
    monkeypatch.setattr(clean.chain, "set_clean",
                        lambda on, strength="normal", opts=None: wanted.append(on))
    clean.set_on(True)
    w.hkctl.set_global_hotkey("clean_hotkey", "f9")
    assert registered[-1]["f9"] == "__clean__"
    w.hkctl.on_hotkey("__clean__")
    assert not clean.is_on() and w.cfg.speech["clean"]["on"] is False and wanted[-1] is False
    w.hkctl.on_hotkey("__clean__")
    assert clean.is_on() and w.cfg.speech["clean"]["on"] is True and wanted[-1] is True
    assert cues == ["stop", "start"]
    monkeypatch.setattr(clean, "ok", False)   # a copy without it: says so, changes nothing
    w.hkctl.on_hotkey("__clean__")
    assert cues[-1] == "fail" and len(wanted) >= 2 and wanted[-1] is True


def test_all_hotkeys_off_leaves_only_its_own_key(window, monkeypatch, calls):
    w = window
    registered = []
    monkeypatch.setattr(w.hotkeys, "register", lambda m: registered.append(dict(m)))
    w.meta("s0").hotkey = "f1"
    w.hkctl.set_global_hotkey("hotkeys_off_hotkey", "f12")
    assert registered[-1]["f1"] == "s0"
    w.hkctl.on_hotkey("__hotkeys__")
    assert registered[-1] == {"f12": "__hotkeys__"}
    w.hkctl.on_hotkey("s0")                 # one already queued when they went off
    assert calls == []
    w.hkctl.on_hotkey("__hotkeys__")
    assert registered[-1]["f1"] == "s0"


def test_clearing_the_hotkeys_off_key_while_off_turns_them_back_on(window, monkeypatch):
    w = window
    registered = []
    monkeypatch.setattr(w.hotkeys, "register", lambda m: registered.append(dict(m)))
    w.meta("s0").hotkey = "f1"
    w.hkctl.set_global_hotkey("hotkeys_off_hotkey", "f12")
    w.hkctl.on_hotkey("__hotkeys__")
    assert registered[-1] == {"f12": "__hotkeys__"}
    w.hkctl.set_global_hotkey("hotkeys_off_hotkey", "")   # nothing left to turn them on
    assert not w.hkctl._hotkeys_off and registered[-1]["f1"] == "s0"
    w.hkctl.set_global_hotkey("hotkeys_off_hotkey", "f12")
    w.hkctl.on_hotkey("__hotkeys__")
    w.hkctl.set_global_hotkey("pause_hotkey", "f12")      # the key went to something else
    assert not w.hkctl._hotkeys_off and registered[-1]["f1"] == "s0"
    w.cfg.hotkeys_off_hotkey = ""
    w.hkctl.toggle_hotkeys()                               # no key: they don't go off
    assert not w.hkctl._hotkeys_off


def test_a_set_of_hotkeys_per_category(window, monkeypatch, calls):
    w = window
    registered = []
    monkeypatch.setattr(w.hotkeys, "register", lambda m: registered.append(dict(m)))
    w.catctl.new_category(name="Memes")
    w.catctl.new_category(name="Music")
    a, b = w.meta("s0"), w.meta("s1")
    a.tags, b.tags = ["Memes"], ["Music"]
    w.hkctl.set_scoped_hotkeys(True)
    a.hotkey = "f1"
    w.hkctl._clear_dupe_hotkey(a)
    b.hotkey = "f1"
    w.hkctl._clear_dupe_hotkey(b)           # no category in common: both keep it
    assert a.hotkey == b.hotkey == "f1"
    w.catctl.set_category("Memes")
    assert registered[-1]["f1"] == "s0"
    w.catctl.set_category("Music")
    assert registered[-1]["f1"] == "s1"
    w.hkctl.set_scoped_hotkeys(False)       # one key, one sound again: the first keeps it
    assert (a.hotkey, b.hotkey) == ("f1", "")


def test_queue_sound_waits_for_the_one_playing(window, monkeypatch, calls):
    w = window
    w.meta("s1").mode = "queue"
    playing(monkeypatch, w, ["s0"])
    w.playctl.play("s1")
    assert calls == [] and w.playctl._queue == ["s1"]
    playing(monkeypatch, w, [])
    w.tickctl.tick()
    assert [c[0] for c in calls] == ["s1"] and calls[0][1]["mode"] == "restart"
    assert w.playctl._queue == []


def test_queue_uses_each_pads_mix_and_ignores_private_preview(window, monkeypatch):
    from test_engine import engine_with, tone
    from enginemix import block
    w = window
    e = engine_with("main", "mon")
    monkeypatch.setattr(w, "engine", e)
    e.mon_vol = 0.6
    w.cfg.level_volumes = True
    a, b = w.meta("s0"), w.meta("s1")
    a.volume, a.headphone_volume, a.level_gain = 0.0, 0.5, 0.8
    b.volume, b.headphone_volume, b.level_gain = 1.2, 0.0, 0.5
    w.audio[a.id] = w.audio[b.id] = tone(0.04)
    assert w.playctl.queue_sound(a.id)
    assert not w.playctl.queue_sound(b.id)
    assert not w.playctl.queue_sound(a.id)
    assert not block(e, "main").any()
    assert np.max(block(e, "mon")) == pytest.approx(0.12, abs=0.001)
    w.playctl.preview_pad(b.id)
    assert w.playctl._queue == [b.id, a.id]
    for lane in ("mon", "main"):
        block(e, lane, 1440)
    w.tickctl.tick()
    assert w.playctl.previewing_pad(b.id)
    assert w.playctl._queue == [a.id]
    # The headphone limiter still has the last 3 ms of A in its look-ahead.
    assert not block(e, "mon")[144:].any()
    assert np.max(block(e, "main")) == pytest.approx(0.3, abs=0.001)
    for lane in ("mon", "main"):
        block(e, lane, 1440)
    w.tickctl.tick()
    assert not w.playctl._queue and e.mon_vol == 0.6
    assert not block(e, "main").any()
    assert np.max(block(e, "mon")) == pytest.approx(0.12, abs=0.001)


def test_play_next_and_stop_everything_clears_the_queue(window, monkeypatch, calls):
    w = window
    playing(monkeypatch, w, ["s0"])
    w.playctl.queue_sound("s1")
    assert w.playctl._queue == ["s1"]
    w.playctl.stop_all()
    assert w.playctl._queue == []


def test_skip_starts_the_next_queued_sound_now(window, monkeypatch, calls):
    w = window
    stopped = []
    monkeypatch.setattr(w.engine, "stop", stopped.append)
    playing(monkeypatch, w, ["s0"])
    w.playctl.queue_sound("s1")
    w.btn_skip.click()
    assert stopped == ["s0"] and [c[0] for c in calls] == ["s1"] and w.playctl._queue == []


def test_a_web_search_play_waits_for_your_sound_instead_of_playing_over_it(
        window, monkeypatch, calls):
    """Your sound plays, then a search result's Play: it goes in Up next (it used to
    play on top of the song), and starts once yours ends. A looping background
    sound doesn't hold it up. Skip starts it at once."""
    from soundboard.features.sounds import linkbar

    w = window
    monkeypatch.setattr(linkbar.busy, "toast", lambda *a, **kw: None)
    stopped = []
    monkeypatch.setattr(w.engine, "stop", stopped.append)
    song = np.zeros((480, 2), np.int16)
    playing(monkeypatch, w, ["s0"])
    w.linkbar._play(song, 1.0, "Song", "https://example.com/a")
    assert calls == [] and w.linkbar.up_next() == ["Song"]
    w.tickctl.tick()
    assert calls == []                                 # still waits for s0
    playing(monkeypatch, w, [])
    w.tickctl.tick()
    assert [c[0] for c in calls] == ["__link__"] and w.linkbar.up_next() == []

    calls.clear()                                      # a loop is only a background
    w.meta("s1").loop = True
    playing(monkeypatch, w, ["s1"])
    w.linkbar._play(song, 1.0, "Two", "https://example.com/b")
    assert [c[0] for c in calls] == ["__link__"]

    calls.clear()                                      # Skip: the song starts now
    playing(monkeypatch, w, ["s0"])
    w.linkbar._play(song, 1.0, "Three", "https://example.com/c")
    assert calls == []
    w.btn_skip.click()
    assert stopped == ["s0"] and [c[0] for c in calls] == ["__link__"]


def test_play_next_waits_for_a_web_search_song(window, monkeypatch, calls):
    w = window
    playing(monkeypatch, w, ["__link__"])
    w.playctl.queue_sound("s1")
    assert calls == [] and w.playctl._queue == ["s1"]
    w.tickctl.tick()
    assert calls == []
    playing(monkeypatch, w, [])
    w.tickctl.tick()
    assert [c[0] for c in calls] == ["s1"]


def test_skip_stops_the_web_search_song_your_sound_waits_for(window, monkeypatch, calls):
    """Your sound waits for a web search's song: Skip starts it now and the song makes
    way (it kept playing under it)."""
    w = window
    stopped = []
    monkeypatch.setattr(w.engine, "stop", stopped.append)
    playing(monkeypatch, w, ["__link__"])
    w.playctl.queue_sound("s1")
    w.btn_skip.click()
    # (the fake engine never lets it go, so the sound starting stops it again too)
    assert stopped and set(stopped) == {"__link__"} and [c[0] for c in calls] == ["s1"]


def test_skip_with_nothing_waiting_just_stops_the_players_sound(window, monkeypatch, calls):
    w = window
    stopped = []
    monkeypatch.setattr(w.engine, "stop", stopped.append)
    playing(monkeypatch, w, ["s0"])
    w.playctl.select("s0")
    w.hkctl.on_hotkey("__skip__")
    assert stopped == ["s0"] and calls == []


def test_play_a_whole_category_one_after_another(window, monkeypatch, calls):
    w = window
    w.catctl.new_category(name="Memes")
    for sid in ("s0", "s1"):
        w.meta(sid).tags = ["Memes"]
    monkeypatch.setattr(w.engine, "stop", lambda sid: None)
    playing(monkeypatch, w, [])
    w.playctl.queue_category("Memes", shuffled=False)
    assert [c[0] for c in calls] == ["s0"] and w.playctl._queue == ["s1"]
    w.tickctl.tick()
    assert [c[0] for c in calls] == ["s0", "s1"]


def test_cooldown_ignores_spam(window, calls):
    w = window
    w.meta("s0").cooldown = 30.0
    w.playctl.play("s0")
    w.playctl.play("s0")
    assert len(calls) == 1
    w.playctl._cool.clear()
    w.playctl.play("s0")
    assert len(calls) == 2


def test_wait_before_playing_and_stop_cancels_it(window, calls, qapp):
    from conftest import process_events
    w = window
    w.meta("s0").delay = 0.05
    w.playctl.play("s0")
    assert calls == [] and "s0" in w.playctl._waiting
    process_events(qapp, lambda: calls)
    assert [c[0] for c in calls] == ["s0"]
    w.playctl.play("s0")
    w.playctl.stop_all()
    assert w.playctl._waiting == {}


def test_only_them_skips_my_headphones(window, calls):
    w = window
    w.meta("s0").only_them = True
    w.playctl.play("s0")
    w.playctl.play("s1")
    assert calls[0][1]["only"] == ("main", "obs") and calls[1][1]["only"] is None


def test_new_sound_options_survive_a_save_and_a_backup(app_dir, tmp_path):
    cfg = Config()
    src = tmp_path / "a.wav"
    import soundfile as sf
    sf.write(src, np.zeros((4800, 2), np.float32), 48000)
    m = SoundMeta(id="x", name="A", file=str(src), mode="queue", only_them=True,
                  delay=99.0, cooldown=2.5)
    cfg.sounds.append(m)
    cfg.save()
    back = Config.load().sounds[0]
    assert (back.mode, back.only_them, back.delay, back.cooldown) == ("queue", True, 10.0, 2.5)
    raw = {"sounds": [{"id": "y", "name": "B", "file": str(src), "mode": "nonsense"}]}
    assert Config.from_raw(raw).sounds[0].mode == "restart"
    assert {"only_them", "delay", "cooldown"} <= set(backup.SOUND_FIELDS)


def test_space_on_a_playing_pad_pauses_it_instead_of_restarting(window, monkeypatch):
    from PySide6.QtTest import QTest
    w = window
    played, paused = [], []
    monkeypatch.setattr(w.playctl, "play", played.append)
    state = {}
    monkeypatch.setattr(w.engine, "state", lambda sid: state.get(sid))
    monkeypatch.setattr(w.engine, "set_paused", lambda sid, p: paused.append((sid, p)))
    pad = w.pads["s0"]
    QTest.keyClick(pad, Qt.Key_Space)
    assert played == ["s0"] and paused == []        # not playing: Space plays it
    state["s0"] = (0.3, False)                      # playing
    QTest.keyClick(pad, Qt.Key_Space)
    assert played == ["s0"] and paused == [("s0", True)] and w.current == "s0"
    state["s0"] = (0.3, True)                       # paused: Space resumes it
    QTest.keyClick(pad, Qt.Key_Space)
    assert paused[-1] == ("s0", False) and played == ["s0"]


def test_one_click_plays_a_pad(window, monkeypatch):
    w = window
    played = []
    monkeypatch.setattr(w.playctl, "play", played.append)
    pad = w.pads["s0"]

    def click():
        pos = QPointF(5, 5)
        for kind in (QMouseEvent.MouseButtonPress, QMouseEvent.MouseButtonRelease):
            ev = QMouseEvent(kind, pos, pos, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
            (pad.mousePressEvent if kind == QMouseEvent.MouseButtonPress
             else pad.mouseReleaseEvent)(ev)
    try:
        click()
        assert played == ["s0"]       # the default: a click plays it (new users clicked
        w.set_single_click(False)     # a pad, nothing happened, and they left)
        pad._last_click = -1e9        # (not a double-click with the one before)
        click()
        assert played == ["s0"]       # off: a click only selects it
    finally:
        Pad.single_click = True
    assert Config().single_click   # (saved configs keep what they had)


def test_a_double_click_plays_wherever_the_two_clicks_land(window, monkeypatch):
    w = window
    played = []
    monkeypatch.setattr(w.playctl, "play", played.append)
    pad = w.pads["s0"]
    monkeypatch.setattr(Pad, "single_click", False)   # (Settings: Play pads with one click, off)

    def click(x, y):
        pos = QPointF(x, y)
        for kind in (QMouseEvent.MouseButtonPress, QMouseEvent.MouseButtonRelease):
            ev = QMouseEvent(kind, pos, pos, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
            (pad.mousePressEvent if kind == QMouseEvent.MouseButtonPress
             else pad.mouseReleaseEvent)(ev)
    click(4, 4)                                    # top left: selects it
    assert played == []
    click(pad.width() - 4, pad.height() - 4)       # then bottom right: plays it
    assert played == ["s0"]
    assert pad._press is None                      # and no drag starts from that press
    click(4, 4)                                    # a third click starts over
    assert played == ["s0"]


def test_the_queue_shows_above_the_pads_and_can_be_trimmed(window, monkeypatch, calls):
    w = window
    w._ui_live = True
    playing(monkeypatch, w, ["s0"])
    w.playctl.queue_sound("s1")
    w.playctl._update_chips({"s0": (0.5, False)})
    assert not w.playing_row.isHidden()
    w.playctl._unqueue(0)
    w.playctl._update_chips({})
    assert w.playctl._queue == [] and w.playing_row.isHidden()


def test_a_removed_sound_leaves_up_next(window, monkeypatch, calls):
    """A queued sound taken off the board leaves the queue: Up next's count and list
    never show it (as its raw id) after it's gone."""
    w = window
    w._ui_live = True
    playing(monkeypatch, w, ["s0"])
    w.playctl.queue_sound("s1")
    w.playctl.queue_sound("s0")
    w.rmctl.remove_sounds(["s1"])
    assert w.playctl._queue == ["s0"]
    assert w._up_next_chip.said == "1 waiting"
    assert [i.text for i in w.playctl._up_next_items()] == [w.meta("s0").name]


def test_a_double_click_on_a_queue_chips_x_takes_out_only_that_one(window, monkeypatch, calls):
    w = window
    w._ui_live = True
    playing(monkeypatch, w, ["s0"])
    w.playctl.queue_sound("s1")
    w.playctl.queue_sound("s0")
    w.playctl._update_chips({"s0": (0.5, False)})
    w.playctl.open_up_next()          # Up next's list
    first_x = [b for b in w._up_next_popup.findChildren(QPushButton)
               if b.toolTip() == "Take it out of the queue"][0]
    first_x.click()
    first_x.click()                   # the same ✕ again before the row is remade
    assert w.playctl._queue == ["s0"]


def test_a_double_click_on_stop_doesnt_stop_the_next_queued_sound(window, monkeypatch, calls):
    w = window
    stopped = []
    monkeypatch.setattr(w.engine, "stop", stopped.append)
    w.playctl.select("s0")
    w.playctl.stop_current()
    w.playctl.select("s1")                    # the queue's next sound took the player
    w.playctl.stop_current()                  # the double click's second press
    assert stopped == ["s0"]
    w.playctl._stopped_at = (0.0, "s0")       # a press well after: stops it
    w.playctl.stop_current()
    assert stopped == ["s0", "s1"]


def two_playing(w):
    """s0 then s1 really playing (a stand-in headphone output), their chips up."""
    w._ui_live = True
    w.engine.mon_stream = object()
    w.engine.rates["mon"] = 48000
    for sid in ("s0", "s1"):
        w.audio[sid] = np.full((48000 * 20, 2), 0.01, np.float32)
        w.meta(sid).mode = "overlap"   # layered (the default stops the other one)
    w.playctl.play("s0")
    w.playctl.play("s1")
    w.playctl._update_chips(w.engine.playing())
    assert list(w._chips) == ["s0", "s1"]


def chip_stop(w, sid):
    w._chips[sid].findChildren(QPushButton)[-1].click()
    w.playctl._update_chips(w.engine.playing())


def test_stopping_one_of_two_keeps_the_others_chip(window):
    """Two playing, ■ on the right one: the row used to hide with one sound left, so
    the left one's chip went too and it looked like both had stopped."""
    w = window
    two_playing(w)
    chip_stop(w, "s1")
    assert list(w.engine.playing()) == ["s0"]
    assert list(w._chips) == ["s0"] and not w.playing_row.isHidden()
    w.playctl._stopped_at = (0.0, "s1")       # well after the first press
    chip_stop(w, "s0")                # the last one stops: the row goes
    assert not w.engine.playing() and w.playing_row.isHidden()
    w.playctl.play("s1")                      # one sound on its own: its chip, same as always
    w.playctl._update_chips(w.engine.playing())
    assert list(w._chips) == ["s1"] and not w.playing_row.isHidden()


def test_a_chips_stop_sits_midway_between_its_name_and_its_end(window):
    """The ■ sat well right of the middle: the name's padding and a gap on its left,
    only the chip's margin on its right."""
    w = window
    two_playing(w)
    w.show()
    QApplication.processEvents()
    chip = w._chips["s0"]
    name = chip.findChild(QPushButton, "chipname")
    stop = chip.findChild(QPushButton, "chipstop")
    # 6: the name's left padding
    words_end = name.x() + 6 + name.fontMetrics().horizontalAdvance(name.text())
    left = stop.geometry().center().x() - words_end
    right = chip.width() - stop.geometry().center().x()
    assert right - 4 <= left <= right, (left, right)


def test_a_double_click_on_a_now_playing_chips_stop_stops_only_that_one(window):
    """The row is remade after a ■ and another sound's ■ can slide in under the mouse:
    the double click's second press used to stop that one too."""
    w = window
    two_playing(w)
    chip_stop(w, "s1")
    chip_stop(w, "s0")                # the second press, on the ■ now under the mouse
    assert list(w.engine.playing()) == ["s0"]


def test_the_mini_players_stop_all_says_all(window):
    assert window.mini_stop.text() == "All" and window.mini_st.text() == ""
    assert window.mini_stop.accessibleName() == "Stop all"   # a screen reader says it all


def test_the_mini_players_stop_all_is_whole_at_the_smallest_size(window):
    """At its narrowest the row squeezed "■ All" down to "■ A" (CI's fonts are wider)."""
    w = window
    w.show()
    w.resize(responsive.MIN_SIZE.width(), 600)
    QApplication.processEvents()
    assert w.fitctl.is_mini()
    assert w.mini_stop.shown().text == "All"   # whole: the ■ goes first if it must


def test_the_mini_players_full_board_button_brings_the_board_back(window):
    """Dragged under ~460 px the window turned into the mini player by itself, with
    no way back on it but dragging: its Full board button grows it back."""
    w = window
    w.show()
    w.resize(MINI_SIZE.width() - 10, 600)   # at 440 the board itself can fit
    QApplication.processEvents()
    assert w.fitctl.is_mini() and w.mini_full.isVisibleTo(w)
    assert "mini player" in w.mini_full.toolTip()
    w.mini_full.click()
    QApplication.processEvents()
    assert not w.fitctl.is_mini() and w.width() >= MINI_SIZE.width()


def test_the_strip_says_when_the_mic_is_muted(window):
    """Unticked, the bottom strip's mic group still said "My mic": it says "Mic muted"
    then, as the mini player does, and its narrow-strip icon button too."""
    w = window
    w.chk_mic.setChecked(True)
    assert w.mic_lbl.text() == "My mic"
    w.chk_mic.setChecked(False)
    assert w.mic_lbl.text() == "Mic muted" and w.mini_mic.text() == "Mic muted"
    assert w._deck_tabs[0].accessibleName() == "Mic muted"
    w.mini_mic.setChecked(True)
    assert w.mic_lbl.text() == "My mic" and w._deck_tabs[0].toolTip() == "My mic"


def test_ticking_others_hear_it_moves_nothing_in_the_rail(window, qapp):
    """Mic muted is wider than My mic: the new width threw away what had given way and fitted
    the whole window again, so a rail still compact from a smaller window opened out and
    everything in it moved. Now the words share one width, and nothing is fitted again."""
    w = window
    w.tabs.setCurrentIndex(0)   # Sounds
    w.resize(1700, 900)
    w.show()
    qapp.processEvents()
    fit = w.fitctl._fit
    step = next(i for i, s in enumerate(fit.steps) if s[2] == w.rail.compact)
    fit._apply(step, True)   # as a smaller window left it
    fit._at[step] = (w.width(), w.height(), False)
    qapp.processEvents()

    def geometry():
        qapp.processEvents()
        kids = [w.rail, *w.rail.findChildren(QWidget)]
        return ([(c.mapTo(w, QPoint(0, 0)), c.size()) for c in kids if c.isVisibleTo(w)],
                # (the title's box: its words and the volume ▾ after them, one width)
                w.mic_lbl.parentWidget().width(), w.chk_mic.mapTo(w, QPoint(0, 0)))

    assert w.chk_mic.isChecked() and w.rail._compact
    before = geometry()
    w.chk_mic.setChecked(False)   # the box, the hotkey and the remote all come through here
    assert w.mic_lbl.text() == "Mic muted" and geometry() == before
    w.chk_mic.setChecked(True)
    assert w.mic_lbl.text() == "My mic" and geometry() == before
    w.mini_mic.setChecked(False)
    assert w.mic_lbl.text() == "Mic muted" and geometry() == before
    w.mini_mic.setChecked(True)
    assert geometry() == before and w.rail._compact


class _Widths:
    """Font metrics where only the `fits` words fit: the same answer on any PC's fonts."""
    def __init__(self, room: int, fits: set[str]):
        self.room, self.fits = room, fits

    def horizontalAdvance(self, text: str) -> int:
        return self.room if text.strip() in self.fits else self.room + 1


def _rail_room(rail, button) -> int:
    return button.width() - rail._px(rail.PAIR_ICON) - rail._px(10)


def test_muted_rail_button_keeps_a_word_too_long_ones_give_way(window, monkeypatch):
    """A translation of "Muted" too wide for its half left no word on the button in
    either state: the shorter "Off" then."""
    rail = window.rail.output
    # (a PC with a virtual cable sends your plain mic while muted: "Only your mic" then)
    monkeypatch.setattr(window.routectl, "_main_name", lambda: "CABLE Input")
    window.engine.mic_enabled = False
    fits = {"On", "Muted", "Off"}
    room = _rail_room(rail, rail.mute)
    monkeypatch.setattr(rail.mute, "fontMetrics", lambda: _Widths(room, fits))
    rail._words()
    assert rail.mute.text().strip() == "On"
    window.btn_air.setChecked(False)
    assert rail.mute.text().strip() == "Muted"
    fits.discard("Muted")
    rail._words()
    assert rail.mute.text().strip() == "Off"
    window.btn_air.setChecked(True)
    assert rail.mute.text().strip() == "On"
    fits.discard("Off")     # the shortest doesn't fit: no word in either state
    rail._words()
    assert rail.mute.text() == ""


def test_muted_with_the_mic_on_the_rail_button_keeps_a_word(window, monkeypatch):
    """Muted while your mic still goes out it says so, never "Off": "Only your mic",
    then "Mic only", then "Mic"."""
    rail = window.rail.output
    window.btn_air.setChecked(False)
    window.btn_air.setProperty("voiceonly", True)   # (after: the switch resets it)
    fits = {"On", "Only your mic", "Mic only", "Mic", "Off"}
    room = _rail_room(rail, rail.mute)
    monkeypatch.setattr(rail.mute, "fontMetrics", lambda: _Widths(room, fits))
    for word in ("Only your mic", "Mic only", "Mic"):
        rail._words()
        assert rail.mute.text().strip() == word
        fits.discard(word)


def test_stop_all_too_long_for_the_rail_button_says_all(window, monkeypatch):
    """A translation of "Stop all" too wide for its half left a bare square, which
    looks like stopping one sound: the shorter "All", then "Stop"."""
    rail = window.rail.output
    fits = {"Stop all", "All", "Stop"}
    room = _rail_room(rail, rail.stop)
    monkeypatch.setattr(rail.stop, "fontMetrics", lambda: _Widths(room, fits))
    for word in ("Stop all", "All", "Stop"):
        rail._words()
        assert rail.stop.text().strip() == word   # (the space lines it up with "On")
        fits.discard(word)
    rail._words()
    assert rail.stop.text() == ""


def test_stop_all_turns_the_voice_changer_off_but_the_say_bars_stop_doesnt(window):
    w = window
    w.voice.fx.btn_power.setChecked(True)
    w.voice.speech.say_stop.click()   # the Say bar's Stop: only the typed line
    assert w.voice.fx.btn_power.isChecked()
    w.stop_btn.click()                # the side rail's Stop all: the voices go off too
    assert not w.voice.fx.btn_power.isChecked()
    w.voice.fx.btn_power.setChecked(True)
    w.thumbbar.actions[thumbbar.STOP]()   # the taskbar preview's Stop: the same Stop all
    assert not w.voice.fx.btn_power.isChecked()


def test_the_stop_all_sounds_hotkey_leaves_the_voices_radio_and_programs_on(window, monkeypatch):
    """Stop everything turns the voices off too: this key is for the sounds only. A line
    the computer voice is saying is a voice, so it's said to its end."""
    w = window
    e = w.engine
    if "mon" not in e.rates:
        e.rates["mon"] = SR
    e.mon_stream = e.mon_stream or object()
    tone = np.full((SR * 5, 2), 0.1, np.float32)
    for sid in ("s0", TTS_SID):
        assert e.play(sid, tone, 1.0, mode="overlap") is not None
    w.playctl.queue_sound("s1")
    w.voice.fx.btn_power.setChecked(True)
    off = []
    for part in (w.radio, w.apps, w.voice):
        monkeypatch.setattr(part, "stop" if part is w.radio else "stop_all",
                            lambda p=part: off.append(p))
    w._radio_paused = "a station"
    w.hkctl.on_hotkey("__stopsounds__")
    assert [v.sid for v in e.voices if not v.stopping] == [TTS_SID]
    assert w.playctl._queue == [] and off == [] and w._radio_paused == "a station"
    assert w.voice.fx.btn_power.isChecked()
    w.hkctl.on_hotkey("__stop__")     # Stop everything: all of it, as before
    assert not [v for v in e.voices if not v.stopping]
    assert off == [w.radio, w.apps, w.voice] and w._radio_paused is None


def test_the_queue_status_goes_once_the_queue_is_empty(window, monkeypatch, calls):
    w = window
    playing(monkeypatch, w, ["s0"])
    w.playctl.queue_sound("s1")
    w.playctl.queue_sound("s0")
    assert said(w).startswith("Up next: “Airhorn” (+1 more)")
    w.playctl._unqueue(0)                     # the ✕ on Airhorn's chip
    assert said(w).startswith("Up next: “Boom”")
    playing(monkeypatch, w, [])
    w.tickctl.tick()                          # the last one starts: nothing is up next
    assert w.playctl._queue == [] and not said(w).startswith("Up next")
    playing(monkeypatch, w, ["s0"])
    w.playctl.queue_sound("s1")
    w.playctl.stop_all()
    assert not said(w).startswith("Up next")


def test_up_next_is_one_chip_whose_list_reaches_every_queued_sound(window, monkeypatch):
    """13 queued: the row used to show five cut-off names and "+8 more", so the 10th
    couldn't be taken out. Now one chip names the next ones; its list has them all,
    whole names, each with its ✕, and Clear."""
    from soundboard.ui.player.upnext import UpNextChip
    from uicheck import assert_breathing_room
    w = window
    w.resize(1200, 760)
    w.show()
    playing(monkeypatch, w, ["s0"])
    w.playctl._queue = ["s1", "s0"] * 6 + ["s1"]
    w.playctl._update_chips(w.engine.playing())
    chip = w._up_next_chip
    assert isinstance(chip, UpNextChip) and chip.said == "13 waiting"
    assert chip.accessibleName() == "Up next 13 waiting"   # what it shows, not its tooltip
    QApplication.processEvents()
    assert chip.x() > w.playing_row.x() + w.playing_row.childrenRect().right()   # after it
    chip.click()
    pop = w._up_next_popup
    assert pop.isVisible() and pop.count.text() == "13"
    assert_breathing_room(pop.card)   # 14 px inside the card, 8 px before the scroll bar
    rows = [pop.rows_v.itemAt(i).widget() for i in range(pop.rows_v.count())]
    rows = [r for r in rows if r is not None]
    assert len(rows) == 13
    tenth = rows[9]
    assert tenth.findChildren(QPushButton)[0].toolTip() == plain_tip("Boom")   # whole name
    w.playctl.select("s1")
    tenth.findChildren(QPushButton)[-1].click()                    # the 10th's ✕
    assert len(w.playctl._queue) == 12 and w.playctl._queue[9] == "s1"
    assert pop.isVisible() and pop.count.text() == "12"           # refilled in place
    assert w._up_next_chip.said == "12 waiting"
    assert w._up_next_chip.accessibleName() == "Up next 12 waiting"
    pop.clear.click()                                              # Clear: all of them
    assert w.playctl._queue == [] and not pop.isVisible()
    assert w._up_next_chip.names == () and set(w.engine.playing()) == {"s0"}


def test_up_next_names_fill_the_room_their_row_gives_them(window, monkeypatch):
    """A long name is cut with "…" once, at the width its row really has: it was cut
    to a width worked out ahead, ~50 px short, a gap before its ▶."""
    from soundboard.ui.kit.plaintext import plain_tip
    from soundboard.ui.kit.controls.elide import NameButton
    w = window
    w.resize(1200, 760)
    w.show()
    playing(monkeypatch, w, ["s0"])
    w._meta["s1"].name = "Windows XP shutdown (extra crunchy ver.)"
    w.linkbar._up_next = [("Never Gonna Give You Up - Rick Astley (Official Music Video)",
                           None, 1.0, "https://example.com/v")]
    w.playctl._queue = ["s1"]
    w.playctl._update_chips(w.engine.playing())
    w._up_next_chip.click()
    QApplication.processEvents()
    for row in up_next_rows(w):
        name = row.findChild(NameButton)
        shown = name.text().replace("&&", "&")
        assert shown.endswith("…") and shown != name.full
        opt = QStyleOptionButton()
        name.initStyleOption(opt)
        room = name.style().subElementRect(QStyle.SubElement.SE_PushButtonContents,
                                           opt, name).width()
        fm = name.fontMetrics()
        assert fm.horizontalAdvance(shown) <= room
        one_more = name.full[:len(shown)] + "…"   # one letter more: wouldn't fit (no gap)
        assert fm.horizontalAdvance(one_more) > room
        assert name.toolTip() == plain_tip(name.full)   # web text: never read as markup


def test_up_next_list_shrinks_when_sounds_are_taken_out_while_open(window, monkeypatch):
    """Four waiting, three taken out with the list open: it ends as short as a list
    opened with one (the old height stayed as an empty gap over the last row)."""
    w = window
    w.resize(1200, 760)
    w.show()
    playing(monkeypatch, w, ["s0"])
    w.playctl._queue = ["s0", "s1", "s0", "s1"]
    w.playctl._update_chips(w.engine.playing())
    w._up_next_chip.click()
    QApplication.processEvents()
    pop = w._up_next_popup
    for _i in range(3):
        up_next_rows(w)[0].findChildren(QPushButton)[-1].click()
        QApplication.processEvents()
    assert pop.isVisible() and pop.count.text() == "1"
    shrunk = (pop.height(), up_next_rows(w)[0].mapTo(pop, QPoint(0, 0)).y())
    pop.close()
    w._up_next_chip.click()
    QApplication.processEvents()
    assert shrunk == (pop.height(), up_next_rows(w)[0].mapTo(pop, QPoint(0, 0)).y())


def up_next_rows(w):
    pop = w._up_next_popup
    return [r for r in (pop.rows_v.itemAt(i).widget() for i in range(pop.rows_v.count()))
            if r is not None]


def test_an_up_next_rows_play_plays_it_now_and_the_rest_keep_waiting(window, monkeypatch):
    """Ten waiting and you want the 9th now: its ▶ starts it, the others stay in order."""
    w = window
    w.resize(1200, 760)
    w.show()
    played = []
    playing(monkeypatch, w, ["s0"])
    monkeypatch.setattr(w.playctl, "play", lambda sid, now=False: played.append(sid))
    w.playctl._queue = ["s0"] * 8 + ["s1", "s0"]
    w.playctl._update_chips(w.engine.playing())
    w._up_next_chip.click()
    ninth = up_next_rows(w)[8]
    btn = [b for b in ninth.findChildren(QPushButton) if b.toolTip() == "Play it now"][0]
    btn.click()
    btn.click()                               # a double click: the list moved, nothing more
    assert played == ["s1"] and w.playctl._queue == ["s0"] * 9


def test_an_up_next_row_dragged_by_its_grip_moves_in_the_queue(window, monkeypatch):
    from PySide6.QtTest import QTest
    w = window
    w.resize(1200, 760)
    w.show()
    playing(monkeypatch, w, ["s0"])
    w.playctl._queue = ["s0", "s0", "s1"]
    w.playctl._update_chips(w.engine.playing())
    w._up_next_chip.click()
    QApplication.processEvents()
    rows = up_next_rows(w)
    grip = rows[2].findChildren(QLabel)[0]
    assert grip.toolTip() == "Drag to change the order"
    QTest.mousePress(grip, Qt.MouseButton.LeftButton, pos=QPoint(4, 4))
    top = rows[0].mapToGlobal(QPoint(4, 2))
    QTest.mouseMove(grip, grip.mapFromGlobal(top))
    w._up_next_popup._drag_move(top)   # (offscreen: a move without buttons isn't sent)
    assert up_next_rows(w)[0] is rows[2]   # it moved as the mouse went
    QTest.mouseRelease(grip, Qt.MouseButton.LeftButton, pos=grip.mapFromGlobal(top))
    assert w.playctl._queue == ["s1", "s0", "s0"]


def test_a_link_song_moves_and_plays_now_only_among_link_songs(window):
    w = window
    bar = w.linkbar
    bar._up_next = [("A", None, 1.0, "a"), ("B", None, 1.0, "b"), ("C", None, 1.0, "c")]
    assert bar.move_up_next(2, 0, ("A", "B", "C")) and bar.up_next() == ["C", "A", "B"]
    assert not bar.move_up_next(0, 2, ("A", "B", "C"))   # out of date: nothing
    assert not bar.move_up_next(0, 5) and bar.up_next() == ["C", "A", "B"]


def test_a_trigger_deleted_while_its_pad_waits_or_queues_never_starts_it(window, monkeypatch,
                                                                         calls, qapp):
    """A trigger's sound plays like its pad, with the pad's Wait first or Queue; stopping
    the trigger's tag (sound taken off it, trigger deleted) must stop those too."""
    from conftest import process_events
    from soundboard.features.triggers.triggershost import BoardHost
    w = window
    host = BoardHost(w)
    w.meta("s0").delay = 0.05
    assert host.play("s0", tag="t1/s0")
    assert "s0" in w.playctl._waiting
    host.stop_tag("t1/s0")
    assert not w.playctl._waiting
    process_events(qapp, lambda: False, 0.2)
    assert calls == []
    w.meta("s1").mode = "queue"
    playing(monkeypatch, w, ["s0"])
    w.playctl.queue_sound("s0")               # queued by hand: stays
    assert host.play("s1", tag="t2/s1")
    assert w.playctl._queue == ["s0", "s1"]
    host.stop_tag("t2/s1")
    assert w.playctl._queue == ["s0"]


def menu_pick(monkeypatch, path):
    """Make the pad menu pick the action at `path` (texts, through submenus); returns
    the top-level menu's texts as it was shown."""
    from PySide6.QtWidgets import QMenu
    from soundboard.features.sounds.library import padcontrol
    from soundboard.ui.window import mainwindow
    shown = []

    class Menu(QMenu):
        def exec(self, *_a):
            shown.extend(a.text() or "---" for a in self.actions())
            acts = self.actions()
            for text in path:
                a = next(a for a in acts if a.text() == text)
                acts = a.menu().actions() if a.menu() else acts
            return a
    monkeypatch.setattr(mainwindow, "QMenu", Menu)
    monkeypatch.setattr(padcontrol, "QMenu", Menu)
    return shown


def test_pad_menu_is_short_grouped_and_shows_the_hotkey(window, monkeypatch):
    w = window
    shown = menu_pick(monkeypatch, ["Set hotkey"])
    from soundboard.features.settings.settings import HotkeyDialog
    monkeypatch.setattr(HotkeyDialog, "exec",
                        lambda self: setattr(self, "result_combo", "ctrl+alt+7") or True)
    w.padctl.pad_menu("s0", None)
    assert shown == ["Play next", "Audio", "---", "Edit", "Rename",
                     "Set hotkey", "Categories", "---", "Duplicate",
                     "Combine with another sound", "Export", "Open file location", "Remove"]
    assert w.meta("s0").hotkey == "ctrl+alt+7"
    shown = menu_pick(monkeypatch, ["Hotkey: Ctrl+Alt+7", "Remove hotkey"])
    w.padctl.pad_menu("s0", None)
    assert "Hotkey: Ctrl+Alt+7" in shown and "Set hotkey" not in shown
    assert w.meta("s0").hotkey == ""


def test_pad_menu_preview_is_private_and_stops_separately(window, monkeypatch):
    from test_engine import engine_with, tone
    from enginemix import block
    w = window
    e = engine_with("main", "mon", "obs")
    monkeypatch.setattr(w, "engine", e)
    m = w.meta("s0")
    m.volume, m.headphone_volume, m.only_them = 0.0, 0.6, True
    w.audio[m.id] = tone()
    from PySide6.QtWidgets import QMenu, QSlider
    menu = QMenu(w)
    w.padctl._audio_menu(menu, m)
    audio = menu.actions()[0].menu()
    button = audio.actions()[0].defaultWidget().findChild(QPushButton)
    assert button.text() == "Preview privately"
    button.click()
    assert button.text() == "Stop listening"
    audio.actions()[2].defaultWidget().findChild(QSlider).setValue(40)
    assert e.voices[-1].gain == pytest.approx(w.gain_for(m, 0.4))
    assert block(e, "mon").any()
    assert not block(e, "main").any() and not block(e, "obs").any()
    assert m.plays == 0 and not w.playctl._queue
    e.play(m.id, tone(), 1.0)
    button.click()
    assert button.text() == "Preview privately"
    assert not w.playctl.previewing_pad(m.id)
    assert e.state(m.id) is not None


def test_preview_outlives_menu_and_has_separate_player_controls(window, monkeypatch):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QMenu, QSlider
    from test_engine import engine_with, tone
    w = window
    e = engine_with("main", "mon")
    monkeypatch.setattr(w, "engine", e)
    w.audio["s0"] = tone()
    w.playctl.play("s0")
    w.show()
    w.padctl.open_audio("s0", w.btn_pp)
    menu = QApplication.activePopupWidget()
    assert isinstance(menu, QMenu)
    button = menu.actions()[0].defaultWidget().findChild(QPushButton)
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert menu.isVisible()
    QTest.keyClick(menu, Qt.Key.Key_Escape)
    assert not menu.isVisible() and w.playctl.previewing_pad("s0")
    w.playctl._update_chips(e.playing())
    assert not w.playing_row.isHidden()
    assert set(w._chips) == {"s0"}
    chip = w._chips_hl.itemAt(w._chips_hl.count() - 1).widget()
    chip.findChild(QPushButton, "chipname").click()
    menu = QApplication.activePopupWidget()
    assert isinstance(menu, QMenu)
    menu.actions()[2].defaultWidget().findChild(QSlider).setValue(25)
    menu.close()
    assert w.meta("s0").headphone_volume == 0.25
    chip.findChild(QPushButton, "chipstop").click()
    assert not w.playctl.previewing_pad("s0") and e.state("s0")
    w.playctl._update_chips(e.playing())
    assert w._chips_hl.count() == 2


def test_pad_preview_waits_only_for_private_playback(window, monkeypatch, calls):
    w = window
    monkeypatch.setattr(w.cachectl, "wake", lambda sid: True)
    data = w.audio.pop("s0")
    w.playctl.preview_pad("s0")
    w.audio["s0"] = data
    w.playctl.loaded("s0")
    assert len(calls) == 1 and calls[0][1]["preview"]
    w.audio.pop("s0")
    w.playctl.preview_pad("s0")
    w.playctl.stop_all()
    w.audio["s0"] = data
    w.playctl.loaded("s0")
    assert len(calls) == 1


def test_pad_headphones_persist_and_old_boards_keep_their_mix(window, calls):
    from PySide6.QtWidgets import QMenu, QSlider
    w = window
    m = w.meta("s0")
    act = w.padctl._volume_action(QMenu(w), m, headphones=True)
    act.defaultWidget().findChild(QSlider).setValue(35)
    w.padctl.nudge_volume(m.id, 1)
    w.playctl.play(m.id)
    assert calls[0][1]["mon_gain"] == pytest.approx(w.gain_for(m, 0.35))
    w.cfg.save()
    saved = Config.load().sounds[0]
    assert saved.volume == 1.05 and saved.headphone_volume == 0.35
    old = dict(id="a", name="A", file="a.wav", volume=0.4)
    assert Config.from_raw({"sounds": [old]}).sounds[0].headphone_volume == 0.4


def test_pad_menu_nests_subcategories_under_their_category(window, monkeypatch):
    """Hovering a main category opens its subcategories; the top list stays short."""
    w = window
    w.cfg.categories = ["Memes", "Plain"]
    w.cfg.subcategories = {"Memes": ["Fails"]}
    w.meta("s0").tags = []
    menu_pick(monkeypatch, ["Categories", "Memes", "Fails"])
    w.padctl.pad_menu("s0", None)
    assert {"Memes", "Memes / Fails"} <= set(w.meta("s0").tags)
    menu_pick(monkeypatch, ["Categories", "Memes", "Memes"])   # the category itself, on top
    w.padctl.pad_menu("s0", None)
    assert not {"Memes", "Memes / Fails"} & set(w.meta("s0").tags)
    asked = []
    monkeypatch.setattr(w.catctl, "new_subcategory", lambda *a: asked.append(a))
    menu_pick(monkeypatch, ["Categories", "Memes", "New subcategory"])
    w.padctl.pad_menu("s0", None)
    assert asked == [("Memes", "s0")]


def test_pad_menu_has_the_sites_entries_only_for_downloads(window, monkeypatch):
    """A sound from YouTube (TikTok, SoundCloud) gets Open on YouTube, Copy link and
    Details under the site's name; any other sound doesn't."""
    LINK = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    from soundboard.ui.kit import busy
    from soundboard.features.sounds import sourcedialog
    w = window
    shown = menu_pick(monkeypatch, ["Duplicate"])
    monkeypatch.setattr(w.editctl, "duplicate_sound", lambda sid: None)
    w.padctl.pad_menu("s0", None)
    assert "YouTube" not in shown
    w.meta("s0").source = {"site": "youtube", "link": LINK}
    opened = []
    monkeypatch.setattr(busy, "open_url", lambda url, **kw: opened.append(url) or True)
    shown = menu_pick(monkeypatch, ["YouTube", "Open on YouTube"])
    w.padctl.pad_menu("s0", None)
    assert shown.index("YouTube") == shown.index("Export") + 1 and opened == [LINK]
    menu_pick(monkeypatch, ["YouTube", "Copy link"])
    w.padctl.pad_menu("s0", None)
    from PySide6.QtWidgets import QApplication
    assert QApplication.clipboard().text() == LINK
    dialogs = []
    monkeypatch.setattr(sourcedialog.SourceDialog, "show",
                        lambda self: dialogs.append(self))
    from soundboard.online.network import quality
    monkeypatch.setattr(quality, "current", quality.Prefs(keep_source=False))
    shown = menu_pick(monkeypatch, ["Duplicate"])
    w.padctl.pad_menu("s0", None)
    assert "YouTube" not in shown and w.meta("s0").source   # hidden, still kept
    monkeypatch.setattr(quality, "current", quality.Prefs())
    menu_pick(monkeypatch, ["YouTube", "Details"])
    w.padctl.pad_menu("s0", None)
    [d] = dialogs
    assert d.btn_open.text() == "Open on YouTube" and d.btn_open.toolTip() == plain_tip(LINK)
    d.close()


def test_a_key_taken_from_another_sound_or_action_says_so(window):
    w = window
    w.cfg.stop_hotkey = "ctrl+alt+s"
    w.meta("s1").hotkey = "f2"
    w.hkctl.set_sound_hotkey("s0", "f2")
    assert w.meta("s1").hotkey == "" and "it was the key for “Airhorn”" in said(w)
    w.hkctl.set_sound_hotkey("s0", "ctrl+alt+s")   # the Stop everything key stays on that
    assert w.cfg.stop_hotkey == "ctrl+alt+s" and w.meta("s0").hotkey == "f2"
    assert "Stop everything key" in said(w)
    unsay(w)
    w.hkctl.set_sound_hotkey("s1", "f9")         # a free key: just the green card, no warning
    [t] = toast.shown(w)
    assert t.kind == "ok" and "F9 plays" in t.text()


def test_a_global_hotkey_taken_off_a_sound_is_said_out_loud(window, monkeypatch):
    """Settings → Hotkeys: giving Stop everything a key a pad had takes it off the
    pad (a combo does one thing) and a warn toast names what lost it."""
    from soundboard.ui.kit import busy
    toasts = []
    monkeypatch.setattr(busy, "toast", lambda win, text, kind="", ms=0: toasts.append((text, kind)))
    w = window
    w.meta("s0").hotkey = "f1"
    w.cfg.category_hotkeys["All"] = "f1"
    w.hkctl.set_global_hotkey("stop_hotkey", "f1")
    assert w.meta("s0").hotkey == ""
    assert "All" not in w.cfg.category_hotkeys
    assert w.cfg.stop_hotkey == "f1"
    text, kind = toasts[-1]
    assert kind == "warn" and "Boom" in text and "Stop everything" in text and "All" in text
    toasts.clear()
    w.hkctl.set_global_hotkey("pause_hotkey", "f2")   # nothing had F2: no warning
    assert not [t for t in toasts if t[1] == "warn"]


def test_pad_keys_rename_edit_delete_and_find(window, monkeypatch, qapp, modal_answers):
    """F2 renames the pad the keyboard is on, Alt+Enter opens Edit, Delete removes it
    (nothing picked), Ctrl+F lands in the search box."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    w = window
    w.show()
    w.tabs.setCurrentWidget(w.sounds_page)
    pad = w.pads["s0"]
    pad.setFocus()
    qapp.processEvents()   # the tab shown: a shortcut on a hidden widget doesn't fire
    modal_answers.add("ask_text", "Big boom")
    QTest.keyClick(pad, Qt.Key_F2)
    assert modal_answers.seen[0][:2] == ("ask_text", "Rename sound")
    assert w.meta("s0").name == "Big boom" and pad.meta.name == "Big boom"
    w.activateWindow()   # (offscreen, nothing gives the window back its turn after a card)
    qapp.processEvents()
    assert pad.hasFocus()   # the keys carry on where they were
    edited = []
    w._pad_signals.edit.disconnect()   # (the board's pads all send through it)
    w._pad_signals.edit.connect(edited.append)
    QTest.keyClick(pad, Qt.Key_Return, Qt.AltModifier)
    assert edited == ["s0"]
    asked = []
    monkeypatch.setattr(w.rmctl, "ask_remove", lambda sids: asked.append(list(sids)) or False)
    QTest.keyClick(pad, Qt.Key_Delete)
    assert asked == [["s0"]]
    QTest.keyClick(pad, Qt.Key_F, Qt.ControlModifier)
    assert qapp.focusWidget() is w.search


def test_duplicate_and_show_file(window, monkeypatch):
    """Duplicate adds a copy right after the original, with its own file and no
    hotkey; Show the file opens Explorer on it (and says so if the file is gone)."""
    import subprocess
    from pathlib import Path
    w = window
    w.meta("s0").hotkey = "f1"
    new = w.editctl.duplicate_sound("s0")
    assert new is not None and new.id in w.pads
    assert [m.id for m in w.cfg.sounds][:2] == ["s0", new.id]
    assert new.name == "Boom (copy)" and new.hotkey == "" and new.file != w.meta("s0").file
    assert Path(new.file).is_file()
    runs = []
    monkeypatch.setattr(subprocess, "Popen", lambda args, **k: runs.append(args))
    from soundboard.ui.window import mainwindow as mwmod
    monkeypatch.setattr(mwmod.sys, "platform", "win32")
    w.editctl.show_sound_file("s0")
    assert runs and runs[-1][0].lower().endswith("explorer.exe")   # by its full path
    assert runs[-1][-1] == w.meta("s0").file
    toasts = []
    from soundboard.ui.kit import busy
    monkeypatch.setattr(busy, "toast", lambda win, text, kind="", ms=0: toasts.append(kind))
    w.meta("s0").file = str(Path(w.meta("s0").file).with_name("gone.wav"))
    w.editctl.show_sound_file("s0")
    assert toasts[-1] == "warn" and len(runs) == 1


def test_transport_time_is_blank_until_a_sound_is_picked(window):
    w = window
    w.show()
    w.resize(1400, 760)   # room for it: the row is fitted when it shows
    QApplication.processEvents()
    assert w.np_time.text() == "" and w.mini_time.text() == ""
    assert w.np_time.isHidden()   # blank: the seek line takes its room
    w.playctl.select("s0")
    w.transctl._update_transport({})   # the player's timer tick
    assert w.np_time.text() and not w.np_time.isHidden()
    w.rmctl.remove_sound("s0")   # back to "Pick a sound"
    assert w.np_time.text() == "" and w.np_time.isHidden()


def test_hotkeys_let_the_game_have_the_key_unless_turned_off(window, monkeypatch):
    """Settings → Hotkeys → Keys in games: on by default, the game still gets a hotkey's
    key (F1 does the game's F1 too). The overlay's keys are always taken while it's up."""
    from PySide6.QtWidgets import QCheckBox

    from soundboard.features.settings.settings import SettingsDialog
    w = window
    seen = []
    monkeypatch.setattr(w.hotkeys, "register",
                        lambda m: seen.append((dict(m), w.hotkeys.share, set(w.hotkeys.grab))))
    assert Config().hotkeys_share is True
    w.meta("s0").hotkey = "w"
    w.hkctl.register_hotkeys()
    mapping, share, grab = seen[-1]
    assert mapping["w"] == "s0" and share and not grab
    monkeypatch.setattr(w.overlay, "is_open", True)
    w.hkctl.register_hotkeys()
    mapping, share, grab = seen[-1]
    assert share and grab and grab == set(w.overlay.layer()) and "w" not in grab
    monkeypatch.setattr(w.overlay, "is_open", False)
    d = SettingsDialog(w, "hotkeys")
    box = next(b for b in d.findChildren(QCheckBox) if b.text() == "Games get the key too")
    assert box.isChecked()
    box.click()
    assert w.cfg.hotkeys_share is False and seen[-1][1] is False
    d.close()


def test_the_hotkey_box_warns_about_a_bare_letter_only_when_games_lose_it(window, monkeypatch):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication

    from soundboard.features.settings.settings import HotkeyDialog
    w = window
    monkeypatch.setattr(w.hotkeys, "register", lambda m: None)

    def press_w(d):
        QApplication.sendEvent(d, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_W,
                                            Qt.KeyboardModifier.NoModifier, 0x11, 0x57, 0))

    w.hotkeys.share = True                    # the game still gets W: nothing to warn about
    d = HotkeyDialog(w.hotkeys, pads=False)
    press_w(d)
    assert d.result_combo == "w"
    w.hotkeys.share = False                   # W would be taken from the game and from typing
    d = HotkeyDialog(w.hotkeys, pads=False)
    press_w(d)
    assert d.result_combo is None and "games" in d.hint.text()
    press_w(d)                                # again: use it anyway
    assert d.result_combo == "w"


def test_the_hotkey_box_words_use_the_cards_width(window, qapp):
    """Its hint wrapped in a half-width column ("Works globally, even / while in-game.")
    with an empty gap beside it: the words fill the body's width on one line."""
    from soundboard.features.settings.settings import HotkeyDialog
    d = HotkeyDialog(window.hotkeys, window, pads=False)
    d.show()
    qapp.processEvents()
    try:
        body = d.frame.heading.width()   # the title's line: where the words may run
        assert d.hint.width() >= body - 8
        assert d.hint.height() < 2 * d.hint.fontMetrics().lineSpacing()   # one line
    finally:
        d.reject()
        d.deleteLater()


def test_switching_tab_lets_go_of_a_picked_sound_that_isnt_playing(window, monkeypatch, calls):
    w = window
    w.catctl.new_category(name="Memes")
    w.catctl.set_category("")
    w.playctl.select("s0")                  # clicked, not played
    w.catctl.set_category("Memes")          # an empty tab
    assert w.current is None and not w.pads["s0"].selected
    w.playctl.toggle_play_pause()           # what Space does on Sounds: nothing to play
    assert calls == []
    w.playctl.select("s1")
    monkeypatch.setattr(w.engine, "state", lambda sid: (0.5, False) if sid == "s1" else None)
    w.catctl.set_category("")               # playing: stays, so Space still pauses it
    assert w.current == "s1"


def test_live_controls_save_as_new_pad(window, monkeypatch):
    """Live controls' Save as new pad: a copy of the sound played last, right after it,
    named “Boom (modified)” (then “(modified 2)”), with the live speed, pitch and
    effects saved onto it; nothing played or nothing changed only says so."""
    w = window
    sp = w.speed_btn
    asked = []
    monkeypatch.setattr(w.editctl, "_ask_pad_name", lambda d: asked.append(d) or d)
    toasts = []
    monkeypatch.setattr(w, "toast", lambda text, kind="", **k: toasts.append(kind))
    assert w.editctl.save_live_copy() is None and toasts[-1] == "warn"   # nothing played
    w.playctl._last_sid = "s0"
    assert w.editctl.save_live_copy() is None and toasts[-1] == "warn"   # nothing changed
    assert not asked
    sp.set_values(1.3, 5, True)
    sp.set_fx({"bass": 8, "reverb": 0.3})
    sp.save_btn.click()
    new = w.cfg.sounds[1]
    assert asked == ["Boom (modified)"] and new.name == "Boom (modified)"
    assert [m.id for m in w.cfg.sounds][0] == "s0" and new.id in w.pads
    assert new.fx["speed"] == 1.3 and new.fx["pitch"] == 5 and not new.fx["tape"]
    assert new.fx["live"] == [{"bass": 8.0, "reverb": 0.3}]
    assert w.meta("s0").fx == {} and sp.values() == (1.3, 5, True)   # both stay as they were
    w.editctl.save_live_copy()
    assert asked[-1] == "Boom (modified 2)"
    long = "x" * 45                         # a long name still gets a free one, at once
    w.cfg.sounds[0].name = long
    first = w.editctl.new_pad_name(long)
    assert first == "x" * 29 + " (modified)" and len(first) == 40
    w.cfg.sounds[1].name = first
    assert w.editctl.new_pad_name(long) == "x" * 27 + " (modified 2)"
    w.cfg.sounds[0].name = "Boom"
    monkeypatch.setattr(w.editctl, "_ask_pad_name", lambda d: None)   # Cancel
    n = len(w.cfg.sounds)
    assert w.editctl.save_live_copy() is None and len(w.cfg.sounds) == n


def test_live_save_takes_the_community_sound_in_the_player(window, monkeypatch, app_dir):
    """A Community (or web search) sound in the player is what Save as new pad saves,
    not the pad played before it: its audio becomes a sound of its own, in its site's
    folder, at the end of the board, with Live controls' changes on it."""
    from soundboard.sounds.linkids import PLAY_ID
    w = window
    sp = w.speed_btn
    asked = []
    monkeypatch.setattr(w.editctl, "_ask_pad_name", lambda d: asked.append(d) or d)
    monkeypatch.setattr(w, "toast", lambda *a, **k: None)
    w.playctl._last_sid = "s0"              # a song of the board played first (paused)
    w.searchctl.on_link_played("Du bist gut genug", np.full((4800, 2), 1000, np.int16),
                               1.0, "https://www.myinstants.com/en/instant/x/")
    assert w.current == PLAY_ID and w.editctl.live_sound() == PLAY_ID
    sp.set_values(1.0, 6, True)
    sp.set_fx({"bass": 4})
    n = len(w.cfg.sounds)
    new = w.editctl.save_live_copy()
    assert asked == ["Du bist gut genug (modified)"]
    assert new is not None and w.cfg.sounds[n] is new and len(w.cfg.sounds) == n + 1
    assert Path(new.file).is_file() and Path(new.file).parent.name == "Myinstants"
    assert abs(new.duration - 0.1) < 0.01 and new.fx["pitch"] == 6
    assert w.meta("s0").fx == {}            # the board's song is left alone


def test_a_paused_sound_shows_under_paused_not_now_playing(window):
    w = window
    w.playctl._update_chips({"s0": (0.5, True), "s1": (0.2, False)})
    texts = [w._chips_hl.itemAt(i).widget() for i in range(w._chips_hl.count())]
    labels = [x.text() for x in texts if isinstance(x, QLabel)]
    assert labels == ["Now playing", "Paused"]
    order = [x for x in texts if x in w._chips.values()]
    assert order == [w._chips["s1"], w._chips["s0"]]
    w.playctl._update_chips({"s0": (0.5, False), "s1": (0.2, False)})   # resumed
    labels = [w._chips_hl.itemAt(i).widget().text() for i in range(w._chips_hl.count())
              if isinstance(w._chips_hl.itemAt(i).widget(), QLabel)]
    assert labels == ["Now playing"]


def test_live_save_button_only_where_there_is_a_pad(qapp):
    from soundboard.features.effects.speedpitch import SpeedPitchButton
    for what, has in (("sounds", True), ("radio", False), ("apps", False)):
        b = SpeedPitchButton(what)
        assert hasattr(b, "save_btn") == has
        b.deleteLater()


def test_a_wide_window_shows_the_playing_sounds_whole_name(window):
    """The first chip says the whole name when the row has room for it (a wide window
    left most of the row empty beside a name cut at 150 px), is cut again when the
    window gets narrow, and never raises the window's minimum width."""
    w = window
    long = "Hadone - How To Fake Success (Extended Mix) [Official Audio]"
    w.meta("s0").name = long
    two_playing(w)
    name = w._chips["s0"].findChild(QPushButton, "chipname")
    w.show()
    w.resize(1700, 900)
    QApplication.processEvents()
    w.playctl._fit_chip_name()
    assert name.text() == long
    w.resize(600, 900)
    QApplication.processEvents()
    w.playctl._fit_chip_name()
    assert name.text() != long and name.text().endswith("…")
    assert name.minimumWidth() < name.fontMetrics().horizontalAdvance(long)


def test_overlap_button_lets_solo_sounds_play_over_each_other(window, calls):
    """The player's Overlap: a Solo pad plays without stopping the others (it only
    restarts itself), saved in the config; a Toggle pad follows it too."""
    w = window
    assert not w.btn_overlap.isChecked() and not w.cfg.overlap_sounds
    w.playctl.play("s0")
    assert calls[-1][1]["mode"] == "solo"
    w.btn_overlap.click()
    assert w.cfg.overlap_sounds and w.btn_overlap.isChecked()
    w.playctl.play("s0")
    assert calls[-1][1]["mode"] == "restart"
    w.meta("s1").mode = "toggle"
    w.playctl.play("s1")
    assert calls[-1][1]["mode"] == "toggle"
    w.btn_overlap.click()
    w.playctl.play("s0")
    assert not w.cfg.overlap_sounds and calls[-1][1]["mode"] == "solo"


def test_a_toggle_sound_stops_the_others_when_it_starts(window, monkeypatch):
    """A Toggle sound played on top of the song already playing: it takes over as a Solo
    one does, its second press stops only itself, a loop plays on, and the player's
    Overlap still layers it."""
    w = window
    monkeypatch.setattr(w.engine, "active_outputs", lambda: {"main"})   # (no real device)
    monkeypatch.setattr(w.engine, "_can_play", lambda: True)

    def on(sid):
        return w.engine.state(sid) is not None
    w.meta("s1").mode = "toggle"
    w.playctl.clicked("s0")
    w.playctl.clicked("s1")
    assert on("s1") and not on("s0")
    w.playctl.clicked("s1")
    assert not on("s1")
    w.set_option("overlap_sounds", True)
    w.playctl.clicked("s0")
    w.playctl.clicked("s1")
    assert on("s0") and on("s1")
    w.set_option("overlap_sounds", False)
    w.playctl.clicked("s1")   # its stop leaves the other one playing
    assert on("s0") and not on("s1")
    w.engine.stop("s0")
    w.meta("s0").loop = True
    w.playctl.clicked("s0")
    w.playctl.clicked("s1")
    assert on("s0") and on("s1")


def test_a_toggle_sound_stops_the_web_search_song_only_when_it_starts(window, monkeypatch,
                                                                      calls):
    from soundboard.sounds.linkids import PLAY_ID
    w = window
    stopped = []
    monkeypatch.setattr(w.playctl, "_stop_sound", stopped.append)
    w.meta("s1").mode = "toggle"
    playing(monkeypatch, w, [PLAY_ID])
    monkeypatch.setattr(w.engine, "state", lambda sid: None)
    w.playctl.play("s1")
    assert stopped == [PLAY_ID]
    monkeypatch.setattr(w.engine, "state", lambda sid: (0.5, False))
    w.playctl.play("s1")
    assert stopped == [PLAY_ID]


def test_press_again_stops_it_for_the_whole_board(window, monkeypatch):
    """Settings' Press a sound again to stop it: off, a press restarts the sound; on, a
    Solo one's second press (pad, hotkey) stops it and a third plays it again."""
    w = window
    monkeypatch.setattr(w.engine, "active_outputs", lambda: {"main"})   # (no real device)
    monkeypatch.setattr(w.engine, "_can_play", lambda: True)
    on = w.playctl._on_or_coming
    w.playctl.clicked("s0")
    w.playctl.clicked("s0")
    assert on("s0")   # off (the default): it plays from the top
    w.set_option("press_again_stops", True)
    w.playctl.clicked("s0")
    assert not on("s0")
    w.hkctl.on_hotkey("s0")
    assert on("s0")
    w.hkctl.on_hotkey("s0")
    assert not on("s0")
    w.playctl.clicked("s0")
    w.playctl.clicked("s1")   # another sound: still Solo, it takes over
    assert on("s1") and not on("s0")
    w.playctl.play("s1")      # not a press (Replay, the queue, a trigger): never a stop
    assert on("s1")


def test_press_again_keeps_overlap_and_calls_off_a_wait(window, calls):
    """A sound set to Overlap still layers, and one in its wait before playing is called
    off by the second press."""
    w = window
    w.set_option("press_again_stops", True)
    w.meta("s0").mode = "overlap"
    w.playctl.clicked("s0")
    w.playctl.clicked("s0")
    assert [k["mode"] for _a, k in calls] == ["overlap", "overlap"]
    w.meta("s1").delay = 5.0
    w.playctl.clicked("s1")
    assert "s1" in w.playctl._waiting
    w.playctl.clicked("s1")
    assert "s1" not in w.playctl._waiting and len(calls) == 2


def test_a_queue_sound_does_not_wait_for_a_looping_background(window, monkeypatch, calls):
    """A loop never ends: a Queue sound pressed over one plays now, and the queue's
    next sound starts once the one-shots are done, the loop still going."""
    w = window
    w.meta("s0").loop = True
    w.meta("s1").mode = "queue"
    playing(monkeypatch, w, ["s0"])
    w.playctl.play("s1")
    assert [c[0] for c in calls] == ["s1"] and w.playctl._queue == []


def test_play_next_leaves_a_looping_background_playing(window, monkeypatch, calls):
    w = window
    stopped = []
    monkeypatch.setattr(w.engine, "stop", stopped.append)
    w.meta("s0").loop = True
    playing(monkeypatch, w, ["s0"])
    w.playctl._queue = ["s1"]
    w.btn_skip.click()
    assert stopped == [] and [c[0] for c in calls] == ["s1"]
