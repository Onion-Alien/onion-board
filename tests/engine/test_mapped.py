"""Long sounds stay on disk (engine.playback.mapped): mapped cache files, warmed before
they play, and deletes that cope with Windows refusing to remove a mapped file."""
import gc
import sys
import threading
import time

import numpy as np
import pytest
from conftest import process_events
from test_engine import engine_with
from test_mainwindow import window  # noqa: F401 - the real MainWindow, offscreen

from soundboard.sounds import library
from engine.playback import mapped
from soundboard.core.userdata import trash
from soundboard.sounds.library import (SR, SoundMeta, cache_path, load_cached, prune_cache,
                                       store_cached)
from enginemix import block, mix


@pytest.fixture
def map_all(monkeypatch):
    """Every cache file is mapped, however short."""
    monkeypatch.setattr(mapped, "MAP_MIN_BYTES", 0)


def song(seconds=2.0):
    t = np.arange(int(seconds * SR)) / SR
    x = 0.3 * np.sin(2 * np.pi * 220 * t)
    return np.stack([x, -x], 1).astype(np.float32)


def test_long_sounds_are_mapped_short_ones_read_in(app_dir, monkeypatch):
    monkeypatch.setattr(mapped, "MAP_MIN_BYTES", SR * 4)   # over a second is "long"
    monkeypatch.setattr(mapped, "RAM_BUDGET", 64 << 20)    # with room for short ones
    short = store_cached("short", song(0.5))
    long_ = store_cached("long", song(2.0))
    a, b = load_cached("short"), load_cached("long")
    assert not mapped.is_mapped(a) and np.array_equal(a, short)
    assert mapped.is_mapped(b) and np.array_equal(b, long_)
    assert type(b) is np.ndarray            # not np.memmap: no Python code per slice
    assert not b.flags.writeable            # nothing can scribble on the cache file


def test_short_sounds_stay_on_disk_until_pressed(app_dir, monkeypatch):
    """No RAM budget by default: a board's short sounds aren't all read in at start."""
    monkeypatch.setattr(mapped, "_held", 0)
    monkeypatch.setattr(mapped, "_counted", set())
    a = store_cached("a", song(0.2))
    b = load_cached("a")
    assert mapped.is_mapped(a) and mapped.is_mapped(b)
    assert mapped.held() == 0


def test_a_freed_sound_gives_back_its_ram_budget_however_it_went(app_dir, monkeypatch):
    """Any way a sound leaves RAM (removed, its effects applied again, Release RAM)
    gives its bytes back: only Release RAM and Lite did, so a few edits spent the budget
    for good and every later short sound was read from disk."""
    monkeypatch.setattr(mapped, "_held", 0)
    monkeypatch.setattr(mapped, "_counted", set())
    monkeypatch.setattr(mapped, "RAM_BUDGET", 200_000)
    monkeypatch.setattr(mapped, "MAP_MIN_BYTES", 500_000)
    a = store_cached("b1", song(0.5))   # ~96 KB in RAM
    assert not mapped.is_mapped(a)
    assert mapped.held() == a.nbytes
    assert mapped.adopt(a, cache_path("b1")) is a and mapped.held() == a.nbytes   # once
    del a
    gc.collect()
    assert mapped.held() == 0
    for _ in range(5):   # replaced over and over, as Edit sound does: never spent
        b = store_cached("b1", song(0.5))
        assert not mapped.is_mapped(b)
        c = load_cached("b1")
        assert not mapped.is_mapped(c)
        del b, c
    gc.collect()
    assert mapped.held() == 0


def test_warm_reads_a_mapped_sound_and_ignores_ram(app_dir, map_all):
    store_cached("w", song(3.0))
    d = load_cached("w")
    for frame in (0, SR, len(d) - 1, len(d) + 99, -5):
        mapped.warm(d, frame)                 # never raises, whatever the position
    mapped.warm(np.zeros((0, 2), np.int16))
    mapped.warm(np.zeros((10, 2), np.int16))


def test_a_mapped_sound_plays_the_same_as_one_in_ram(app_dir, map_all):
    store_cached("p", song(1.0))
    on_disk = load_cached("p")
    outs = []
    for data in (on_disk, np.array(on_disk)):
        e = engine_with("main")
        e.play("p", data, 1.0, start=0.25)
        assert e.seek("p", 0.5)
        out = np.zeros((480, 2), np.float32)
        mix(e, "main", out, 480)
        mix(e, "main", out, 480)
        outs.append(out.copy())
    assert np.abs(outs[0]).max() > 0.1 and np.array_equal(outs[0], outs[1])


def test_deleting_a_sound_whose_audio_is_still_held_doesnt_fail(app_dir, map_all):
    store_cached("x", song(1.0))
    store_cached("x", song(1.0), "fx1")
    held = load_cached("x")                    # e.g. a voice still fading out
    library.unlink_cache("x")                  # Windows refuses the mapped one: no error
    assert not cache_path("x", "fx1").exists()
    del held
    gc.collect()
    prune_cache(set())                         # later, once it's let go: at once,
    assert not cache_path("x").exists()        # not after the grace a new import gets


def test_replacing_a_mapped_cache_file_doesnt_fail(app_dir, map_all):
    store_cached("r", song(1.0))
    held = load_cached("r")
    out = store_cached("r", song(1.0))         # the same content again: kept in RAM
    assert np.array_equal(out, held)


def test_binning_a_sound_whose_audio_is_held_still_bins_it(app_dir, map_all):
    f = app_dir / "x.wav"
    f.write_bytes(b"")
    store_cached("b", song(1.0))
    held = load_cached("b")
    trash.put_sound(SoundMeta(id="b", name="B", file=str(f)), 0)
    assert [i.name for i in trash.items(trash.SOUND)] == ["B"]
    assert held.shape[0] == SR


def test_remove_undo_and_bin_with_mapped_sounds(window, qapp, map_all):  # noqa: F811
    window.audio.clear()
    window.soundctl._load_all()
    window.soundctl._load_thread.join(10)
    assert process_events(qapp, lambda: all(m.id in window.audio for m in window.cfg.sounds))
    assert all(mapped.is_mapped(window.audio[m.id]) for m in window.cfg.sounds)
    window.playctl.play("s1", now=True)
    window.rmctl.remove_sound("s1")
    window.rmctl.undo_remove()                         # undo keeps the mapped audio
    assert process_events(qapp, lambda: "s1" in window.audio)
    window.rmctl.remove_sound("s1")
    # undo's prepare thread (or a fading voice) may still hold the audio when the
    # removal finishes, as on a loaded CI runner: always so here
    held = window.rmctl._removed[-1][2]
    window.rmctl._finish_removals()                    # into the bin: the cache goes...
    window.rmctl._wait_bin()
    keep = library.cache_keep(window.soundctl._live_metas())
    del held

    def pruned():   # ...or, if it was refused, the next prune once it's let go
        gc.collect()
        prune_cache(keep)
        return not cache_path("s1").exists()
    assert process_events(qapp, pruned)
    assert [i.name for i in trash.items(trash.SOUND)]


def test_a_sound_cached_just_now_is_mapped_too(app_dir, map_all):
    x = song(1.0)
    out = store_cached("new", x)                # decoded, imported or rendered now
    assert mapped.is_mapped(out) and np.array_equal(out, library.to_int16(x))


@pytest.mark.skipif(sys.platform != "win32", reason="mmap.mmap holds the lock on Windows")
def test_a_long_sound_is_mapped_without_holding_pythons_lock(app_dir, map_all, monkeypatch):
    """On Windows mmap.mmap maps a file holding Python's lock, and mapping a song just
    added took up to half a second: the window froze. The cache is mapped through
    ctypes instead (no mmap.mmap), and is the same read-only array. Deleted while it's
    held, the file is gone at once and the array still has all of it."""
    import mmap

    class NoMmap(mmap.mmap):
        def __new__(cls, *a, **k):
            raise AssertionError("mapped with mmap.mmap")
    data = store_cached("s1", song())
    monkeypatch.setattr(mmap, "mmap", NoMmap)
    a = load_cached("s1")
    assert mapped.is_mapped(a) and mapped.is_mapped(a[5:9, 0])
    assert not a.flags.writeable
    assert np.array_equal(a, data)
    part = a[100:200]
    del a, data
    gc.collect()
    cache_path("s1").unlink()   # still held by `part`
    assert not cache_path("s1").exists()
    assert np.array_equal(part, library.to_int16(song())[100:200])
    other = store_cached("s1", song(1.0))   # its name is free for the new audio
    assert len(load_cached("s1")) == len(other)
    assert np.array_equal(part, library.to_int16(song())[100:200])


def test_a_file_ctypes_cant_map_falls_back_to_numpy(app_dir, map_all, monkeypatch):
    monkeypatch.setattr(mapped._View, "array", classmethod(
        lambda cls, p: (_ for _ in ()).throw(OSError("no"))))
    data = store_cached("s2", song())
    a = load_cached("s2")
    assert mapped.is_mapped(a) and np.array_equal(a, data)


def test_warm_and_prefetch_ask_for_minutes_not_the_whole_file(app_dir, map_all, monkeypatch):
    """A 2-hour song's whole file took 70 ms just to ask for, at every press and seek."""
    store_cached("long", song(3.0))
    d = load_cached("long")
    asked = []
    monkeypatch.setattr(mapped, "_prefetch", lambda _p, n, arr, _f: asked.append(
        [arr[i].NumberOfBytes for i in range(n)]))
    monkeypatch.setattr(mapped, "AHEAD_S", 1.0)
    mapped.warm(d, 0)
    assert asked[-1] == [SR * 4]                        # one second, not three
    mapped.prefetch(d, int(2.5 * SR), 1.0, wrap=True)   # a loop: the rest from the start
    assert asked[-1] == [SR // 2 * 4, SR // 2 * 4]
    mapped.prefetch(d, int(2.5 * SR), 1.0)              # a one-shot stops at its end
    assert asked[-1] == [SR // 2 * 4]
    mapped.prefetch(np.array(d), 0)                     # in RAM: nothing to ask for
    assert len(asked) == 3


def test_a_long_sound_playing_keeps_its_next_minutes_asked_for(app_dir, map_all, monkeypatch):
    from engine.playback import engine as E
    store_cached("long", song(3.0))
    d = load_cached("long")
    asked = []
    monkeypatch.setattr(mapped, "prefetch", lambda a, frame=0, *_a, **_k: asked.append(frame))
    monkeypatch.setattr(mapped, "AHEAD_S", 1.0)
    monkeypatch.setattr(E, "READ_AHEAD_EVERY_S", 0.01)
    e = engine_with("main")
    v = e.play("long", d, 1.0)
    assert e._ahead_on
    v.pos["main"] = 2 * SR                     # played on (or sought) past what was asked
    deadline = time.monotonic() + 5
    while 2 * SR not in asked and time.monotonic() < deadline:
        time.sleep(0.01)
    assert 2 * SR in asked
    e.stop_all()
    v.done.add("main")                         # finished: the thread lets go and parks
    while not e._ahead_idle and time.monotonic() < deadline:
        time.sleep(0.01)
    assert e._ahead_idle and e._ahead_on       # parked, kept for the next press


def test_the_read_ahead_goes_on_when_its_sleep_fails(app_dir, map_all, monkeypatch):
    """time.sleep raising OSError (Windows' timer) used to end the thread for good, and
    with _ahead_on left set it was never started again: a long song's later minutes
    were read by the audio thread itself."""
    import types

    from engine.playback import engine as E

    def sleep(_s):
        raise OSError("timer")

    clock = types.SimpleNamespace(**{k: getattr(time, k) for k in dir(time)
                                     if not k.startswith("_")})
    clock.sleep = sleep
    store_cached("long", song(3.0))
    d = load_cached("long")
    asked = []
    monkeypatch.setattr(mapped, "prefetch", lambda a, frame=0, *_a, **_k: asked.append(frame))
    monkeypatch.setattr(mapped, "AHEAD_S", 1.0)
    monkeypatch.setattr(E, "READ_AHEAD_EVERY_S", 0.01)
    monkeypatch.setattr(E, "time", clock)
    e = engine_with("main")
    v = e.play("long", d, 1.0)
    deadline = time.monotonic() + 5
    while 0 not in asked and time.monotonic() < deadline:
        time.sleep(0.01)
    v.pos["main"] = 2 * SR                     # the next round, after a failed sleep
    while 2 * SR not in asked and time.monotonic() < deadline:
        time.sleep(0.01)
    assert 2 * SR in asked
    e.stop_all()
    v.done.add("main")
    while not e._ahead_idle and time.monotonic() < deadline:
        time.sleep(0.01)
    assert e._ahead_idle and e._ahead_on       # parked, kept for the next press


def test_a_very_long_sound_is_never_copied_at_another_rate(app_dir, map_all, monkeypatch):
    """It plays from the source (a 2-hour song's copy took 17 s and 1.2 GB), and now any
    sound does: the lane plays at 48 kHz and the device converts."""
    from engine.playback import engine as E
    store_cached("long", song(3.0))
    d = load_cached("long")
    e = engine_with("main")
    e.rates["main"] = 44100
    monkeypatch.setattr(E, "NO_COPY_S", 2.0)
    copies = []
    monkeypatch.setattr(e, "_resample_soon", lambda *a: copies.append(a))
    v = e.play("long", d, 1.0)
    assert not copies and v.step["main"] == SR / 44100
    monkeypatch.setattr(E, "NO_COPY_S", 5.0)   # shorter than that: still no copy
    e.play("long", d, 1.0)
    assert not copies


def test_touch_reads_the_next_seconds_and_wraps_a_loop(app_dir, map_all, monkeypatch):
    """A prefetch only fills the file cache, which a PC short of memory hands to other
    programs again: the read-ahead reads the next seconds in itself (GIL released)."""
    store_cached("long", song(3.0))
    d = load_cached("long")
    read = []
    real = mapped.ctypes.memmove
    monkeypatch.setattr(mapped.ctypes, "memmove",
                        lambda dst, src, n: (read.append((src, n)), real(dst, src, n))[1])
    base = d.ctypes.data
    mapped.touch(d, 0, 2.0)                       # two seconds, a second at a time
    assert [s - base for s, _ in read] == [0, SR * 4] and sum(n for _, n in read) == 2 * SR * 4
    read.clear()
    mapped.touch(d, int(2.5 * SR), 1.0, wrap=True)   # a loop: the rest from the start
    assert [(s - base, n) for s, n in read] == [(int(2.5 * SR) * 4, SR // 2 * 4), (0, SR // 2 * 4)]
    read.clear()
    mapped.touch(d, int(2.5 * SR), 1.0)           # a one-shot stops at its end
    assert sum(n for _, n in read) == SR // 2 * 4
    read.clear()
    mapped.touch(np.array(d), 0)                  # in RAM: nothing to read
    assert not read


def test_the_read_ahead_reads_the_next_seconds_every_round(app_dir, map_all, monkeypatch):
    from engine.playback import engine as E
    store_cached("long", song(3.0))
    d = load_cached("long")
    touched = []
    monkeypatch.setattr(mapped, "touch", lambda a, frame=0, *_a, **_k: touched.append(frame))
    monkeypatch.setattr(E, "READ_AHEAD_EVERY_S", 0.01)
    e = engine_with("main")
    v = e.play("long", d, 1.0)
    deadline = time.monotonic() + 5
    while touched.count(0) < 3 and time.monotonic() < deadline:   # every round, not once
        time.sleep(0.01)
    assert touched.count(0) >= 3
    v.pos["main"] = SR
    while SR not in touched and time.monotonic() < deadline:
        time.sleep(0.01)
    assert SR in touched
    e.stop_all()
    v.done.add("main")


def test_a_slow_disk_never_holds_up_the_press(app_dir, map_all, monkeypatch):
    """Reading a mapped sound's first second in ran on the pressing (UI) thread: a slow
    or sleeping disk froze the window for up to two minutes. Now the press waits only a
    moment, and the sound stays silent until its first second is in."""
    store_cached("slow", song(2.0))
    d = load_cached("slow")
    gate = threading.Event()
    real = mapped.warm

    def slow_warm(a, frame=0):
        gate.wait(10)                          # the disk taking its time
        real(a, frame)

    monkeypatch.setattr(mapped, "warm", slow_warm)
    e = engine_with("main")
    t0 = time.monotonic()
    v = e.play("slow", d, 1.0)
    assert time.monotonic() - t0 < 2           # not the disk's ten seconds
    assert v is not None and v.warm is not None and not v.warm.done
    out = block(e, "main", 256)
    assert not out.any() and v.pos["main"] == 0   # held silent where it is
    assert e.seek("slow", 0.5)                 # a seek while it's still reading: no wait
    assert time.monotonic() - t0 < 4
    gate.set()
    assert v.warm.wait(5)
    block(e, "main", 256)                     # in now: it plays from the seek
    assert block(e, "main", 256).any() and v.pos["main"] > SR // 2
    e.stop_all()


def test_a_quick_disk_plays_at_once(app_dir, map_all):
    store_cached("quick", song(2.0))
    e = engine_with("main")
    v = e.play("quick", load_cached("quick"), 1.0)
    assert v.warm is None                      # read in within the wait: nothing held
    assert block(e, "main", 256).any()
    e.stop_all()


def test_presses_start_no_new_threads(app_dir, map_all, monkeypatch):
    """A press runs on the UI or hotkey thread, where starting a thread waits until it
    runs (10 s to 2 min on a PC short of memory). Warming, the read-ahead and a copy at
    the device's rate go to threads kept from the first press on."""
    import _thread
    from engine.playback import engine as E
    store_cached("long", song(3.0))
    d = load_cached("long")
    monkeypatch.setattr(E, "READ_AHEAD_EVERY_S", 0.01)
    e = engine_with("main")
    e.stop_all()
    v = e.play("long", d, 1.0)                 # the first press may start them
    v.done.add("main")
    deadline = time.monotonic() + 5
    while not e._ahead_idle and time.monotonic() < deadline:
        time.sleep(0.01)
    started = []
    real_start = _thread.start_new_thread
    monkeypatch.setattr(_thread, "start_new_thread",
                        lambda *a, **k: started.append(a) or real_start(*a, **k))
    monkeypatch.setattr(threading.Thread, "start", lambda self: started.append(self))
    for _ in range(5):
        v = e.play("long", d, 1.0)
        assert v is not None
        e.seek("long", 0.5)
        v.done.add("main")
    assert started == []
    v = e.play("long", d, 1.0)                 # and the parked read-ahead wakes for it
    v.pos["main"] = 2 * SR
    while e._ahead_idle and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not e._ahead_idle
    e.stop_all()
    v.done.add("main")
