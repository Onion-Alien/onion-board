"""The native playback engine (engine/native/engine/obengine.cpp, engine/playback/nativeengine.py,
engine/playback/enginenative.py).

The DLL's lanes are checked offline (a pulled lane: ob_eng_render, no device) and on
miniaudio's null backend (a timer, no sound card): these need the DLL built
(tools/buildtools/build_engine.py) and skip elsewhere. The chain's stages are checked
on their own in tests/engine/test_mixnative.py, test_eq.py and test_destination.py; here, a busy
output's whole chain is held to what it must give. The engine's routing (which output a
lane plays, and handing one back to Python) is checked everywhere with a stand-in."""
from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time

import numpy as np
import pytest

from engine.playback import engine as engmod
from engine.playback import enginedevices, nativeengine, openwhy
from engine.playback.engine import SR, Engine
from engine.playback.engineparts import loop_xf, span
from engine.mic import destination


LIBS = nativeengine.load() if nativeengine._path().is_file() else None
needs_dll = pytest.mark.skipif(LIBS is None, reason="obengine isn't built here")
SEND, HEAR, STREAM = nativeengine.LANE_SEND, nativeengine.LANE_HEAR, nativeengine.LANE_STREAM
B = 480


def tone(seconds=0.5, f=440.0, amp=0.5):
    t = np.arange(int(seconds * SR)) / SR
    return (np.stack([np.sin(2 * np.pi * f * t)] * 2, 1) * amp).astype(np.float32)


def music(seconds=1.0, amp=0.25, seed=1):
    """Something with bass, width and out-of-phase parts: every stage has work to do."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * SR)) / SR
    l_ = np.sin(2 * np.pi * 55 * t) * 0.9 + 0.3 * rng.standard_normal(len(t))
    r_ = np.sin(2 * np.pi * 55 * t + 1.3) * 0.9 - 0.2 * rng.standard_normal(len(t))
    return (np.stack([l_, r_], 1) * amp).astype(np.float32)


def heard(n, lane=HEAR):
    """A pulled lane, heard from its first block."""
    n.pull(lane)
    n.active(lane, True)
    n.render(lane, B)   # (its 10 ms fade in)
    return n


@pytest.fixture
def nat():
    """The DLL with the headphones' lane pulled (its mix runs on the test's thread) and
    heard, cleared after."""
    n = nativeengine.NativeEngine(LIBS)
    n.close()
    yield heard(n)
    n.close()


def settle(n, lane=HEAR):
    """A block so queued commands are applied."""
    return n.render(lane, 1)


def test_a_missing_dll_isnt_loaded(tmp_path, monkeypatch):
    monkeypatch.setattr(nativeengine, "FAULT", "")   # put back after: a later test's window
    monkeypatch.setattr(nativeengine, "_WHY", None)   # would count it as this PC's
    assert nativeengine.load(tmp_path / "nothing.dll") is None


def test_playable_only_takes_what_it_can_read_in_place():
    assert nativeengine.playable(tone())
    assert nativeengine.playable((tone() * 30000).astype(np.int16))
    assert not nativeengine.playable(tone()[:, 0])                  # mono
    assert not nativeengine.playable(tone().astype(np.float64))
    assert not nativeengine.playable(np.asfortranarray(tone()))
    assert not nativeengine.playable(tone()[::2])                   # not contiguous
    assert not nativeengine.playable(np.zeros((0, 2), np.float32))


def test_sections_are_divided_by_a0():
    s = nativeengine.sos([[2.0, 4.0, 6.0, 2.0, 1.0, 0.5]])
    assert s.n == 1 and list(s.c[0]) == [1.0, 2.0, 3.0, 0.5, 0.25]
    assert nativeengine.sos(None).n == 0
    with pytest.raises(ValueError):
        nativeengine.sos(np.ones((9, 6)))


@needs_dll
def test_the_settings_block_matches_the_dll():
    assert LIBS[1].ob_eng_params_size() == nativeengine.ctypes.sizeof(nativeengine.Params)
    assert LIBS[1].ob_eng_lanes() == nativeengine.NLANES
    assert LIBS[1].ob_eng_max_aux() == nativeengine.MAX_AUX


@needs_dll
def test_the_counters_count(nat):
    c = nat.counters()
    assert set(c) == set(nat.COUNTERS)
    assert c["lanes_made"] >= c["lanes_open"] >= 1 and c["big_blocks"] >= 1
    assert c["big_bytes"] > 0
    k = nat.lane_counters(HEAR)
    assert k["mode"] == 2 and len(k["callback_us"]) == nat.CALLBACK_BINS
    late = k["late_callbacks"]  # lane counters survive a previous device closing
    before = sum(k["callback_us"])
    nat.render(HEAR, B)
    nat.render(HEAR, B)
    k = nat.lane_counters(HEAR)
    assert sum(k["callback_us"]) == before + 2
    assert k["callback_max_ns"] > 0
    assert k["late_callbacks"] == late   # a pulled lane is never late
    # a sound at a speed of its own, read faster: its filter made once, then kept
    misses = k["aa_misses"]
    nat.play(HEAR, tone(), 1.0, speed=1.5)
    for _ in range(4):
        nat.render(HEAR, B)
    assert nat.lane_counters(HEAR)["aa_misses"] == misses + 1


# ------------------------------------------------------------------- Also play on

COPY = nativeengine.LANE_COPY


@needs_dll
def test_also_play_on_gets_what_the_send_lane_plays(nat):
    """A copy lane (enginenative.NativeCopy) has nothing on it but what the send lane plays,
    handed over in C++ as the send lane makes it: the same samples, a ring's lead later."""
    heard(nat, SEND)
    heard(nat, COPY)
    nat.params(COPY, nativeengine.Params(sent=1.0))
    nat.params(SEND, nativeengine.Params(copies=1, limiter=0))
    x = tone(0.3, amp=0.3)
    nat.play(SEND, x, 1.0)
    sent, got = [], []
    for _ in range(25):   # (block for block, as the two devices' threads would)
        sent.append(nat.render(SEND, B))
        got.append(nat.render(COPY, B))
    sent, got = np.concatenate(sent), np.concatenate(got)
    # (the ring keeps a lead, and fades in at its start): where the copy lines up
    lag = min(range(0, 2400), key=lambda k: float(np.abs(got[k + 2400:k + 4800, 0]
                                                          - sent[2400:4800, 0]).max()))
    np.testing.assert_allclose(got[lag + 2400:lag + 9600], sent[2400:9600], atol=1e-6)
    nat.params(SEND, nativeengine.Params(copies=0, limiter=0))   # taken off: nothing more
    for _ in range(40):
        nat.render(SEND, B)
        y = nat.render(COPY, B)
    assert np.abs(y).max() < 1e-6


@needs_dll
def test_a_native_copy_opens_plays_and_closes(nat):
    from engine.playback.enginenative import NativeCopy
    nat.pull(SEND)
    a = NativeCopy(nat, "first", null=True)
    b = NativeCopy(nat, "second", null=True)
    assert (a.lane, b.lane) == (COPY, COPY + 1)
    deadline = time.monotonic() + 2
    while not nat.alive(a.lane) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert time.monotonic() - a.last_cb < 1.0
    a.write(tone(0.05))   # Python's own send mix: into its ring
    assert nat.ring_stats(a.lane, nativeengine.RING_SENT)[2] >= 0
    a.close()
    assert not nat.is_open(COPY) and a.last_cb == 0.0
    c = NativeCopy(nat, "third", null=True)
    assert c.lane == COPY   # (a freed lane is used again)
    b.close()
    c.close()


@needs_dll
def test_more_copies_than_lanes_are_refused(nat):
    from engine.playback.enginenative import NativeCopy
    held = [NativeCopy(nat, f"c{k}", null=True) for k in range(nativeengine.MAX_COPIES)]
    with pytest.raises(RuntimeError):
        NativeCopy(nat, "one too many", null=True)
    for c in held:
        c.close()


# ------------------------------------------------------------------- the mix

@needs_dll
def test_plays_a_sound_as_it_is(nat):
    x = tone()
    assert nat.play(HEAR, x, 0.5)
    y = nat.render(HEAR, 4800)
    np.testing.assert_allclose(y, x[:4800] * 0.5, atol=1e-6)
    assert nat.voices(HEAR) == 1
    assert nat.peak(HEAR) == pytest.approx(float(np.abs(y).max()))


@needs_dll
def test_int16_is_scaled_like_the_python_render(nat):
    x = (tone() * 32767).astype(np.int16)
    nat.play(HEAR, x, 1.0)
    y = nat.render(HEAR, 480)
    np.testing.assert_allclose(y, x[:480].astype(np.float32) / 32767.0, atol=1e-6)


@needs_dll
def test_a_one_shot_ends_and_lets_go(nat):
    x = tone(0.05)
    nat.play(HEAR, x, 1.0)
    y = nat.render(HEAR, len(x) + 480)
    np.testing.assert_allclose(y[:len(x)], x, atol=1e-6)
    assert not y[len(x):].any()
    assert nat.voices(HEAR) == 0


@needs_dll
def test_a_loop_wraps_like_the_python_render(nat):
    x = tone(0.1, f=333.0)
    nat.play(HEAR, x, 1.0, loop=True)
    n = 3 * len(x) + 123
    y = nat.render(HEAR, n)
    want = span(x, 0, n, True, loop_xf(len(x), SR))
    np.testing.assert_allclose(y, want, atol=1e-5)


@needs_dll
def test_fade_in_starts_silent(nat):
    nat.play(HEAR, np.full((SR, 2), 0.5, np.float32), 1.0, fade_in=0.1)
    y = nat.render(HEAR, SR // 5)
    assert y[0, 0] < 0.001
    assert y[SR // 20, 0] == pytest.approx(0.25, abs=0.01)   # half way up
    assert y[-1, 0] == pytest.approx(0.5, abs=1e-5)


@needs_dll
def test_stop_fades_out_then_frees_the_voice(nat):
    h = nat.play(HEAR, np.full((SR, 2), 0.5, np.float32), 1.0, loop=True)
    nat.render(HEAR, 480)
    nat.stop(HEAR, h, 0.02)
    y = nat.render(HEAR, SR // 10)
    assert y[0, 0] > 0.4 and not y[int(0.03 * SR):].any()
    assert nat.voices(HEAR) == 0


@needs_dll
def test_stop_all_and_kill(nat):
    a = nat.play(HEAR, tone(), 1.0, loop=True)
    nat.play(HEAR, tone(f=550), 1.0, loop=True)
    settle(nat)
    assert nat.voices(HEAR) == 2
    assert nat.kill(HEAR, a)
    nat.render(HEAR, SR // 20)
    assert nat.voices(HEAR) == 1
    nat.stop_all()
    nat.render(HEAR, SR // 20)
    assert nat.voices(HEAR) == 0


@needs_dll
def test_pause_holds_its_place(nat):
    ramp = np.repeat(np.linspace(0, 1, SR, dtype=np.float32)[:, None], 2, 1)
    h = nat.play(HEAR, ramp, 1.0)
    nat.render(HEAR, 4800)
    nat.pause(HEAR, h, True)
    nat.render(HEAR, 4800)               # fades out over 10 ms, then holds
    assert not nat.render(HEAR, 480).any()
    nat.pause(HEAR, h, False)
    y = nat.render(HEAR, 4800)
    # it went on from where it stopped (the end of the piece it faded out in: the lane
    # runs a block in pieces of 512), not from where it would be by now
    assert y[-1, 0] == pytest.approx((2 * 4800 + 512) / SR, abs=0.002)


@needs_dll
def test_started_paused_waits_where_it_is(nat):
    ramp = np.repeat(np.linspace(0, 1, SR, dtype=np.float32)[:, None], 2, 1)
    h = nat.play(HEAR, ramp, 1.0, start=SR // 2, paused=True)
    assert not nat.render(HEAR, 4800).any()
    nat.pause(HEAR, h, False)
    y = nat.render(HEAR, 4800)
    assert y[-1, 0] == pytest.approx(0.5 + 4800 / SR, abs=0.002)


@needs_dll
def test_seek_gain_and_speed(nat):
    ramp = np.repeat(np.linspace(0, 1, SR, dtype=np.float32)[:, None], 2, 1)
    h = nat.play(HEAR, ramp, 1.0)
    settle(nat)
    nat.seek(HEAR, h, 0.5)
    y = nat.render(HEAR, 960)
    assert y[-1, 0] == pytest.approx(0.5 + 960 / SR, abs=0.002)
    nat.gain(HEAR, h, 0.5)
    y = nat.render(HEAR, 480)
    assert y[-1, 0] == pytest.approx(0.5 * (0.5 + 1441 / SR), abs=0.002)
    nat.speed(HEAR, h, 2.0)
    a = nat.render(HEAR, 480)[-1, 0]
    b = nat.render(HEAR, 480)[-1, 0]
    assert (b - a) == pytest.approx(0.5 * 960 / SR, abs=1e-4)


@needs_dll
def test_output_volume_and_full_scale(nat):
    nat.play(HEAR, np.full((SR, 2), 0.8, np.float32), 1.0)
    nat.params(HEAR, nativeengine.Params(out=0.5))
    y = nat.render(HEAR, 960)
    assert y[-1, 0] == pytest.approx(0.4, abs=1e-5)
    nat.params(HEAR, nativeengine.Params(out=4.0))
    y = nat.render(HEAR, 960)
    assert y[-1, 0] == 1.0                    # held inside full scale, never past it


@needs_dll
def test_not_heard_is_silent_but_keeps_going(nat):
    ramp = np.repeat(np.linspace(0, 1, SR, dtype=np.float32)[:, None], 2, 1)
    nat.play(HEAR, ramp, 1.0)
    nat.active(HEAR, False)
    y = nat.render(HEAR, 4800)
    assert y[100, 0] > 0 and not y[480:].any()   # faded out over 10 ms
    nat.active(HEAR, True)
    y = nat.render(HEAR, 960)
    assert y[-1, 0] == pytest.approx(5760 / SR, abs=0.002)   # it kept its place


@needs_dll
def test_bad_calls_are_refused(nat):
    x = tone()
    h = nat.hold
    assert not h.ob_eng_play(HEAR, 0, 0, 1.0, 0, 0, 0.0, 0.0, 1.0)          # handle 0
    assert not h.ob_eng_play(HEAR, 1, -1, 1.0, 0, 0, 0.0, 0.0, 1.0)         # no such sound
    assert not h.ob_eng_play(HEAR, 1, 0, float("nan"), 0, 0, 0.0, 0.0, 1.0)
    assert not h.ob_eng_play(HEAR, 1, 0, 1.0, 0, 0, 0.0, 0.0, 9.0)          # speed
    assert not h.ob_eng_play(HEAR, 1, 0, 1.0, 0, -5, 0.0, 0.0, 1.0)         # start
    assert not h.ob_eng_play(nativeengine.NLANES, 1, 0, 1.0, 0, 0, 0.0, 0.0, 1.0)             # lane
    assert h.ob_eng_load(None, 10, 0) == -1
    assert h.ob_eng_load(x.ctypes.data, 0, 0) == -1
    assert h.ob_eng_load(x.ctypes.data, 10, 7) == -1
    assert not h.ob_eng_seek(HEAR, 5, float("inf"))
    assert not h.ob_eng_kill(HEAR, 0)
    assert h.ob_eng_state(5000) == -1
    assert h.ob_eng_open(nativeengine.NLANES + 2, None, None, 0, 1, 10, 0) == -1
    assert not h.ob_eng_write(HEAR, 99, x.ctypes.data, 10)
    assert not h.ob_eng_params(HEAR, None, 4)
    p = nativeengine.Params()
    assert not h.ob_eng_params(HEAR, nativeengine.ctypes.byref(p), 8)       # wrong size
    p.eq.n = 99
    assert not h.ob_eng_params(HEAR, nativeengine.ctypes.byref(p),
                               nativeengine.ctypes.sizeof(p))
    nan = nativeengine.Params(out=float("nan"), sounds=float("inf"))
    nat.params(HEAR, nan)                     # taken, as silence
    assert not nat.render(HEAR, 480).any()
    with pytest.raises(RuntimeError):
        nat.render(SEND, 480)                 # not pulled


@needs_dll
def test_a_played_on_sound_is_let_go_of(nat, clock):
    x = tone(0.02)
    nat.play(HEAR, x, 1.0)
    nat.render(HEAR, SR // 10)
    assert nat.held() == 1
    clock.ahead(nativeengine.IDLE_S + 1)
    nat._reap()                    # asks the audio thread to unload it
    settle(nat)                    # ...which it does
    clock.ahead(1)
    nat._reap()
    assert nat.held() == 0


@needs_dll
def test_what_no_lane_plays_is_let_go_of_without_another_press(nat, clock):
    """The watchdog's tidy() unloads and forgets what was played on long ago: its memory
    doesn't wait for the next press."""
    nat.play(HEAR, tone(0.02), 1.0)
    nat.render(HEAR, SR // 10)
    clock.ahead(nativeengine.IDLE_S + 1)
    nat.tidy()                     # asks the lane to unload it
    settle(nat)
    clock.ahead(1)
    nat.tidy()
    assert nat.held() == 0


@needs_dll
def test_a_sound_played_lately_is_let_go_of_when_asked(nat, clock):
    """Saving over a sound's file waits for the engine to let go of it: not IDLE_S (30 s)
    after its last press, and never while something plays it."""
    nat.play(HEAR, tone(0.02), 1.0)
    nat.play(HEAR, tone(5.0), 1.0)
    nat.render(HEAR, SR // 10)     # the short one is over, the long one plays on

    def look():
        clock.ahead(1)
        nat.tidy()
        settle(nat)
    look(), look()
    assert nat.held() == 2         # (kept for the next press)
    for _ in range(3):             # asked over and over, as the save does
        nat.let_go_soon()
        look()
    assert nat.held() == 1 and nat.render(HEAR, 480).any()


@needs_dll
def test_a_sound_is_let_go_of_only_once_every_lane_has(nat, clock):
    heard(nat, SEND)
    x = tone(0.02)
    nat.play(HEAR, x, 1.0)
    nat.play(SEND, x, 1.0)
    nat.render(HEAR, SR // 10)
    nat.render(SEND, SR // 10)
    clock.ahead(nativeengine.IDLE_S + 1)
    nat._reap()
    settle(nat, HEAR)              # one lane let go: not yet
    clock.ahead(1)
    nat._reap()
    assert nat.held() == 1
    settle(nat, SEND)              # both
    clock.ahead(1)
    nat._reap()
    assert nat.held() == 0


@needs_dll
def test_a_sound_a_stalled_lane_still_holds_plays_again(nat, clock):
    """A lane that stopped mixing (a device unplugged or asleep) never applies an unload:
    the pad still plays everywhere else (loaded afresh), and no more are let go meanwhile."""
    heard(nat, SEND)
    x, y = tone(0.02), tone(0.02, 880.0)
    for lane in (HEAR, SEND):
        nat.play(lane, x, 1.0)
        nat.play(lane, y, 1.0)
        nat.render(lane, SR // 10)
    clock.ahead(nativeengine.IDLE_S + 1)
    nat._reap()                    # both asked to go; SEND (stalled) never takes it
    settle(nat, HEAR)
    assert nat.play(HEAR, x, 1.0)  # (was refused: the pad stayed silent)
    assert nat.render(HEAR, 480).any()
    clock.ahead(1)
    nat._reap()
    assert nat.held() == 3         # x twice (old and new), y once; the new x not let go
    settle(nat, SEND)              # SEND mixes again: the old ones go
    clock.ahead(1)
    nat._reap()
    assert not nat._leaving


@needs_dll
def test_a_sound_let_go_of_just_as_the_last_lane_closes_isnt_kept(nat, clock):
    """The watchdog's look came while another thread closed the lane: its queue was emptied
    a moment before the unload went into it, and the sound (and every one after it) stayed
    in memory till the lane opened again."""
    real, waiting = nat.hold, []

    class Late:   # (an unload that stays in the closed lane's queue)
        def __getattr__(self, name):
            return getattr(real, name)

        def ob_eng_unload(self, sid):
            waiting.append(sid)
            return 1

        def ob_eng_close(self, lane):
            for sid in waiting:
                real.ob_eng_unload(sid)
            real.ob_eng_close(lane)

    class Closing:
        def __getattr__(self, name):
            return getattr(real, name)

        def ob_eng_close(self, lane):
            real.ob_eng_close(lane)
            clock.ahead(1)
            nat.tidy()
    nat.play(HEAR, tone(0.02), 1.0)
    nat.render(HEAR, SR // 10)
    nat.hold, nat.lib = Late(), Closing()
    nat.close(HEAR)
    nat.hold, nat.lib = LIBS[1], LIBS[0]
    assert waiting and nat.held() == 0


def _long_ago(n, seconds=2.0):
    for e in n._sounds.values():
        if e[2] >= 0:
            e[2] -= seconds


@needs_dll
def test_a_preview_just_pressed_isnt_let_go_of_before_its_lane_plays_it(nat):
    """Its lane counts it as playing only from its next block: a look in between mustn't
    unload it (that would cut it off)."""
    h = nat.play(HEAR, tone(), 1.0, preview=True)
    nat._reaped = 0.0
    nat._reap()
    assert nat.render(HEAR, 480).any() and nat.voices(HEAR) == 1
    _long_ago(nat)                 # playing: its lane holds it
    nat._reaped = 0.0
    nat._reap()
    assert nat.render(HEAR, 480).any() and h


@needs_dll
def test_a_stalled_lane_holds_back_the_previews_unloads_till_it_mixes(nat):
    """A lane that stopped mixing keeps every unload from finishing: the next previews stay
    loaded (pressed again, they play the same copy) and go once it mixes again."""
    heard(nat, SEND)
    p, q = tone(0.02), tone(0.02, 880.0)
    nat.play(HEAR, p, 1.0, preview=True)
    nat.render(HEAR, SR // 10)
    _long_ago(nat)
    nat._reaped = 0.0
    nat._reap()                    # p asked to go; SEND (stalled) never takes it
    settle(nat, HEAR)
    nat.play(HEAR, q, 1.0, preview=True)
    nat.render(HEAR, SR // 10)
    _long_ago(nat)
    nat._reaped = 0.0
    nat._reap()                    # p still held: q isn't asked
    sid = nat._sounds[id(q)][1]
    assert nat._sounds[id(q)][2] >= 0
    assert nat.play(HEAR, q, 1.0, preview=True) and nat._sounds[id(q)][1] == sid
    nat.render(HEAR, SR // 10)
    settle(nat, SEND)              # SEND mixes again: p goes, then q
    nat._reaped = 0.0
    nat._reap()
    assert id(p) not in nat._sounds and not nat._leaving
    _long_ago(nat)
    nat._reaped = 0.0
    nat._reap()
    settle(nat, HEAR)
    settle(nat, SEND)
    nat._reaped = 0.0
    nat._reap()
    assert nat.held() == 0


@needs_dll
def test_a_take_holds_only_what_came(nat):
    """A recording keeps every block take() hands back: each its own few frames, not a
    view into a 128 KB buffer."""
    nat.params(HEAR, nativeengine.Params(take=1))
    nat.play(HEAR, tone(), 1.0)
    nat.render(HEAR, B)
    a, b = nat.take(HEAR), nat.take(HEAR)
    nat.render(HEAR, B)
    c = nat.take(HEAR)
    assert len(a) == B and len(b) == 0 and len(c) == B
    assert a.base is None and a.nbytes == B * 8 and not np.shares_memory(a, c)


@needs_dll
def test_a_staged_sound_stopped_before_its_stage_came_is_never_heard(nat):
    """A sound with its own live stage waits (silent) for it; stopped meanwhile, it goes
    without a sound (it once played its fade-out when the wait ran out, ~0.5 s later)."""
    h = nat.play(HEAR, tone(2.0), 1.0, staged=True, fade_out=0.05)
    assert h
    assert not nat.render(HEAR, 4 * 480).any()   # waiting: its stage never comes here
    nat.stop(HEAR, h, 0.05)
    assert not nat.render(HEAR, 80 * 480).any()
    assert nat.voices(HEAR) == 0


@needs_dll
def test_closing_every_lane_lets_go_of_everything(nat):
    nat.play(HEAR, tone(), 1.0, loop=True)
    settle(nat)
    nat.close()
    assert nat.held() == 0 and nat.voices(HEAR) == 0
    assert not nat.play(HEAR, tone(), 1.0)    # closed: nothing taken


@needs_dll
def test_lanes_are_their_own(nat):
    heard(nat, SEND)
    nat.play(HEAR, tone(), 1.0)
    assert nat.render(HEAR, 480).any()
    assert not nat.render(SEND, 480).any()


@needs_dll
def test_plays_on_the_null_backend_and_survives_closing_mid_sound():
    n = nativeengine.NativeEngine(LIBS)
    try:
        for _ in range(3):
            for lane in (SEND, HEAR, STREAM):
                assert n.open(lane, None, null=True) and n.alive(lane)
                n.active(lane, True)
            epoch = list(n.epoch)
            for k in range(8):
                for lane in (SEND, HEAR, STREAM):
                    assert n.play(lane, tone(f=200 + 50 * k), 0.2, loop=k % 2 == 0)
            n.write(SEND, nativeengine.RING_MIC, tone(0.1))
            t = time.monotonic() + 5
            while min(n.stats(k)[0] for k in range(3)) < 20 and time.monotonic() < t:
                time.sleep(0.01)
            assert min(n.stats(k)[0] for k in range(3)) >= 20   # each its own thread
            n.close()                      # sounds still playing
            assert not any(n.alive(k) for k in range(3)) and n.held() == 0
            assert all(a != b for a, b in zip(n.epoch, epoch))
    finally:
        n.close()


@needs_dll
def test_an_unknown_device_is_refused():
    import sounddevice as sd
    try:
        outputs = [d for d in sd.query_devices() if d["max_output_channels"] > 0]
    except Exception:
        outputs = []
    if not outputs:   # (miniaudio falls back to its null device with no sound card)
        pytest.skip("no output device on this machine")
    import inspect
    n = nativeengine.NativeEngine(LIBS)
    real_open = inspect.unwrap(nativeengine.NativeEngine.open)   # (conftest opens null devices)
    try:
        assert not real_open(n, HEAR, "no such device anywhere 1234567890")
        assert n.device[HEAR] is None and not n.play(HEAR, tone(), 1.0)
    finally:
        n.close()


# ------------------------------------------------------------------- pushed sources


@needs_dll
@pytest.mark.parametrize("ring,normal", [(nativeengine.RING_MIC, 2), (nativeengine.RING_SENT, 3)])
def test_mic_backlog_clears_even_with_matching_clocks(nat, ring, normal):
    """A brief stall leaves three extra blocks, then both devices run in lockstep."""
    nat.params(HEAR, nativeengine.Params(mic=1.0, mic_on=1, sent=1.0))
    block = np.full((B, 2), 0.25, np.float32)
    for _ in range(normal + 3):
        nat.write(HEAR, ring, block)
    for _ in range(1200):
        nat.write(HEAR, ring, block)
        assert nat.render(HEAR, B)[-1, 0] > 0.1
    under, over, left = nat.ring_stats(HEAR, ring)
    assert (under, over) == (0, 0)
    assert (normal - 0.5) * B <= left <= normal * B


@needs_dll
def test_paired_mic_blocks_keep_their_normal_cushion(nat):
    """Writing twice every other callback is jitter, not a growing queue."""
    ring = nativeengine.RING_MIC
    pair = tone(0.02)
    nat.write(HEAR, ring, pair)
    for _ in range(250):
        nat.write(HEAR, ring, pair)
        nat.render(HEAR, B)
        nat.render(HEAR, B)
    assert nat.ring_stats(HEAR, ring) == (0, 0, 2 * B)


@needs_dll
def test_a_ring_run_dry_fades_and_grows_its_cushion(nat):
    nat.params(HEAR, nativeengine.Params(radio=1.0))
    x = np.full((int(0.2 * SR), 2), 0.5, np.float32)
    nat.write(HEAR, nativeengine.RING_RADIO, x)
    while nat.ring_stats(HEAR, nativeengine.RING_RADIO)[2] > B:
        nat.render(HEAR, B)
    y = nat.render(HEAR, B)
    assert nat.ring_stats(HEAR, nativeengine.RING_RADIO)[0] == 1     # ran dry once
    assert y[0, 0] > 0.3 and y[-1, 0] == 0.0                         # faded, no edge


@needs_dll
def test_a_ring_too_far_behind_skips_ahead(nat):
    nat.params(HEAR, nativeengine.Params(radio=1.0))
    nat.write(HEAR, nativeengine.RING_RADIO, np.full((int(0.7 * SR), 2), 0.1, np.float32))
    nat.render(HEAR, B)
    assert nat.ring_stats(HEAR, nativeengine.RING_RADIO)[1] == 1


@needs_dll
def test_a_ring_follows_a_slow_writer_without_running_dry(nat):
    """A program's clock 0.5 % slower than the output's: the reader slows down to match."""
    nat.params(HEAR, nativeengine.Params(aux=[1.0] + [0.0] * (nativeengine.MAX_AUX - 1)))
    t, k = 0.0, 0
    for _ in range(3000):                 # 30 s
        t += B * 0.995
        n = int(t) - k
        k += n
        nat.write(HEAR, nativeengine.RING_AUX, np.full((n, 2), 0.2, np.float32))
        nat.render(HEAR, B)
    under, over, _ = nat.ring_stats(HEAR, nativeengine.RING_AUX)
    assert under <= 1 and over == 0


@needs_dll
def test_a_source_that_stops_fades_out(nat):
    nat.params(HEAR, nativeengine.Params(radio=1.0))
    nat.write(HEAR, nativeengine.RING_RADIO, np.full((SR // 2, 2), 0.5, np.float32))
    nat.render(HEAR, B)
    nat.ring_end(HEAR, nativeengine.RING_RADIO)
    y = nat.render(HEAR, B)
    assert y[0, 0] > 0.4 and not y[int(0.005 * SR):].any()
    assert not nat.render(HEAR, B).any()
    assert nat.ring_stats(HEAR, nativeengine.RING_RADIO)[2] == 0


# ------------------------------------------------------------------- the chain vs Python


@needs_dll
def test_a_sound_after_a_quiet_spell_is_heard_from_its_first_sample(nat):
    """An output with nothing on it doesn't look through its voices; a sound sent then is
    heard from its very first sample."""
    k0 = nat.lane_counters(HEAR)["idle_skips"]
    for _ in range(20):
        assert not nat.render(HEAR, B).any()
    assert nat.lane_counters(HEAR)["idle_skips"] >= k0 + 20
    x = tone(0.2)
    nat.play(HEAR, x, 1.0)
    np.testing.assert_allclose(nat.render(HEAR, B), x[:B], atol=1e-6)
    assert nat.voices(HEAR) == 1
    nat.play(HEAR, x, 1.0, paused=True)   # (a voice held paused isn't nothing: still looked at)
    k1 = nat.lane_counters(HEAR)["idle_skips"]
    for _ in range(30):
        nat.render(HEAR, B)
    assert nat.voices(HEAR) == 1 and nat.lane_counters(HEAR)["idle_skips"] == k1


def engine_for(outs=("main", "mon", "obs")):
    from engine.playback.enginedevices import LaneOut
    e = Engine()
    for o in outs:
        setattr(e, f"{o}_stream", LaneOut())
        e.names[o] = f"fake {o}"
    return e




def lane_engine(outs=("main", "mon", "obs")):
    """An engine whose outputs play on the DLL's lanes, pulled by the test (lane_block)."""
    e = engine_for(outs)
    n = nativeengine.NativeEngine(LIBS)
    n.close()
    for o in outs:
        heard(n, nativeengine.LANES[o])
    e.native = n
    return e, n


def lane_block(e, n, out):
    """A block of `out`'s lane, then Python reads where it left the sounds."""
    assert e._native_ok(out)
    y = n.render(nativeengine.LANES[out], B)
    e.native_places()
    return y


def pitch_params(st):
    """Params with the live pitch at `st` semitones, as Engine._native_live makes them."""
    e = Engine()
    e.sound_pitch = st
    p = nativeengine.Params()
    e._native_live(p)
    return p


@needs_dll
@pytest.mark.parametrize("block", [128, 256, 1024])
def test_a_big_pitch_jump_up_leaves_no_hole(nat, block):
    """A big step up (a click on the slider, a preset) on a held tone: the head start was
    sized for the old pitch, ran dry a few blocks later and played silence (a click,
    10-25 ms of it). It now starts afresh at the new pitch, crossfading."""
    x = tone(6.0, f=220.0)
    rng = np.random.default_rng(3)
    steps = [-12, -7, -5, 0, 3, 7, 12, 19, 24, 36]
    made = {float(s): pitch_params(s) for s in steps}   # (a new Engine resets the lanes)
    nat.close()
    heard(nat, HEAR)
    nat.play(HEAR, x, 1.0)
    out, st, nxt = [], 0.0, 0
    for i in range(len(x) // block):
        if i * block >= nxt:
            st = float(rng.choice(steps))
            nxt += int(rng.uniform(0.15, 0.5) * SR)
        nat.params(HEAR, made[st])
        out.append(nat.render(HEAR, block))
    y = np.abs(np.concatenate(out)[int(0.3 * SR):, 0]) < 1e-4
    edges = np.flatnonzero(np.diff(np.concatenate([[0], y.astype(np.int8), [0]])))
    longest = int((edges[1::2] - edges[::2]).max()) if len(edges) else 0
    assert longest < 0.005 * SR   # (a 220 Hz tone never sits at 0 that long)


@needs_dll
@pytest.mark.parametrize("st, f_in", [(76.0, 100.0), (-76.0, 4000.0), (60.0, 150.0)])
def test_redlines_farthest_pitch_lands_where_it_should(nat, st, f_in):
    """Past four octaves (Redline's 36 st at 0.1x with Keep pitch: ~76 st) Python's own
    shifter drifts (its float32 lowpass at a few hundred Hz) or waits seconds for input,
    so it's no reference there: a tone comes out at its pitch times the ratio instead."""
    secs = 4.0
    t = np.arange(int(secs * SR)) / SR
    x = np.repeat((0.3 * np.sin(2 * np.pi * f_in * t)).astype(np.float32)[:, None], 2, 1)
    heard(nat, HEAR)
    nat.play(HEAR, x, 1.0)
    nat.params(HEAR, pitch_params(st))
    y = np.concatenate([nat.render(HEAR, B) for _ in range(len(x) // B)])[:, 0]
    tail = y[-SR:]
    assert np.isfinite(y).all() and np.abs(tail).max() > 0.02
    spec = np.abs(np.fft.rfft(tail * np.hanning(len(tail))))
    f_out = np.argmax(spec) * SR / len(tail)
    assert f_out == pytest.approx(f_in * 2 ** (st / 12), rel=0.03)


def sound_voice_spec(preset):
    from engine.dsp import voicefx
    return {"enabled": True, "effects": {t: dict(c, on=True)
                                         for t, c in voicefx.PRESETS[preset].items()}}


def test_a_voice_on_the_sounds_with_python_only_effects_plays_without_it(monkeypatch,
                                                                           caplog):
    from engine.dsp.voicefx import native as vnative
    e = engine_native()
    e.play("pad", tone(), 1.0)
    monkeypatch.setattr(vnative, "all_native", lambda effects: False)
    e.set_sound_voice(sound_voice_spec("Deep voice"))
    with caplog.at_level(logging.WARNING, logger="engine"):
        for _ in range(3):
            assert not block(e, "mon").any()
    assert e.native.heard(HEAR)
    assert ("sound_voice", HEAR, None) in e.native.calls or not any(
        c[0] == "sound_voice" and c[2] is not None for c in e.native.calls)
    assert caplog.text.count("they play without it") == 1


@needs_dll
def test_a_voice_taken_off_the_sounds_lets_go_of_its_effects(monkeypatch):
    import gc
    import weakref
    from engine.dsp.voicefx import native as vnative
    monkeypatch.setattr(vnative, "_libs", LIBS)
    e = engine_for(("mon",))
    e.set_sound_voice(sound_voice_spec("Deep voice"))
    does, chain = e._native_sound_voice_chain()
    assert does and chain is not None
    gone = [weakref.ref(chain)] + [weakref.ref(f) for f in chain._effects]
    del chain
    e.set_sound_voice({})
    assert e._native_sound_voice_chain() == (False, None)
    gc.collect()
    assert all(r() is None for r in gone)


@needs_dll
def test_the_voice_on_the_sounds_makes_no_cpp_effects_to_read_its_settings(monkeypatch):
    """Each lane's chain makes its own: the settings chain only names them."""
    from engine.dsp.voicefx import native as vnative
    monkeypatch.setattr(vnative, "_libs", LIBS)
    made = []
    real = LIBS[1].ob_vfx_new
    monkeypatch.setattr(LIBS[1], "ob_vfx_new", lambda *a: made.append(a) or real(*a))
    e = engine_for(("mon",))
    e.set_sound_voice(sound_voice_spec("Deep voice"))
    does, chain = e._native_sound_voice_chain()
    assert does and chain is not None and vnative.all_native(chain._effects)
    assert chain._rate == nativeengine.RATE and not made
    assert all(f.twin.h is None for f in chain._effects)


@needs_dll
def test_an_effect_on_the_sounds_that_fails_on_silence_is_left_out(monkeypatch):
    from engine.dsp import voicefx
    from engine.dsp.voicefx import native as vnative
    monkeypatch.setattr(vnative, "_libs", LIBS)

    class Breaks(voicefx.Effect):   # (an add-on's effect: Python's, and broken)
        type = "zz_breaks"
        name = "Breaks"

        def run(self, x, rate):
            raise RuntimeError("no")
    monkeypatch.setitem(voicefx.REGISTRY, "zz_breaks", Breaks)
    s = sound_voice_spec("Deep voice")
    s["effects"]["zz_breaks"] = {"on": True}
    e = engine_for(("mon",))
    e.set_sound_voice(s)
    does, chain = e._native_sound_voice_chain()
    assert does and chain is not None
    assert "zz_breaks" not in {f.type for f in chain._effects}
    assert "zz_breaks" in chain.errors


# a sound's volume line (SoundMeta.volume_line): seconds from its start (or, < 0, before
# its end), level, bend
LINE = ((0.0, 0.1, 0.0), (0.12, 1.0, 0.6), (0.3, 0.4, -0.8), (-0.15, 0.9, 0.3), (0.0, 0.0, 0.0))


@needs_dll
def test_three_sounds_at_three_speeds_keep_their_filters(nat):
    """Sounds read faster at speeds of their own each need their own lowpass: made once each,
    not over and over as they take turns."""
    misses = nat.lane_counters(HEAR)["aa_misses"]
    for k, sp in enumerate((1.3, 1.7, 2.2)):
        nat.play(HEAR, music(1.0, seed=k + 4), 0.3, speed=sp)
    for _ in range(20):
        assert np.abs(nat.render(HEAR, B)).max() > 0.0
    assert nat.lane_counters(HEAR)["aa_misses"] == misses + 3


@needs_dll
def test_a_line_is_refused_when_it_cant_be_read(nat):
    """ob_eng_line: a line of one point, too many, out of order or not a number is refused
    (Python plays that sound)."""
    x = tone(0.2)
    ok = np.array([[0.0, 0.0, 0.0], [0.1, 1.0, 0.0], [0.2, 0.0, 0.0]])
    assert nat.play(HEAR, x, 1.0, line=ok)
    for bad in (ok[:1], np.zeros((nativeengine.MAX_LINE + 1, 3)), ok[::-1],
                np.array([[0.0, np.nan, 0.0], [0.1, 1.0, 0.0]])):
        assert not nat.play(HEAR, x, 1.0, line=bad)


# ------------------------------------------------------------------- the routing

class FakeNative:
    """Stands in for NativeEngine: notes what the engine asks of it."""

    def tidy(self):
        pass

    def __init__(self):
        self.open_why = [("other", 0)] * nativeengine.NLANES
        self.device = ["fake main", "fake mon", "fake obs"]
        self.epoch = [1, 1, 1]
        self.live = [True, True, True]
        self.on = [False, False, False]
        self.calls: list[tuple] = []
        self.n = 0
        self.lock = threading.RLock()

    def play(self, lane, data, gain, **kw):
        self.n += 1
        self.calls.append(("play", lane, self.n, gain, {**kw, "frames": len(data)}))
        return self.n

    def sound_voice(self, lane, chain):
        return True

    def alone_on(self, name):
        return []

    def is_open(self, lane):
        return self.device[lane] is not None

    def alive(self, lane):
        return self.is_open(lane) and self.live[lane]

    def heard(self, lane):
        return self.on[lane]

    def peak(self, lane):
        return 0.25

    def since(self, lane):
        return 0.0

    def meter(self, lane):
        return 0.25, 0.125, 0.0

    def where(self, lane, handles):
        return np.full(len(handles), nativeengine.WHERE_QUEUED, np.float32)

    def active(self, lane, on):
        self.on[lane] = on
        self.calls.append(("active", lane, on))

    def __getattr__(self, name):
        def call(*a, **kw):
            self.calls.append((name, *a))
            return True
        return call

    def did(self, name, lane=None):
        return [c for c in self.calls if c[0] == name and (lane is None or c[1] == lane)]

    def take(self, lane, frames=1 << 14):
        """What the lane recorded of a play take: one block of a known level, once a take
        is asked of it (Params.take)."""
        p = {c[1]: c[2] for c in self.did("params")}.get(lane)
        return np.full((B, 2), 0.5, np.float32) if p is not None and p.take else np.zeros((0, 2))

    def tap(self, lane, frames=1 << 14):
        """What the lane played, handed back: one block of a known level once asked
        (Params.tap)."""
        p = {c[1]: c[2] for c in self.did("params")}.get(lane)
        return (np.full((B, 2), 0.25, np.float32) if p is not None and p.tap
                else np.zeros((0, 2), np.float32))

    def playing(self, lane):
        return 0.125

    def ring_stats(self, lane, ring):
        return 0, 0, 1 << 20

    def stats(self, lane):
        self.n += 1   # (a block played each time it's asked)
        return self.n, self.n * B, 0

    def mixing(self, lane):
        self.n += 1   # (a block played each time it's asked)
        return 2 * self.n


class FakeStream:
    def stop(self):
        pass

    def close(self):
        pass


def engine_native(direct=False):
    e = engine_for()
    e.main_direct = direct
    e.native = FakeNative()
    return e


def block(e, out):
    o = np.zeros((B, 2), np.float32)   # (the lanes play: Python's output stays silent)
    e._native_lane(out)
    return o


def tick(e, out):
    """A block, then the UI's tick (what the lanes hold is read then)."""
    o = block(e, out)
    e.native_tick()
    return o


# ------------------------------------------------------------------- Python not mixing


@needs_dll
def test_python_reads_every_place_from_the_lanes():
    e, n = lane_engine()
    try:
        v = e.play("pad", tone(), 1.0)
        looped = e.play("loop", tone(0.05), 1.0, loop=True)
        for out in ("main", "mon", "obs"):
            for k in range(1, 6):
                lane_block(e, n, out)
                assert v.pos[out] == pytest.approx(k * B, abs=0.05)
            m = len(looped.data[out])
            assert 0 <= looped.pos[out] < m and out not in looped.done   # wrapped, still on
    finally:
        n.close()


@needs_dll
def test_a_one_shot_ends_on_pythons_side_when_the_lane_ends_it():
    e, n = lane_engine(("mon",))
    try:
        v = e.play("pad", tone(0.03), 1.0)
        for _ in range(int(0.03 * SR) // B + 3):
            lane_block(e, n, "mon")
        assert "mon" in v.done and v.pos["mon"] == len(v.data["mon"])
        assert e.playing() == {}
    finally:
        n.close()


@needs_dll
def test_a_paused_or_stopped_voice_is_read_too():
    e, n = lane_engine(("mon",))
    try:
        v = e.play("pad", tone(), 1.0)
        lane_block(e, n, "mon")
        lane_block(e, n, "mon")
        e.pause_all(True)
        at = v.pos["mon"]
        for _ in range(3):   # (its fade to silence: held after)
            lane_block(e, n, "mon")
        held = v.pos["mon"]
        assert at <= held <= at + 3 * B
        lane_block(e, n, "mon")
        assert v.pos["mon"] == held
        e.pause_all(False)
        lane_block(e, n, "mon")
        assert v.pos["mon"] == pytest.approx(held + B, abs=0.05)
        e.stop("pad")
        e.native_places()
        assert "mon" not in v.done   # (heard while the lane fades it out)
        for _ in range(4):
            lane_block(e, n, "mon")
        e.native_places()
        assert "mon" in v.done
    finally:
        n.close()


def test_a_play_take_comes_from_the_lane_while_it_plays_and_never_twice():
    e = engine_native()
    e.play("pad", tone(2.0, amp=0.2), 1.0)
    take = e.start_play_take()
    assert e.play_take_out == "main"
    for _ in range(3):   # (the lane comes in; its first block of the take starts it)
        block(e, "main")
    assert e.native.heard(nativeengine.LANE_SEND)
    p = {c[1]: c[2] for c in e.native.did("params")}[nativeengine.LANE_SEND]
    assert p.take and p.take_radio == pytest.approx(e.radio_vol)
    tick(e, "main")   # (what the lane had before the take's first read: dropped)
    for _ in range(3):
        took = len(take)
        tick(e, "main")   # (the UI's tick reads what the lane recorded)
        assert len(take) == took + 1 and float(take[-1].max()) == 0.5   # the lane's block
    e.stop_play_take()
    block(e, "main")
    assert not {c[1]: c[2] for c in e.native.did("params")}[nativeengine.LANE_SEND].take


def test_past_the_lanes_speed_it_plays_at_their_limit():
    """(The controls never go there: the lanes' range covers Redline times a sound's own.)"""
    e = engine_native()
    e.play("pad", tone(2.0), 1.0)
    for _ in range(2):
        block(e, "mon")
    e.sound_speed = 100.0
    assert not block(e, "mon").any() and e.native.heard(HEAR)
    assert {c[1]: c[2] for c in e.native.did("params")}[HEAR].speed == nativeengine.MAX_SPEED


@pytest.mark.parametrize("reader", ["rec", "tap"])
def test_what_reads_the_send_mix_gets_the_lanes_blocks(reader):
    e = engine_native()
    e.play("pad", tone(), 1.0)
    if reader == "rec":
        e._rec_buf, e._rec_frames_left = [], 10 * B
    else:
        e.main_tap = []
    for _ in range(4):
        tick(e, "main")
    assert e.native.heard(SEND)   # the lane is heard ...
    assert {c[1]: c[2] for c in e.native.did("params")}[SEND].tap
    read = e._rec_buf if reader == "rec" else e.main_tap
    n = len(read)
    tick(e, "main")
    assert len(read) == n + 1 and float(read[-1].max()) == 0.25   # ... and its blocks come back
    if reader == "rec":   # (10 blocks long: done, as Python's own recording ends)
        for _ in range(12):
            tick(e, "main")
        assert e._rec_buf is None and e._rec_done is not None


def test_the_mic_pump_feeds_the_stall_watch_and_hands_back_what_it_sent():
    e = engine_native(direct=True)
    e.play("pad", tone(), 1.0)
    e._last_cb["main"] = 0.0
    assert e._native_pump_track(B)
    # the stall watch sees what's sent being made (else it reopens the mic every 0.5 s)
    assert time.monotonic() - e._last_cb["main"] < 1.0
    e.main_tap = []
    e._native_params("main")   # (as _native_pump_ok sends them)
    e.native_tick()   # (what came before anything read it: dropped)
    e.native_tick()
    assert float(e.main_tap[-1].max()) == 0.25


def test_an_also_play_on_device_added_while_sending_gets_the_send_lane():
    """Setup -> Devices -> Also play on, a device added (or taken off) while the send lane
    already plays: its new copies bits reach C++ (else the new device stays silent)."""
    from engine.playback.enginenative import NativeCopy
    e = engine_native()
    block(e, "main")
    c = object.__new__(NativeCopy)
    c.lane = nativeengine.LANE_COPY + 1
    e.copies = (c,)
    block(e, "main")
    assert [x[2] for x in e.native.did("params") if x[1] == SEND][-1].copies == 2
    e.copies = ()
    block(e, "main")
    assert [x[2] for x in e.native.did("params") if x[1] == SEND][-1].copies == 0


def test_pad_sounds_go_to_every_lane_they_play_on():
    e = engine_native()
    e.dest = destination.resolve({"key": "discord"})
    v = e.play("pad", tone(), 0.7)
    assert v is not None and set(v.nat) == {"main", "mon", "obs"}
    plays = {c[1]: c for c in e.native.did("play")}
    assert plays[nativeengine.LANE_HEAR][3] == 0.7
    assert plays[nativeengine.LANE_STREAM][3] == 0.7
    # what's sent gets the make-up for the mode's low cut, as the Python render
    assert plays[nativeengine.LANE_SEND][3] == pytest.approx(0.7 * v.makeup(90))
    p = e.play("p", tone(), 1.0, preview=True)
    assert set(p.nat) == {"mon"} and e.native.calls[-1][4]["preview"]
    # at another rate: the lanes get it at 48 kHz
    r = e.play("r", tone(), 1.0, src_rate=44100)
    assert set(r.nat) == {"main", "mon", "obs"}
    assert e.native.calls[-1][4]["frames"] == pytest.approx(len(tone()) * SR / 44100, abs=2)
    # a volume line longer than a lane holds: thinned to what it holds, its ends kept
    long_line = ([(0.0, 1.0, 0.0)] + [(k / 1000, 0.5 + 0.4 * np.sin(k / 9), 0.0)
                                      for k in range(1, 400)] + [(0.0, 0.0, 0.0)])
    v = e.play("l", tone(), 1.0, line=long_line)
    assert set(v.nat) == {"main", "mon", "obs"}
    pts = e.native.calls[-1][4]["line"]
    assert len(pts) == nativeengine.MAX_LINE and pts[0][0] == 0.0
    assert pts[-1][0] == pytest.approx(len(tone()) / SR)
    # a line it can play goes with the sound, ahead of it
    v = e.play("m", tone(), 1.0, line=((0.0, 0.0, 0.0), (0.1, 1.0, 0.0), (0.0, 0.0, 0.0)))
    assert set(v.nat) == {"main", "mon", "obs"}
    pts = e.native.calls[-1][4]["line"]
    assert pts.shape == (3, 3) and pts[1].tolist() == [0.1, 1.0, 0.0]
    assert pts[-1][0] == pytest.approx(len(tone()) / SR)


def test_a_lane_plays_its_output_and_python_goes_silent_keeping_its_place():
    e = engine_native()
    e.play("pad", tone(), 1.0)
    for out in ("main", "mon", "obs"):
        block(e, out)          # (Python fades out over this one)
        assert not block(e, out).any()
        assert e.native.heard(nativeengine.LANES[out])
    # its settings went along: the send lane shapes and limits, the others don't
    p = {c[1]: c[2] for c in e.native.did("params")}
    assert p[SEND].limiter and p[SEND].mono and p[SEND].send_shape and p[SEND].soft
    assert p[HEAR].safety and not p[HEAR].send_shape and p[HEAR].out == pytest.approx(e.mon_vol)
    assert p[STREAM].safety and p[STREAM].mic_on == int(e.obs_voice and e.mic_enabled)
    n = len(e.native.did("params"))
    block(e, "main")
    assert len(e.native.did("params")) == n   # nothing changed: nothing sent


@pytest.mark.parametrize("setting", [
    ("sound_pitch", 90.0), ("radio_pitch", 90.0),
    ("apps_pitch", -90.0),
])
def test_a_pitch_past_the_lanes_limit_plays_at_it(setting):
    """(The controls never go there.)"""
    from engine.playback.enginenative import MAX_ST
    e = engine_native()
    e.play("pad", tone(), 1.0)
    setattr(e, *setting)
    for out in ("main", "mon", "obs"):
        assert not block(e, out).any()
        assert e.native.heard(nativeengine.LANES[out])
    p = {c[1]: c[2] for c in e.native.did("params")}[HEAR]
    got = {"sound_pitch": p.pitch_st, "radio_pitch": p.live[0].pitch_st,
           "apps_pitch": p.live[1].pitch_st}[setting[0]]
    assert got == pytest.approx(MAX_ST if setting[1] > 0 else -MAX_ST)


def test_stop_all_sounds_leaves_the_line_being_said_on_the_lanes():
    e = engine_native()
    pad = e.play("pad", tone(), 1.0, fade_out=2.0)
    line = e.play("tts", tone(), 1.0, mode="overlap")
    e.stop_all(keep="tts")
    stops = e.native.did("stop")
    assert {c[2] for c in stops} == set(pad.nat.values()) and all(c[3] == 0.0 for c in stops)
    assert pad.stopping and not line.stopping and not e.native.did("stop_all")


def test_the_live_effects_and_stop_all_stay_on_the_lanes():
    e = engine_native()
    e.play("pad", tone(), 1.0)
    e.sound_fx = {"echo": 0.5, "volume": 150.0}
    for out in ("main", "mon", "obs"):
        block(e, out)
        assert e.native.heard(nativeengine.LANES[out])
    p = {c[1]: c[2] for c in e.native.did("params")}
    assert p[HEAR].fx.on and p[HEAR].fx.k[4] == pytest.approx(0.5)
    assert p[HEAR].fx.volume == pytest.approx(1.5)
    e._fx_gen["sounds"] = e._fx_gen.get("sounds", 0) + 1   # (stop all: a flush)
    block(e, "mon")
    assert {c[1]: c[2] for c in e.native.did("params")}[HEAR].fx_gen == e._fx_gen["sounds"]


@pytest.mark.parametrize("how, mode", [
    (dict(mic_check=True), "hear"), (dict(mic_check=True, sending=False), "mine"),
    (dict(mic_check=True, mon_voice_only=True), "voice"), (dict(voice_test=True), "voice"),
    (dict(monitor_sounds=False), "previews"), (dict(mic_check=True, sent=True), "sent"),
])
def test_every_way_of_hearing_yourself_stays_on_the_headphones_lane(how, mode):
    e = engine_native()
    e.native.live[SEND] = "sent" in how   # (the send device playing: what's sent itself)
    v = e.play("pad", tone(), 0.8)
    p = e.play("p", tone(), 0.6, preview=True)
    for k, val in how.items():
        if k == "sent":
            e._last_cb["main"] = time.monotonic()
        else:
            setattr(e, k, val)
    for _ in range(4):   # (the old way fades out first, then the new one comes in)
        block(e, "mon")
        if "sent" in how:
            e._last_cb["main"] = time.monotonic()
    assert e.native.heard(HEAR) and e._nat_mon == mode and e._nat_mon_next is None
    par = {c[1]: c[2] for c in e.native.did("params")}[HEAR]
    assert par.out == pytest.approx(e.mon_vol) and par.safety
    gains = {c[2]: c[3] for c in e.native.did("gain", HEAR)}
    want = {"hear": 0.8, "mine": 0.8, "voice": 0.0, "previews": 0.0, "sent": 0.0}[mode]
    assert gains.get(v.nat["mon"], 0.8) == pytest.approx(want)
    assert gains.get(p.nat["mon"], 0.6) == pytest.approx(0.6)   # previews always play
    assert bool(par.send_shape) == (mode == "hear")
    assert bool(par.limiter) == (mode in ("hear", "mine"))
    assert par.mic_on == int(mode in ("hear", "mine", "voice"))
    assert par.sent == (1.0 if mode == "sent" else 0.0)
    assert e._sent_want == (mode == "sent")
    for k in how:   # back to your sounds as you hear them
        if k != "sent":
            setattr(e, k, {"sending": True, "monitor_sounds": True}.get(k, False))
    for _ in range(4):
        block(e, "mon")
    assert e._nat_mon == "plain" and not e._sent_want
    assert {c[2]: c[3] for c in e.native.did("gain", HEAR)}.get(v.nat["mon"], 0.8) == 0.8


def test_switching_how_the_headphones_play_fades_through_silence():
    e = engine_native()
    e.native.live[SEND] = False   # (no send device playing: what others hear made again)
    e.play("pad", tone(), 1.0)
    block(e, "mon")
    block(e, "mon")
    e.mic_check = True
    block(e, "mon")
    par = {c[1]: c[2] for c in e.native.did("params")}[HEAR]
    assert e._nat_mon == "plain" and par.out == 0.0   # the old way, faded out
    for _ in range(3):   # (once the lane has played that block)
        block(e, "mon")
        if e._nat_mon == "hear":
            break
    par = {c[1]: c[2] for c in e.native.did("params")}[HEAR]
    assert e._nat_mon == "hear" and par.out == pytest.approx(e.mon_vol)   # then the new one


def test_the_playing_meter_comes_from_the_lane():
    e = engine_native()
    e.play("pad", tone(), 1.0)
    for _ in range(3):
        block(e, "main")
    e.level_play = 0.0
    block(e, "main")
    e.native_tick()   # (the UI's tick reads the meters)
    assert e.native.heard(SEND) and e.level_play == pytest.approx(0.125)


def test_straight_into_the_mic_what_is_sent_stays_in_python():
    e = engine_native(direct=True)
    block(e, "main")
    assert not e.native.heard(SEND)


def test_a_sound_with_its_own_live_stage_stays_on_the_lanes():
    e = engine_native()
    v = e.play("pad", tone(), 1.0)
    block(e, "mon")
    e.set_sound_live("pad", (1.25, 2.0, ({"bass": 6.0}, {"echo": 0.5}), 1.5))
    block(e, "mon")
    assert e.native.heard(HEAR)
    st = {c[1]: c[2] for c in e.native.did("params")}[HEAR].stage
    assert st[0].handle == v.nat["mon"] and st[0].nfx == 2
    assert (st[0].speed, st[0].pitch_st, st[0].gain) == pytest.approx((1.25, 2.0, 1.5))
    assert st[0].fx[1].k[4] == pytest.approx(0.5) and st[0].aa_n > 0
    assert not st[1].handle


def test_a_live_stage_past_the_lanes_limits_plays_at_them():
    """(A pitch past what the controls make.)"""
    from engine.playback.enginenative import MAX_ST
    e = engine_native()
    e.play("pad", tone(), 1.0)
    block(e, "mon")
    e.set_sound_live("pad", (1.0, 90.0, (), 1.0))
    block(e, "mon")
    assert e.native.heard(HEAR)
    assert {c[1]: c[2] for c in e.native.did("params")}[HEAR].stage[0].pitch_st == MAX_ST


def test_more_staged_sounds_than_the_lanes_hold_stay_on_the_lane():
    # (the ones past MAX_STAGED play as they are: that many at once can't be told apart)
    e = engine_native()
    for k in range(nativeengine.MAX_STAGED + 1):
        e.set_sound_live(f"pad{k}", (1.0, 1.0, (), 1.0))
        e.play(f"pad{k}", tone(), 1.0)
        block(e, "mon")
        assert e.native.heard(HEAR)


@pytest.mark.parametrize("stage", [
    (1.0, 40.0, (), 1.0),                       # (Redline's pitch, past the old 36 st)
    (6.0, 0.0, (), 1.0),                        # (a speed past the old 4x)
    (0.1, 0.0, (), 1.0),
])
def test_redline_stages_stay_on_the_lane(stage):
    e = engine_native()
    e.play("pad", tone(), 1.0)
    block(e, "mon")
    e.set_sound_live("pad", stage)
    block(e, "mon")
    assert e.native.heard(HEAR)


def test_a_stopped_lane_is_silent_and_a_reopened_one_takes_it_again():
    e = engine_native()
    v = e.play("pad", tone(), 1.0)
    block(e, "mon")
    e.native.live[HEAR] = False
    out = block(e, "mon")
    assert not e.native.heard(HEAR) and not out.any()
    e.native.live[HEAR] = True
    e.native.epoch[HEAR] = 2             # reopened: its old voices are gone
    block(e, "mon")
    assert e.native.heard(HEAR)
    replay = e.native.did("play", HEAR)[-1]
    assert v.nat["mon"] == replay[2] and v.nat_epoch["mon"] == 2
    assert replay[4]["start"] == pytest.approx(v.pos["mon"] - B, abs=B)


def test_a_device_opening_never_holds_up_an_output():
    """Another lane's device opening holds the engine's lock: the outputs' callbacks go
    on as the last block did instead of waiting for it."""
    e = engine_native()
    e.play("pad", tone(), 1.0)
    block(e, "mon")
    assert e.native.heard(HEAR)
    held, done = threading.Event(), threading.Event()

    def opening():
        with e.native.lock:
            held.set()
            done.wait(5)

    t = threading.Thread(target=opening)
    t.start()
    try:
        held.wait(5)
        t0 = time.perf_counter()
        out = block(e, "mon")
        assert time.perf_counter() - t0 < 0.5
        assert e.native.heard(HEAR) and not out.any()   # still the lane's
        e.native.live[HEAR] = False   # (not looked at until the lock is free)
        assert not block(e, "mon").any()
    finally:
        done.set()
        t.join()
    assert not block(e, "mon").any() and not e.native.heard(HEAR)   # now it is


def test_a_sound_still_read_in_from_disk_waits_paused_on_the_lanes():
    class Warming:
        done = False
    e = engine_native()
    v = e.play("pad", tone(), 1.0)
    v.nat_wait, v.warm = True, Warming()
    block(e, "mon")
    assert not e.native.did("pause")
    v.warm.done = True
    block(e, "mon")
    assert ("pause", HEAR, v.nat["mon"], False) in e.native.calls
    assert not v.nat_wait


def test_controls_reach_every_lane():
    e = engine_native()
    v = e.play("pad", tone(), 1.0, fade_out=0.2)
    hs = v.nat
    e.set_gain("pad", 0.3)
    e.set_paused("pad", True)
    e.seek("pad", 0.5)
    for out, h in hs.items():
        lane = nativeengine.LANES[out]
        assert ("pause", lane, h, True) in e.native.calls
        assert ("seek", lane, h, 0.5) in e.native.calls
        assert any(c[:3] == ("gain", lane, h) for c in e.native.calls)
    e.stop("pad")
    assert len(e.native.did("stop")) == 3 and v.stopping
    e.stop_all()
    assert e.native.did("stop_all") == [("stop_all", 0.0)]


def test_the_radio_programs_and_mic_go_into_the_lanes_rings():
    e = engine_native()
    e.feed_radio(tone(0.01))
    assert {c[1] for c in e.native.did("write") if c[2] == nativeengine.RING_RADIO} == {0, 1, 2}
    src = e.add_aux("game")
    e.feed_aux(src, tone(0.01))
    slot = e._nat_aux["game"]
    assert {c[1] for c in e.native.did("write") if c[2] == nativeengine.RING_AUX + slot} == {
        0, 1, 2}
    e.obs_voice = True
    e._mic(tone(0.01))
    assert {c[1] for c in e.native.did("write") if c[2] == nativeengine.RING_MIC} == {
        SEND, STREAM}
    e.stop_radio()
    assert len(e.native.did("ring_end")) == 3
    e.remove_aux("game")
    assert "game" not in e._nat_aux and len(e.native.did("ring_end")) == 6


def test_a_program_past_the_rings_isnt_heard_and_the_rest_play_on(caplog):
    e = engine_native()
    with caplog.at_level(logging.WARNING, logger="engine"):
        for k in range(nativeengine.MAX_AUX + 1):
            e.feed_aux(e.add_aux(k), tone(0.01))
        e.feed_aux(e.aux[-1], tone(0.01))
    assert caplog.text.count("not heard: all") == 1
    assert nativeengine.MAX_AUX not in e._nat_aux
    block(e, "main")
    assert e.native.heard(SEND)
    e.remove_aux(0)
    e.feed_aux(e.aux[-1], tone(0.01))
    assert nativeengine.MAX_AUX in e._nat_aux   # (a slot came free: heard from now on)


def test_opening_and_closing_an_output_takes_its_lane_along():
    e = engine_native()
    e.native_follow("obs", "fake obs")
    e.native_follow("obs", None)
    assert e.native.did("open") == [("open", STREAM, "fake obs")]
    assert e.native.did("close") == [("close", STREAM)]
    e._close("main_stream")
    assert e.native.did("close")[-1] == ("close", SEND)


def fake_driver(monkeypatch):
    """sounddevice with one stereo output that always opens (the lane may not)."""
    monkeypatch.setattr(engmod, "list_devices", lambda kind: [])
    from engine.playback import engine as eng

    class Stream:
        def __init__(self, **kw):
            self.closed = False

        def start(self):
            pass

        def stop(self):
            pass

        def abort(self):
            pass

        def close(self):
            self.closed = True

    monkeypatch.setattr(eng, "find_device", lambda kind, name: 3)
    monkeypatch.setattr(eng.sd, "query_devices",
                        lambda idx=None: {"default_samplerate": 48000, "max_output_channels": 2,
                                          "max_input_channels": 1, "name": "Headphones"})
    monkeypatch.setattr(eng.sd, "OutputStream", Stream)


def test_an_output_whose_lane_wont_open_says_so_and_is_tried_again(monkeypatch):
    # the lane plays the output: without it the stream would play silence and say nothing
    fake_driver(monkeypatch)
    e = engine_native()
    e.native.open = lambda lane, name, **_k: False
    e.set_mon_device("Headphones")
    assert e.mon_stream is None and "isn't available" in e.errors["mon"]
    assert e._key_due("mon", time.monotonic() + 60) == "retry"
    e.native.open = lambda lane, name, **_k: True   # (free again)
    e.set_mon_device("Headphones")
    assert e.mon_stream is not None and "mon" not in e.errors


def test_an_output_whose_lane_stopped_playing_is_opened_again():
    e = engine_native()
    e.names["mon"] = "Headphones"
    now = time.monotonic()
    assert e._key_due("mon", now) is None
    e.native.live[HEAR] = False   # unplugged, or taken by another app
    assert e._key_due("mon", now) is None   # (a moment's grace)
    assert e._key_due("mon", now + 2) == "lane"
    e.native.live[HEAR] = True
    assert e._key_due("mon", now + 3) is None and "mon" not in e._lane_down


def test_a_lane_that_raises_is_silent_and_says_so_once(monkeypatch, caplog):
    e = engine_native()
    e.play("pad", tone(), 1.0)

    def boom(out):
        raise RuntimeError("no")
    monkeypatch.setattr(e, "_native_params", boom)
    with caplog.at_level(logging.ERROR, logger="engine"):
        for _ in range(3):
            assert not block(e, "mon").any() and not e.native.heard(HEAR)
    assert caplog.text.count("couldn't be set up") == 1


@needs_dll
def test_the_headphones_hear_the_pad_from_the_dll():
    """The Python headphones are silent and the DLL plays the pad, at the headphones'
    volume."""
    x = tone(0.3)
    e = engine_for(("mon",))
    n = nativeengine.NativeEngine(LIBS)
    n.close()
    n.pull(HEAR)
    e.native = n
    e.mon_vol = 0.7
    try:
        v = e.play("pad", x, 0.5)
        assert v.nat
        py, dll = [], []
        for _ in range(10):
            py.append(block(e, "mon"))
            dll.append(n.render(HEAR, B))
        assert not np.concatenate(py)[B:].any()
        # from its start (the lane is heard from the first block), behind the safety
        # limiter's 3 ms look-ahead, once the 10 ms fade in is through it
        at = -int(0.003 * SR)
        np.testing.assert_allclose(np.concatenate(dll)[2 * B:],
                                   x[at + 2 * B:at + 4800] * 0.5 * 0.7, atol=1e-5)
        e.native_places()
        assert v.pos["mon"] == pytest.approx(4800, abs=0.05)
    finally:
        n.close()


# ------------------------------------------------------------------- hearing yourself (DLL)

MON_PATHS = {   # EngineBus._mon's (check, voice, voice only, sent) for each lane mode
    "hear": (True, False, False, False), "mine": (True, True, False, False),
    "voice": (True, False, True, False), "previews": (False, False, False, False),
    "sent": (True, False, False, True),
}


@needs_dll
def test_what_reads_the_send_mix_gets_exactly_what_the_send_lane_played():
    """The send mix tap and a test recording get the send lane's own blocks, sample for
    sample (Also play on's lanes get them in the DLL: test_also_play_on_gets_...)."""
    e = engine_for(("main",))
    e.radio_live, e.radio_vol, e.sound_vol = True, 0.6, 1.2
    n = nativeengine.NativeEngine(LIBS)
    try:
        n.close()
        heard(n, SEND)
        e.native = n
        src = e.add_aux("game")
        src.live = True
        e.main_tap = []
        e.start_test_record(0.3)
        e.play("song", music(1.0, amp=0.3), 0.9)
        radio, prog = music(1.0, amp=0.2, seed=7), music(1.0, amp=0.2, seed=9)
        played = []
        for i in range(int(0.6 * SR) // B):
            sl = slice(i * B, (i + 1) * B)
            e.feed_radio(radio[sl])
            e.feed_aux(src, prog[sl])
            assert e._native_ok("main")
            played.append(n.render(SEND, B))
            if i == 0 or i % 7 == 0:   # (the UI's tick: what came before the first is dropped)
                e.native_tick()
        e.native_tick()
        lane = np.concatenate(played[1:])
        np.testing.assert_array_equal(np.concatenate(e.main_tap), lane)
        rec, rate = e.rec_done
        assert rate == SR and len(rec) >= int(0.3 * SR) and e._rec_buf is None
        np.testing.assert_array_equal(rec, lane[:len(rec)])
    finally:
        n.close()


@needs_dll
@pytest.mark.parametrize("fails", [0b1, 0b11, 0b11111, 0xFFFF & ~(1 << 2)])
def test_a_device_that_wont_open_as_asked_opens_another_way(nat, fails, caplog):
    """The engine tries again itself (a bigger buffer, other backends, exclusive mode, then
    the default device) and says which way it took; only when none works is it refused."""
    ways = nat.open_ways()
    assert ways[0] == "as asked" and ways[-1] == "the default device"
    nat.hold.ob_eng_open_fail(fails)
    try:
        ok = nat.open(HEAR, "some speakers", null=True)
        first = next((k for k in range(len(ways)) if not fails >> k & 1), None)
        if first is None:
            assert not ok and nat.open_way(HEAR) == -1
        else:
            assert ok and nat.open_way(HEAR) == first
            assert f"it plays with {ways[first]}" in caplog.text
            assert openwhy.WAYS[ways[first]] in [getattr(r, "way", "") for r in caplog.records]
            nat.play(HEAR, tone(), 1.0)
            time.sleep(0.1)
            assert nat.alive(HEAR)
    finally:
        nat.hold.ob_eng_open_fail(0)
        nat.close(HEAR)


ONLY_ALONE = 0b101111   # (ob_eng_open_fail) nothing but exclusive mode opens
LONG = "Speakers (A long device name, Audio)"


@needs_dll
@pytest.mark.parametrize("used, asked, alone", [
    ("some speakers", "some speakers", False),
    (LONG, LONG[:31], False),                       # (one list cut its name short)
    (None, "some speakers", False),                 # the default device: may be the same one
    ("other speakers", "some speakers", True),
])
def test_a_device_another_output_plays_on_is_never_taken_for_one_alone(nat, used, asked, alone):
    """Exclusive mode stops every other stream on the device, our own outputs too."""
    assert nat.open(SEND, used, null=True)
    nat.hold.ob_eng_open_fail(ONLY_ALONE)
    try:
        assert nat.open(nativeengine.LANE_COPY, asked, null=True) is alone
        assert nat.alive(SEND)
        nat.close(SEND)                             # it's free now
        assert nat.open(nativeengine.LANE_COPY, asked, null=True)
        assert nat.open_ways()[nat.open_way(nativeengine.LANE_COPY)] == "exclusive mode"
    finally:
        nat.hold.ob_eng_open_fail(0)
        nat.close()


@needs_dll
@pytest.mark.parametrize("fails", [ONLY_ALONE, 0b1111])   # (0b1111: the default device opens too)
@pytest.mark.parametrize("holder", ["copy", "obs"])
def test_headphones_get_a_device_another_output_is_leaving(monkeypatch, fails, holder):
    """Picked on a device "Also play on" or the stream output had to itself: that one lets go
    first. They opened first, so they landed on Windows' default device and stayed there."""
    monkeypatch.setattr(engmod, "list_devices", lambda kind: [])
    monkeypatch.setattr(engmod, "find_device", lambda kind, name: name)
    monkeypatch.setattr(enginedevices.sd, "query_devices", lambda name, *_a: {
        "name": name, "max_output_channels": 2, "default_samplerate": 48000.0})
    e = Engine()
    n = e.native
    n.hold.ob_eng_open_fail(fails)
    try:
        e.set_copy_devices(["Speakers", "Mixer"] if holder == "copy" else ["Mixer"])
        if holder == "obs":
            e.set_obs_device("Speakers")
        e.set_mon_device("Speakers")
        assert e.mon_stream is not None and "mon" not in e.errors
        assert n.open_ways()[n.open_way(HEAR)] == "exclusive mode"
        assert e.obs_stream is None and e.names["obs"] is None
        assert e.copy_names == ("Mixer",) and [t.name for t in e.copies] == ["Mixer"]
        assert e.copies[0].playing                  # (on another device: left alone)
    finally:
        n.hold.ob_eng_open_fail(0)
        e.shutdown()


@needs_dll
def test_an_output_that_shares_its_device_is_not_made_to_let_go(monkeypatch):
    monkeypatch.setattr(engmod, "list_devices", lambda kind: [])
    monkeypatch.setattr(engmod, "find_device", lambda kind, name: name)
    monkeypatch.setattr(enginedevices.sd, "query_devices", lambda name, *_a: {
        "name": name, "max_output_channels": 2, "default_samplerate": 48000.0})
    e = Engine()
    try:
        e.set_copy_devices(["Speakers"])
        e.set_mon_device("Speakers")
        assert e.mon_stream is not None and [t.name for t in e.copies] == ["Speakers"]
    finally:
        e.shutdown()


@needs_dll
def test_headphones_that_stand_in_on_the_default_device_may_be_on_any(nat):
    nat.hold.ob_eng_open_fail(0b11111)
    try:
        assert nat.open(HEAR, "some headphones", null=True)      # (plays on the default one)
        nat.hold.ob_eng_open_fail(ONLY_ALONE)
        assert not nat.open(SEND, "some speakers", null=True)
    finally:
        nat.hold.ob_eng_open_fail(0)
        nat.close()


@needs_dll
def test_a_device_that_opens_shared_by_then_is_not_taken_from_other_apps(nat):
    """It was held for a moment only: opened as asked again just before exclusive mode, which
    would keep every other app off it for as long as Onion Board runs."""
    nat.hold.ob_eng_open_fail(0b1111 | 1 << 31)     # (bit 31: as asked works the second time)
    try:
        assert nat.open(HEAR, "some speakers", null=True)
        assert nat.open_way(HEAR) == 0
    finally:
        nat.hold.ob_eng_open_fail(0)
        nat.close(HEAR)


@needs_dll
@pytest.mark.parametrize("lane", [SEND, nativeengine.LANE_STREAM, nativeengine.LANE_COPY])
def test_only_your_headphones_play_on_the_default_device_in_place_of_theirs(nat, lane):
    """What others hear (or a copy of it) on your speakers, because its cable wouldn't open:
    refused, the lane closed (the headphones may stand in, test above)."""
    ways = nat.open_ways()
    nat.hold.ob_eng_open_fail(0xFFFF & ~(1 << (len(ways) - 1)))   # (only the default opens)
    try:
        assert not nat.open(lane, "a cable", null=True)
        assert nat.open_way(lane) == -1 and not nat.alive(lane)
        assert nat.device[lane] is None
    finally:
        nat.hold.ob_eng_open_fail(0)
        nat.close(lane)


@needs_dll
@pytest.mark.skipif(sys.platform != "win32", reason="counts Windows handles")
def test_a_device_that_wont_open_leaves_no_handles_behind(nat):
    """The watchdog tries a device another app holds again and again: every try that failed
    left a handle open (miniaudio's stop event) for as long as the app ran."""
    def handles():
        n = ctypes.c_ulong()
        k32 = ctypes.windll.kernel32
        k32.GetProcessHandleCount(ctypes.c_void_p(-1), ctypes.byref(n))
        return n.value

    nat.hold.ob_eng_open_fail(0xFFFF)
    try:
        for _ in range(3):
            assert not nat.open(HEAR, "some speakers", null=True)
        before = handles()
        for _ in range(20):
            assert not nat.open(HEAR, "some speakers", null=True)
        assert handles() - before < 20      # (one per try would be 80 or more)
    finally:
        nat.hold.ob_eng_open_fail(0)


@needs_dll
def test_every_way_failing_refuses_the_lane(nat):
    nat.hold.ob_eng_open_fail(0xFFFF)
    try:
        assert not nat.open(HEAR, "some speakers", null=True)
        assert nat.open_way(HEAR) == -1 and not nat.alive(HEAR)
    finally:
        nat.hold.ob_eng_open_fail(0)
    assert nat.open(HEAR, "some speakers", null=True) and nat.open_way(HEAR) == 0
    nat.close(HEAR)


@needs_dll
@pytest.mark.skipif(sys.platform != "win32", reason="COM is Windows'")
def test_closing_a_lane_leaves_the_windows_thread_its_com():
    """Opened on a worker, closed on the window's thread: that thread keeps the
    single-threaded COM Qt set up on it (without it, Windows' file window hung the app)."""
    import ctypes
    ole = ctypes.windll.ole32
    n = nativeengine.NativeEngine(LIBS)
    n.close()
    opened, seen = [], []

    def kind():
        what, how = ctypes.c_int(-1), ctypes.c_int(-1)
        hr = ole.CoGetApartmentType(ctypes.byref(what), ctypes.byref(how))
        return hr & 0xFFFFFFFF, what.value, how.value

    def worker():
        opened.append(n.open(HEAR, None, null=True))

    def window():
        assert ole.OleInitialize(None) >= 0   # as Qt does
        try:
            for _ in range(3):
                t = threading.Thread(target=worker)
                t.start()
                t.join()
                before = kind()
                n.close(HEAR)
                seen.append(("window", before, kind()))
        finally:
            ole.OleUninitialize()

    t = threading.Thread(target=window)
    t.start()
    t.join()
    assert opened == [True] * 3
    closes = [(a, b) for who, a, b in seen if who == "window"]
    assert len(closes) == 3 and closes[0][0][1] in (0, 3)   # (0, 3: single-threaded)
    assert all(a == b == closes[0][0] for a, b in closes), closes


@needs_dll
@pytest.mark.skipif(sys.platform != "win32", reason="COM is Windows'")
def test_looking_up_a_device_leaves_the_windows_thread_its_com():
    """Outputs opened on the window's own thread (start-up, a re-scan) don't take away the
    single-threaded COM Qt set up on it: one real device did, and Windows' file window then
    hung the app. (The null device the other tests open never gets that far.)"""
    import ctypes
    ole = ctypes.windll.ole32
    look = nativeengine.NativeEngine(LIBS).hold.ob_eng_com_look
    seen, ways = [], []

    def kind():
        what, how = ctypes.c_int(-1), ctypes.c_int(-1)
        hr = ole.CoGetApartmentType(ctypes.byref(what), ctypes.byref(how))
        return hr & 0xFFFFFFFF, what.value, how.value

    def window():
        assert ole.OleInitialize(None) >= 0   # as Qt does
        try:
            seen.append(kind())
            for _ in range(3):
                ways.append(look())
                seen.append(kind())
        finally:
            ole.OleUninitialize()

    t = threading.Thread(target=window)
    t.start()
    t.join()
    if set(ways) != {1}:
        pytest.skip("no WASAPI here")
    assert seen[0][1] in (0, 3)   # (single-threaded)
    assert seen == [seen[0]] * 4


# ---------------------------------------------------------------- whole outputs

def _peak_hz(y):
    m = np.abs(np.fft.rfft(y[:, 0].astype(np.float64) * np.hanning(len(y))))
    return float(np.argmax(m)) * SR / len(y)


def _played(e, out, seconds):
    from enginemix import block
    return np.concatenate([block(e, out, B) for _ in range(int(seconds * SR) // B)])


@needs_dll
@pytest.mark.parametrize("speed,keep,want", [(1.5, True, 440.0), (0.7, True, 440.0),
                                             (2.0, False, 880.0), (0.5, False, 220.0)])
def test_the_live_speed_keeps_or_moves_the_pitch(speed, keep, want):
    """The live speed on the lane: Keep pitch holds a 440 Hz tone at 440, record-style
    moves it with the speed; finite and at its level throughout."""
    e = engine_for(("mon",))
    e.sound_speed, e.sound_keep_pitch = speed, keep
    e.play("song", tone(4.0, 440.0, 0.3), 1.0, loop=True)
    y = _played(e, "mon", 1.0)[SR // 4:]
    assert np.all(np.isfinite(y))
    assert _peak_hz(y) == pytest.approx(want, rel=0.03)
    assert 0.15 < np.abs(y).max() <= 0.45


@needs_dll
@pytest.mark.parametrize("fx", [{"reverb": 0.6}, {"bass": 9.0, "treble": -6.0},
                                {"crunch": 0.8}, {"echo": 0.7, "muffle": 0.5},
                                {"volume": 200.0}])
def test_the_live_effects_change_the_sound_and_stay_finite(fx):
    e = engine_for(("mon",))
    x = music(1.0, amp=0.2)
    e.play("song", x, 1.0, loop=True)
    dry = _played(e, "mon", 0.5)
    e.sound_fx = dict(fx)
    wet = _played(e, "mon", 0.5)
    assert np.all(np.isfinite(wet)) and np.abs(wet).max() <= 1.0
    assert not np.allclose(wet[SR // 10:], dry[SR // 10:len(wet)], atol=1e-3)
    e.sound_fx = {}
    back = _played(e, "mon", 1.0)
    assert np.all(np.isfinite(back))


@needs_dll
@pytest.mark.parametrize("out", ["main", "mon", "obs"])
def test_a_busy_output_is_finite_and_under_its_ceiling(out):
    """Every output's whole chain, set up as a busy session (a voice chat mode, the EQ,
    ducking, the limiter and mono, sounds over 100 %, a live pitch and effects)."""
    e = engine_for()
    e.dest = destination.resolve({"key": "discord"})
    e.eq_gains, e.eq_target = [4, 2, 0, -1, 2, 3, 1], "all"
    e.duck_db, e.sound_vol, e.mic_gate = -12.0, 1.5, False
    e.obs_vol, e.mon_vol = 0.8, 0.9
    e.sound_speed, e.sound_pitch = 1.2, 3.0
    e.sound_fx = {"reverb": 0.4, "bass": 6.0}
    e.play("song", music(1.0, amp=0.9), 1.0, loop=True)
    e.play("beep", tone(0.3, 880.0, 0.8), 1.0)
    y = _played(e, out, 1.5)
    assert np.all(np.isfinite(y))
    assert np.abs(y).max() <= 1.0
    assert np.abs(y[SR // 2:]).max() > 0.05     # it plays


@needs_dll
def test_volume_only_stages_make_no_pitch_buffers():
    """A sound's own stage that only changes its volume needs no pitch shifter: no 4 MiB
    pitch buffer on any output. Once one is pitched, every slot on that output has one."""
    from enginemix import block
    e = engine_for()
    n = e.native
    outs = ("main", "mon", "obs")
    lanes = [nativeengine.LANES[o] for o in outs]

    def blocks(k):
        for _ in range(k):
            for out in outs:
                block(e, out, B)
    had = [n.lane_counters(lane)["stage_pitch_bufs"] for lane in lanes]
    e.set_sound_live("a", (1.0, 0.0, (), 1.5))
    e.set_sound_live("b", (1.2, 0.0, ({"echo": 0.3},), 0.8))
    e.play("a", music(0.3), 0.9)
    e.play("b", music(0.3, seed=2), 0.9)
    blocks(6)
    slots = [n.lane_counters(lane)["stage_slots"] for lane in lanes]
    assert min(slots) >= 2
    for k, lane in enumerate(lanes):   # (one another test pitched here: every slot has one)
        assert n.lane_counters(lane)["stage_pitch_bufs"] == (slots[k] if had[k] else 0)
    e.set_sound_live("a", (1.0, 3.0, (), 1.5))
    blocks(3)
    for lane in lanes:
        k = n.lane_counters(lane)
        assert k["stage_pitch_bufs"] == k["stage_slots"]
