"""Cached renders of long sounds (soundboard.sounds.storage.cachelimit, cachecontrol.py):
a long song plays from its file; one with changes a stream can't make is rendered, asleep
until pressed, and the least lately played renders are packed away past the cap."""
from __future__ import annotations

import os
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from conftest import process_events
from soundboard import __version__
from engine.playback import engine
from engine.dsp import soundfx
from engine.playback.engine import SR
from soundboard.control.hotkeys import winkeys
from engine.mic import destination
from engine.playback import sharestore
from soundboard.sounds.storage import cachelimit
from soundboard.sounds import library
from soundboard.sounds.config import Config, SoundMeta
from soundboard.ui.window.appearance import fitcontrol


REVERSE = soundfx.key({"reverse": True})


def _file(name: str, n: int, when: float):
    p = library.CACHE_DIR / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"\0" * n)
    os.utime(p, (when, when))
    return p


def test_one_cap_for_every_board():
    assert cachelimit.CAP_BYTES == 2 * 2**30
    for gone in ("MODES", "cap_bytes", "mode", "BIG_BYTES"):
        assert not hasattr(cachelimit, gone)


def test_only_songs_count_as_long_whatever_gets_mapped():
    """"Long songs" (streamed, or their renders kept to the cap) stay 30 s and up: a 12 s
    clip is still decoded into the cache and starts at once."""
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


def test_old_storage_settings_still_load(app_dir):
    """Older versions read these: kept and cleaned as before, nothing uses them now."""
    from soundboard.sounds.config import clean_setting
    assert Config().cache_mode == "fast" and Config().cache_cap_gb == 2
    assert clean_setting("cache_mode", "huge") == "fast"
    assert clean_setting("cache_cap_gb", 3) == 2
    assert clean_setting("cache_mode", "lite") == "lite"


# ---------------------------------------------------------------------- in the window
@pytest.fixture
def board(qapp, app_dir, monkeypatch):
    """The real window, offscreen, on a board of a long song played backwards (rendered,
    not streamed), a short sound and a long song that streams, nothing unpacked yet."""
    for name in ("set_main_device", "set_mon_device", "set_mic_device"):
        monkeypatch.setattr(engine.Engine, name, lambda self, n, _k=name: None)
    monkeypatch.setattr(winkeys.Hotkeys, "register", lambda self, m: None)
    monkeypatch.setattr(fitcontrol, "SETTLE_MS", 10 ** 7)
    from soundboard.ui.window import mainwindow as main
    sounds = []
    for i, (name, dur) in enumerate((("Song", 40.0), ("Beep", 0.1), ("Stream", 40.0))):
        p = app_dir / f"{name}.wav"
        t = np.arange(int(SR * dur)) / SR
        sf.write(p, np.stack([np.sin(2 * np.pi * 440 * t)] * 2, 1) * 0.3, SR, subtype="PCM_16")
        fx = {"reverse": True} if i == 0 else {}
        sounds.append(SoundMeta(id=f"s{i}", name=name, file=str(p), duration=dur, fx=fx))
    Config(sounds=sounds, mic_first=True, stats_version=__version__,
           cache_mode="lite").save()
    w = main.MainWindow()
    w.soundctl._load_thread.join(15)
    process_events(qapp, lambda: "s1" in w.audio and "s2" in w.audio)
    yield w
    from PySide6.QtCore import QEvent, QTimer
    from soundboard.ui.kit.dialogs import modalframe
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
    assert not cachelimit.cache_path("s0", REVERSE).exists()
    board.playctl.play("s0")
    process_events(qapp, lambda: "s0" in played)
    assert played == ["s0"] and "s0" in board.audio and "s0" not in board.cachectl.sleeping
    assert cachelimit.cache_path("s0", REVERSE).exists()


def _trim(board, qapp):
    board.cachectl.trim()
    assert process_events(qapp, lambda: not board.cachectl._looking)


def test_a_trim_never_opens_the_files_on_the_windows_thread(board, qapp, monkeypatch):
    from soundboard.sounds.decode import stream
    board.playctl.play("s0")
    process_events(qapp, lambda: "s0" in board.audio)
    monkeypatch.setattr(cachelimit, "CAP_BYTES", 0)
    monkeypatch.setattr(board.engine, "playing", lambda: {})
    gate, on, real = threading.Event(), [], stream.can_stream

    def slow_drive(m):
        on.append(threading.current_thread())
        assert gate.wait(10)
        return real(m)
    monkeypatch.setattr(stream, "can_stream", slow_drive)
    threading.Timer(2, gate.set).start()   # (opened on the window's thread, it still ends)
    board.cachectl.trim()
    assert not gate.is_set() and "s0" in board.audio
    board.cachectl.trim()   # asked again meanwhile: comes after, not beside it
    assert board.cachectl._trim_timer.isActive()
    gate.set()
    assert process_events(qapp, lambda: "s0" in board.cachectl.sleeping)
    assert on and threading.main_thread() not in on


def test_a_trim_leaves_a_sound_that_plays_from_its_file_by_now(board, qapp, monkeypatch):
    monkeypatch.setattr(cachelimit, "CAP_BYTES", 0)
    monkeypatch.setattr(board.engine, "playing", lambda: {})
    board.cachectl._looked({"s2": (10, 1.0), "gone": (10, 1.0)})
    assert "s2" in board.audio and not {"s2", "gone"} & board.cachectl.sleeping


def test_trim_packs_away_what_doesnt_fit_but_not_what_plays(board, qapp, monkeypatch):
    board.playctl.play("s0")
    process_events(qapp, lambda: "s0" in board.audio)
    monkeypatch.setattr(cachelimit, "CAP_BYTES", 0)   # renders only while they play
    monkeypatch.setattr(board.engine, "playing", lambda: {"s0": (0.0, False)})
    _trim(board, qapp)
    assert "s0" in board.audio   # playing: kept
    monkeypatch.setattr(board.engine, "playing", lambda: {})
    _trim(board, qapp)
    assert "s0" not in board.audio and "s0" in board.cachectl.sleeping
    assert process_events(qapp, lambda: not cachelimit.cache_path("s0", REVERSE).exists())
    assert "s1" in board.audio and library.cache_path("s1").exists()   # short: stays


def test_a_trim_deletes_off_the_windows_thread(board, qapp, monkeypatch):
    """The renders are big: on a slow drive, deleting them held the window."""
    monkeypatch.setattr(cachelimit, "CAP_BYTES", 0)
    monkeypatch.setattr(board.engine, "playing", lambda: {})
    on = []
    monkeypatch.setattr(cachelimit, "drop",
                        lambda sid: on.append((sid, threading.current_thread())) or 0)
    board.playctl.play("s0")
    assert process_events(qapp, lambda: "s0" in board.audio)
    _trim(board, qapp)
    assert process_events(qapp, lambda: on)
    assert on[0][0] == "s0" and on[0][1] is not threading.main_thread()


def test_trim_keeps_the_sound_open_in_edit_sound(board, qapp, monkeypatch):
    board.playctl.play("s0")
    process_events(qapp, lambda: "s0" in board.audio)
    monkeypatch.setattr(cachelimit, "CAP_BYTES", 0)
    monkeypatch.setattr(board.engine, "playing", lambda: {})
    monkeypatch.setattr(board.editctl, "_editors", {"s0": object()})
    _trim(board, qapp)
    assert "s0" in board.audio   # its preview and unsaved trim need it


def test_a_sleeping_song_can_be_queued_and_played_from_the_play_button(board, qapp,
                                                                        monkeypatch):
    from soundboard.control.api import remotedispatch
    played = []
    monkeypatch.setattr(board.engine, "play", lambda sid, *a, **k: played.append(sid))
    assert "s0" in board.cachectl.sleeping
    code, _body = remotedispatch.dispatch_queue(board, {"id": "s0"})
    assert code == 200
    process_events(qapp, lambda: "s0" in played)
    assert played == ["s0"]
    monkeypatch.setattr(cachelimit, "CAP_BYTES", 0)
    monkeypatch.setattr(board.engine, "playing", lambda: {})
    _trim(board, qapp)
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
    from soundboard.control.api import remotedispatch
    from soundboard.features.sounds.library import cachecontrol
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


def test_touch_marks_a_sound_as_just_used(app_dir):
    old = time.time() - 1000
    p = _file("x.npy", 10, old)
    cachelimit.touch("x")
    assert p.stat().st_mtime > old + 500


def test_release_ram_puts_every_sound_not_playing_to_sleep(board, qapp, monkeypatch):
    board.playctl.play("s0")
    process_events(qapp, lambda: "s0" in board.audio)
    monkeypatch.setattr(board.engine, "playing", lambda: {"s0": (0.0, False)})
    assert board.cachectl.sleep_all() == 2
    assert "s0" in board.audio   # playing: kept
    assert "s1" not in board.audio and board.cachectl.sleeping == {"s1", "s2"}
    assert library.cache_path("s1").exists()   # only RAM: its unpacked copy stays
    assert board.pads["s1"].state == "ready"
    played = []
    monkeypatch.setattr(board.engine, "play", lambda sid, *a, **k: played.append(sid))
    board.playctl.play("s1")
    process_events(qapp, lambda: "s1" in played)
    assert played == ["s1"] and "s1" in board.audio and board.cachectl.sleeping == {"s2"}


def test_a_long_song_streams_and_never_sleeps(board, qapp):
    from soundboard.sounds.decode import stream
    assert stream.is_stream(board.audio["s2"]) and "s2" not in board.cachectl.sleeping
    assert not list(library.CACHE_DIR.glob("s2.*npy")) or all(
        p.name == "s2.wave.npy" for p in library.CACHE_DIR.glob("s2.*npy"))
    _trim(board, qapp)
    assert "s2" in board.audio


def _slow_shares(monkeypatch):
    """destination.cut_shares (it reads all of a sound) held until the gate opens, as on a
    busy drive. Returns (gate, calls)."""
    gate, calls = threading.Event(), []

    def slow(data, rate, *a, **k):
        calls.append(len(data))
        gate.wait(20)
        return {80: 0.5}
    monkeypatch.setattr(destination, "cut_shares", slow)
    return gate, calls


def test_a_pressed_sleeping_sound_starts_before_its_whole_file_is_read(board, qapp,
                                                                       monkeypatch):
    """Release RAM, then a press: a 17 s sound took 5 s to start, as its cut shares read
    the whole file first. It starts without them, and has them by its next play."""
    process_events(qapp, lambda: "s1" in board.audio)
    board.cachectl.sleep_all()
    monkeypatch.setattr(board.engine, "_shares", {})
    monkeypatch.setattr(sharestore, "lookup", lambda data, rate: None)
    gate, calls = _slow_shares(monkeypatch)
    played = []
    monkeypatch.setattr(board.engine, "play", lambda sid, data, *a, **k: played.append(
        (sid, board.engine.cut_shares(sid, data))))   # (play asks for them too: no waiting)
    try:
        board.playctl.play("s1")
        process_events(qapp, lambda: bool(played))
        assert played == [("s1", {})] and not gate.is_set()
    finally:
        gate.set()
    process_events(qapp, lambda: "s1" in board.engine._shares)
    assert board.engine.cut_shares("s1", board.audio["s1"]) == {80: 0.5}
    assert len(calls) == 1


def test_waking_a_sound_keeps_its_saved_cut_shares(app_dir):
    """touch() sets a render's time, and the saved shares went by that time: every wake
    worked them out again."""
    library.store_cached("x", np.full((SR * 12, 2), 1000, np.int16))
    sharestore.remember(library.load_cached("x"), SR, {80: 0.25})
    os_time = library.cache_path("x").stat().st_mtime_ns
    time.sleep(0.02)
    cachelimit.touch("x")
    assert library.cache_path("x").stat().st_mtime_ns != os_time
    assert sharestore.lookup(library.load_cached("x"), SR) == {80: 0.25}


def test_touch_never_revives_the_shares_of_a_changed_file(app_dir):
    library.store_cached("x", np.full((SR * 12, 2), 1000, np.int16))
    sharestore.remember(library.load_cached("x"), SR, {80: 0.25})
    p = library.cache_path("x")
    os.utime(p, (1, 1))   # written again since
    cachelimit.touch("x")
    assert sharestore.lookup(library.load_cached("x"), SR) is None
