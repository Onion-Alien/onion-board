"""The sound cache's size modes (soundboard.sounds.cachelimit, ui/window/cachecontrol.py):
long songs asleep until pressed, the least lately played packed away, the pop-up once."""
from __future__ import annotations

import os
import time
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from conftest import process_events
from soundboard import __version__
from soundboard.audio import engine
from soundboard.audio.engine import SR
from soundboard.control import winkeys
from soundboard.sounds import cachelimit, library
from soundboard.sounds.config import Config, SoundMeta
from soundboard.ui.window import fitcontrol


def _file(name: str, n: int, when: float):
    p = library.CACHE_DIR / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"\0" * n)
    os.utime(p, (when, when))
    return p


def test_cap_follows_the_mode():
    cfg = SimpleNamespace(cache_mode="fast", cache_cap_gb=2)
    assert cachelimit.cap_bytes(cfg) is None
    cfg.cache_mode = "lite"
    assert cachelimit.cap_bytes(cfg) == 2 * 2**30
    cfg.cache_cap_gb = 7   # not one of the sizes offered: the default
    assert cachelimit.cap_bytes(cfg) == cachelimit.DEFAULT_CAP_GB * 2**30
    cfg.cache_mode = "off"
    assert cachelimit.cap_bytes(cfg) == 0
    cfg.cache_mode = "from-a-newer-version"
    assert cachelimit.cap_bytes(cfg) is None


def test_only_songs_count_as_long_whatever_gets_mapped():
    """"Long songs" (what Lite and Off pack away) stay 30 s and up: a 12 s clip, read
    from disk now to save RAM, still starts at once in every mode."""
    assert cachelimit.LONG_S == 30.0
    assert not cachelimit.is_long(SimpleNamespace(duration=12.0))
    assert cachelimit.is_long(SimpleNamespace(duration=30.0))


def test_trim_drops_the_least_lately_used_first_and_never_a_kept_one():
    use = {"old": (40, 1.0), "playing": (40, 0.5), "mid": (40, 2.0), "new": (40, 3.0)}
    assert cachelimit.to_drop(80, use, keep={"playing"}) == ["old", "mid"]
    assert cachelimit.to_drop(1000, use, keep=set()) == []
    assert cachelimit.to_drop(0, use, keep={"new"}) == ["playing", "old", "mid"]


def test_usage_and_drop_leave_the_waveform_and_other_sounds(app_dir):
    _file("a.npy", 100, 10)
    _file("a.k1.npy", 50, 20)
    wave = _file("a.wave.npy", 7, 30)
    _file("a.1234.tmp.npy", 9, 40)
    _file("b.npy", 30, 5)
    _file("ab.npy", 11, 5)   # another sound whose id starts the same
    assert cachelimit.usage(["a", "b"]) == {"a": (150, 20.0), "b": (30, 5.0)}
    assert cachelimit.drop("a") == 150
    left = sorted(p.name for p in library.CACHE_DIR.iterdir())
    assert left == ["a.1234.tmp.npy", "a.wave.npy", "ab.npy", "b.npy"] and wave.exists()


def test_new_settings_load_and_unknown_ones_fall_back(app_dir):
    from soundboard.sounds.config import clean_setting
    assert Config().cache_mode == "fast" and Config().cache_cap_gb == 2
    assert clean_setting("cache_mode", "huge") == "fast"
    assert clean_setting("cache_cap_gb", 3) == 2
    assert clean_setting("cache_mode", "lite") == "lite"


# ---------------------------------------------------------------------- in the window
@pytest.fixture
def board(qapp, app_dir, monkeypatch):
    """The real window, offscreen, on a board of one long song and one short sound, in
    Save space (lite) mode with nothing unpacked yet."""
    for name in ("set_main_device", "set_mon_device", "set_mic_device"):
        monkeypatch.setattr(engine.Engine, name, lambda self, n, _k=name: None)
    monkeypatch.setattr(winkeys.Hotkeys, "register", lambda self, m: None)
    monkeypatch.setattr(fitcontrol, "SETTLE_MS", 10 ** 7)
    from soundboard.ui.window import mainwindow as main
    sounds = []
    for i, (name, dur) in enumerate((("Song", 40.0), ("Beep", 0.1))):
        p = app_dir / f"{name}.wav"
        t = np.arange(int(SR * dur)) / SR
        sf.write(p, np.stack([np.sin(2 * np.pi * 440 * t)] * 2, 1) * 0.3, SR, subtype="PCM_16")
        sounds.append(SoundMeta(id=f"s{i}", name=name, file=str(p), duration=dur))
    Config(sounds=sounds, mic_first=True, stats_version=__version__,
           cache_mode="lite").save()
    w = main.MainWindow()
    w.soundctl._load_thread.join(15)
    process_events(qapp, lambda: "s1" in w.audio)
    yield w
    from PySide6.QtCore import QEvent, QTimer
    from soundboard.ui.kit import modalframe
    guard = modalframe._opened
    modalframe._opened = lambda dlg: QTimer.singleShot(0, dlg, dlg.reject)
    try:
        w.close()
    finally:
        modalframe._opened = guard
    w.soundctl._load_thread.join(15)
    w.deleteLater()
    qapp.sendPostedEvents(None, QEvent.DeferredDelete)


def test_a_long_song_sleeps_until_pressed_then_plays(board, qapp, monkeypatch):
    played = []
    monkeypatch.setattr(board.engine, "play", lambda sid, *a, **k: played.append(sid))
    assert "s0" not in board.audio and "s0" in board.cachectl.sleeping
    assert board.pads["s0"].state == "ready"   # looks ready: a press reads it in
    assert not library.cache_path("s0").exists()
    board.playctl.play("s0")
    process_events(qapp, lambda: "s0" in played)
    assert played == ["s0"] and "s0" in board.audio and "s0" not in board.cachectl.sleeping
    assert library.cache_path("s0").exists()


def test_trim_packs_away_what_doesnt_fit_but_not_what_plays(board, qapp, monkeypatch):
    board.playctl.play("s0")
    process_events(qapp, lambda: "s0" in board.audio)
    board.cfg.cache_mode = "off"   # long songs only while they play
    monkeypatch.setattr(board.engine, "playing", lambda: {"s0": (0.0, False)})
    board.cachectl.trim()
    assert "s0" in board.audio   # playing: kept
    monkeypatch.setattr(board.engine, "playing", lambda: {})
    board.cachectl.trim()
    assert "s0" not in board.audio and "s0" in board.cachectl.sleeping
    assert not library.cache_path("s0").exists()
    assert "s1" in board.audio and library.cache_path("s1").exists()   # short: stays


def test_trim_keeps_the_sound_open_in_edit_sound(board, qapp, monkeypatch):
    board.playctl.play("s0")
    process_events(qapp, lambda: "s0" in board.audio)
    board.cfg.cache_mode = "off"
    monkeypatch.setattr(board.engine, "playing", lambda: {})
    monkeypatch.setattr(board.editctl, "_editors", {"s0": object()})
    board.cachectl.trim()
    assert "s0" in board.audio   # its preview and unsaved trim need it


def test_a_sleeping_song_can_be_queued_and_played_from_the_play_button(board, qapp,
                                                                        monkeypatch):
    from soundboard.control import remotedispatch
    played = []
    monkeypatch.setattr(board.engine, "play", lambda sid, *a, **k: played.append(sid))
    assert "s0" in board.cachectl.sleeping
    code, _body = remotedispatch.dispatch_queue(board, {"id": "s0"})
    assert code == 200
    process_events(qapp, lambda: "s0" in played)
    assert played == ["s0"]
    board.cfg.cache_mode = "off"
    monkeypatch.setattr(board.engine, "playing", lambda: {})
    board.cachectl.trim()
    assert "s0" in board.cachectl.sleeping
    played.clear()
    board.current = "s0"
    board.playctl.toggle_play_pause()
    process_events(qapp, lambda: "s0" in played)
    assert played == ["s0"]


def test_the_queue_waits_while_a_sleeping_song_is_read_in(board, qapp, monkeypatch):
    """Play all / the remote's queue: the next sound waits for a sleeping one still being
    read in (~0.5-2 s) instead of starting too and cutting it off."""
    import threading
    from soundboard.control import remotedispatch
    from soundboard.ui.window import cachecontrol
    played = []
    monkeypatch.setattr(board.engine, "play", lambda sid, *a, **k: played.append(sid))
    monkeypatch.setattr(board.engine, "playing", lambda: {})
    gate = threading.Event()
    real = cachecontrol.load_sound
    monkeypatch.setattr(cachecontrol, "load_sound", lambda m: (gate.wait(10), real(m))[1])
    assert "s0" in board.cachectl.sleeping
    assert remotedispatch.dispatch_queue(board, {"id": "s0"})[0] == 200
    code, body = remotedispatch.dispatch_queue(board, {"id": "s1"})
    assert code == 200 and body.get("queued") == "s1"   # not "playing": s0 goes first
    board.tickctl.tick()   # nothing in the engine yet: the queue still waits for s0
    assert played == [] and board.playctl._queue == ["s1"]
    gate.set()
    process_events(qapp, lambda: "s0" in played)
    board.tickctl.tick()   # s0 "ended" (the engine is stubbed): now s1
    process_events(qapp, lambda: "s1" in played)
    assert played == ["s0", "s1"]


def test_back_to_fast_unpacks_everything(board, qapp):
    board.cachectl.set_mode("fast")
    board.soundctl._load_thread.join(15)
    process_events(qapp, lambda: "s0" in board.audio)
    assert "s0" in board.audio and not board.cachectl.sleeping


def test_the_pop_up_asks_once_past_the_size_and_applies_the_pick(board, qapp, monkeypatch):
    from soundboard.ui.sounds import cachedialog
    board.cfg.cache_mode = "fast"
    monkeypatch.setattr(board, "isVisible", lambda: True)
    asked = []

    def ask(parent, size):
        asked.append(size)
        return ("lite", 5)
    monkeypatch.setattr(cachedialog, "ask", ask)
    board.cachectl.on_size(cachelimit.BIG_BYTES - 1)
    assert not asked
    board.cachectl.on_size(cachelimit.BIG_BYTES + 1)
    assert asked == [cachelimit.BIG_BYTES + 1]
    assert board.cfg.cache_mode == "lite" and board.cfg.cache_cap_gb == 5
    assert board.cfg.cache_big_asked
    board.cfg.cache_mode = "fast"
    board.cachectl.on_size(cachelimit.BIG_BYTES * 2)
    assert len(asked) == 1   # answered: never again


def test_ask_me_later_asks_again_next_time(board, monkeypatch):
    from soundboard.ui.sounds import cachedialog
    board.cfg.cache_mode = "fast"
    monkeypatch.setattr(board, "isVisible", lambda: True)
    monkeypatch.setattr(cachedialog, "ask", lambda parent, size: None)
    board.cachectl.on_size(cachelimit.BIG_BYTES + 1)
    assert board.cfg.cache_mode == "fast" and not board.cfg.cache_big_asked


def test_the_pop_up_and_its_choices(board, qapp):
    from soundboard.ui.sounds import cachedialog
    dlg, choice = cachedialog.dialog(board, 37 * 2**30)
    assert choice.value() == ("lite", 2)
    choice.radios["off"].setChecked(True)
    assert choice.value()[0] == "off" and not choice.size_box.isEnabled()
    choice.radios["lite"].setChecked(True)
    choice.size_box.setCurrentIndex(choice.size_box.findData(10))
    assert choice.value() == ("lite", 10)
    assert "37 GB" in " ".join(lbl.text() for lbl in dlg.findChildren(
        type(dlg.frame.heading)))
    dlg.deleteLater()


def test_settings_storage_switches_the_mode_at_once(board, qapp):
    board.setctl.open_settings("general")
    dlg = board.setctl._settings_dlg
    process_events(qapp, lambda: hasattr(dlg, "cache_choice"), timeout=5)
    choice = dlg.cache_choice
    assert choice.value()[0] == "lite"
    choice.radios["off"].setChecked(True)
    assert board.cfg.cache_mode == "off"
    choice.radios["fast"].setChecked(True)
    assert board.cfg.cache_mode == "fast"
    board.soundctl._load_thread.join(15)
    process_events(qapp, lambda: "s0" in board.audio)
    board.cachectl.set_mode("off")   # the pop-up's pick: an open Settings follows it
    assert choice.value()[0] == "off"


def test_touch_marks_a_sound_as_just_used(app_dir):
    old = time.time() - 1000
    p = _file("x.npy", 10, old)
    cachelimit.touch("x")
    assert p.stat().st_mtime > old + 500


def test_release_ram_puts_every_sound_not_playing_to_sleep(board, qapp, monkeypatch):
    board.cachectl.set_mode("fast")   # the default: nothing sleeps by itself
    board.soundctl._load_thread.join(15)
    process_events(qapp, lambda: "s0" in board.audio)
    monkeypatch.setattr(board.engine, "playing", lambda: {"s0": (0.0, False)})
    assert board.cachectl.sleep_all() == 1
    assert "s0" in board.audio   # playing: kept
    assert "s1" not in board.audio and board.cachectl.sleeping == {"s1"}
    assert library.cache_path("s1").exists()   # only RAM: its unpacked copy stays
    assert board.pads["s1"].state == "ready"
    played = []
    monkeypatch.setattr(board.engine, "play", lambda sid, *a, **k: played.append(sid))
    board.playctl.play("s1")
    process_events(qapp, lambda: "s1" in played)
    assert played == ["s1"] and "s1" in board.audio and not board.cachectl.sleeping
