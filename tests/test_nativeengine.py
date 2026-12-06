"""The native playback engine (native/engine/obengine.cpp, soundboard/audio/nativeengine.py,
soundboard/audio/enginenative.py).

The DLL's lanes are checked offline (a pulled lane: ob_eng_render, no device) and on
miniaudio's null backend (a timer, no sound card): these need the DLL built
(scripts/buildtools/build_engine.py) and skip elsewhere. Its chain is held to the Python
stages it stands in for (the send limiter, mono, EQ, every destination mode, ducking, and
whole outputs against EngineBus). The engine's routing (which output a lane plays, and
handing one back to Python) is checked everywhere with a stand-in."""
from __future__ import annotations

import logging
import threading
import time

import numpy as np
import pytest

from soundboard.audio import livefx, nativeengine
from soundboard.audio.engine import SR, Engine
from soundboard.audio.engineparts import loop_xf, span
from soundboard.audio.eq import design
from soundboard.audio.reference.mixlegacy import EQ, Ducker, Processor
from soundboard.audio.sendfx import Limiter, SafetyLimiter, SmartMono
from soundboard.mic import destination

# the whole outputs are held to Python's reference mixers (soundboard/audio/reference)
pytestmark = pytest.mark.usefixtures("reference_mixers")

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


def test_a_missing_dll_isnt_loaded(tmp_path):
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
    before = sum(k["callback_us"])
    nat.render(HEAR, B)
    nat.render(HEAR, B)
    k = nat.lane_counters(HEAR)
    assert sum(k["callback_us"]) == before + 2
    assert k["callback_max_ns"] > 0 and k["late_callbacks"] == 0   # (a pulled lane is never late)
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
    from soundboard.audio.enginenative import NativeCopy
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
    from soundboard.audio.enginenative import NativeCopy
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
    assert h.ob_eng_open(nativeengine.NLANES + 2, None, 1, 10) == -1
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
def test_a_played_on_sound_is_let_go_of(nat, monkeypatch):
    x = tone(0.02)
    nat.play(HEAR, x, 1.0)
    nat.render(HEAR, SR // 10)
    assert nat.held() == 1
    monkeypatch.setattr(nativeengine, "IDLE_S", 0.0)
    nat._reaped = 0.0
    nat._reap()                    # asks the audio thread to unload it
    settle(nat)                    # ...which it does
    nat._reaped = 0.0
    nat._reap()
    assert nat.held() == 0


@needs_dll
def test_what_no_lane_plays_is_let_go_of_without_another_press(nat, monkeypatch):
    """The watchdog's tidy() unloads and forgets what was played on long ago: its memory
    doesn't wait for the next press."""
    nat.play(HEAR, tone(0.02), 1.0)
    nat.render(HEAR, SR // 10)
    monkeypatch.setattr(nativeengine, "IDLE_S", 0.0)
    nat._reaped = 0.0
    nat.tidy()                     # asks the lane to unload it
    settle(nat)
    nat._reaped = 0.0
    nat.tidy()
    assert nat.held() == 0


@needs_dll
def test_a_sound_is_let_go_of_only_once_every_lane_has(nat, monkeypatch):
    heard(nat, SEND)
    x = tone(0.02)
    nat.play(HEAR, x, 1.0)
    nat.play(SEND, x, 1.0)
    nat.render(HEAR, SR // 10)
    nat.render(SEND, SR // 10)
    monkeypatch.setattr(nativeengine, "IDLE_S", 0.0)
    nat._reaped = 0.0
    nat._reap()
    settle(nat, HEAR)              # one lane let go: not yet
    nat._reaped = 0.0
    nat._reap()
    assert nat.held() == 1
    settle(nat, SEND)              # both
    nat._reaped = 0.0
    nat._reap()
    assert nat.held() == 0


@needs_dll
def test_a_sound_a_stalled_lane_still_holds_plays_again(nat, monkeypatch):
    """A lane that stopped mixing (a device unplugged or asleep) never applies an unload:
    the pad still plays everywhere else (loaded afresh), and no more are let go meanwhile."""
    heard(nat, SEND)
    x, y = tone(0.02), tone(0.02, 880.0)
    for lane in (HEAR, SEND):
        nat.play(lane, x, 1.0)
        nat.play(lane, y, 1.0)
        nat.render(lane, SR // 10)
    monkeypatch.setattr(nativeengine, "IDLE_S", 0.0)
    nat._reaped = 0.0
    nat._reap()                    # both asked to go; SEND (stalled) never takes it
    settle(nat, HEAR)
    assert nat.play(HEAR, x, 1.0)  # (was refused: the pad stayed silent)
    assert nat.render(HEAR, 480).any()
    nat._reaped = 0.0
    nat._reap()
    assert nat.held() == 3         # x twice (old and new), y once; the new x not let go
    settle(nat, SEND)              # SEND mixes again: the old ones go
    nat._reaped = 0.0
    nat._reap()
    assert not nat._leaving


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
    n = nativeengine.NativeEngine(LIBS)
    real_open = nativeengine.NativeEngine.open.__wrapped__   # (conftest opens null devices)
    try:
        assert not real_open(n, HEAR, "no such device anywhere 1234567890")
        assert n.device[HEAR] is None and not n.play(HEAR, tone(), 1.0)
    finally:
        n.close()


# ------------------------------------------------------------------- pushed sources

@needs_dll
def test_a_ring_waits_for_its_cushion_then_plays_what_came(nat):
    """The radio's ring against engineparts.Ring set up as the engine's: the same wait
    for the cushion, fade-in, drift catch-up and stretch."""
    from soundboard.audio.reference.enginelegacy import Ring
    x = tone(0.3, f=300)
    ring = Ring(prefill_s=0.1, max_s=0.6, track_drift=True, grow_to_s=0.3)
    nat.params(HEAR, nativeengine.Params(radio=1.0))
    pre = int(0.1 * SR)   # the radio's cushion
    nat.write(HEAR, nativeengine.RING_RADIO, x[:pre])
    ring.write(x[:pre])
    assert not nat.render(HEAR, B).any()   # not a cushion and a block yet
    assert ring.read(B) is None
    nat.write(HEAR, nativeengine.RING_RADIO, x[pre:])
    ring.write(x[pre:])
    y = np.concatenate([nat.render(HEAR, B) for _ in range(10)])
    want = np.concatenate([ring.read(B) for _ in range(10)])
    np.testing.assert_allclose(y, want, atol=1e-6)
    assert y[int(0.004 * SR):].any() and abs(y[0, 0]) < 1e-6   # (faded in)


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

def run_both(n, lane, params, python, x=None, blocks=None):
    """`x` played on a heard pulled lane with `params`, and `python(block)` on the same
    blocks; both outputs, after the lane's first block."""
    x = music() if x is None else x
    heard(n, lane)
    n.params(lane, params)
    n.play(lane, x, 1.0)
    count = blocks or len(x) // B
    a = np.concatenate([n.render(lane, B) for _ in range(count)])
    b = np.concatenate([python(x[i * B:(i + 1) * B].copy()) for i in range(count)])
    return a[B:], b[B:]


def mono_params(**kw):
    p = nativeengine.Params(**kw)
    coef, tune = nativeengine.mono_tune()
    p.mono_coef[:] = [float(c) for c in coef]
    p.mono_tune[:] = [float(t) for t in tune]
    return p


@needs_dll
def test_the_send_limiter_is_the_python_one(nat):
    a, b = run_both(nat, SEND, nativeengine.Params(limiter=1), Limiter(SR).process,
                    x=music(amp=1.0))
    np.testing.assert_array_equal(a, b)
    assert np.abs(a).max() <= 10 ** (-3 / 20) + 1e-6


@needs_dll
def test_the_safety_limiter_is_the_python_one(nat):
    a, b = run_both(nat, HEAR, nativeengine.Params(safety=1), SafetyLimiter(SR).process,
                    x=music(amp=1.0))
    np.testing.assert_array_equal(a, b)


@needs_dll
@pytest.mark.parametrize("which", ["limiter", "safety"])
def test_a_limiter_resting_through_silence_is_the_python_one(nat, which):
    """Cutting hard, then a second of silence (where it rests and isn't run), then loud
    again: the same samples as Python's, which runs it all the way."""
    lane, params, py = ((SEND, nativeengine.Params(limiter=1), Limiter(SR)) if which == "limiter"
                        else (HEAR, nativeengine.Params(safety=1), SafetyLimiter(SR)))
    x = np.concatenate([music(0.5, amp=1.0), np.zeros((SR, 2), np.float32),
                        music(0.5, amp=1.0, seed=3)])
    skips = nat.lane_counters(lane).get("limiter_skips", 0)
    a, b = run_both(nat, lane, params, py.process, x=x)
    np.testing.assert_array_equal(a, b)
    assert np.abs(a[-SR // 4:]).max() > 0.1
    assert nat.lane_counters(lane)["limiter_skips"] > skips + 50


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


@needs_dll
def test_phase_aware_mono_is_the_python_one(nat):
    a, b = run_both(nat, SEND, mono_params(send_shape=1, mono=1), SmartMono(SR).process)
    np.testing.assert_array_equal(a, b)


@needs_dll
@pytest.mark.parametrize("gains", [[5, 3, 0, -1, 1, 1, 0], [-12, -12, -2, 5, 6, -8, -12]])
def test_the_eq_is_the_python_one(nat, gains):
    eq = EQ(SR, fade_in=True)   # (as the engine makes it: switched on, it fades in)
    p = nativeengine.Params(eq_sounds=1, eq_key=1, eq=nativeengine.sos(design(gains, SR)))
    a, b = run_both(nat, HEAR, p, lambda y: eq.process(y, gains))
    np.testing.assert_allclose(a, b, atol=1e-5)


CUSTOM = destination.Dest("custom", "custom", ceiling=8000, bass=0.5, comp=0.8, mono=True,
                          custom=True, lowcut=60)


@needs_dll
@pytest.mark.parametrize("dest", [d for d in destination.all_modes(None) if d.active] + [CUSTOM],
                         ids=lambda d: d.key)
def test_every_destination_mode_is_the_python_one(nat, dest):
    proc = Processor(SR)
    lp, bp, cut, ceil = destination._designs(dest.bass > 0, dest.lowcut, dest.ceiling, SR)
    p = mono_params(send_shape=1, dest_on=1, dest_key=1, bass=dest.bass, comp=dest.comp,
                    dest_mono=int(dest.mono), lp=nativeengine.sos(lp), bp=nativeengine.sos(bp),
                    cut=nativeengine.sos(cut), ceil=nativeengine.sos(ceil))
    a, b = run_both(nat, SEND, p, lambda y: proc.process(y, dest))
    np.testing.assert_allclose(a, b, atol=1e-5)


@needs_dll
def test_ducking_is_the_python_one(nat):
    """The sounds go down while the mic hears talking, as Ducker turns them."""
    heard(nat, SEND)
    nat.params(SEND, nativeengine.Params(send_shape=1, duck_db=-12.0, mic_on=1, mic=0.0))
    x = np.full((SR * 2, 2), 0.3, np.float32)
    nat.play(SEND, x, 1.0)
    rng = np.random.default_rng(3)
    duck = Ducker(SR)
    pre = int(0.015 * SR)
    mic = (rng.standard_normal((SR * 2 + pre + B, 2)) * 1e-3).astype(np.float32)
    mic[SR // 2:SR] *= 100.0          # talking for half a second
    nat.write(SEND, nativeengine.RING_MIC, mic[:pre])
    a, b = [], []
    for i in range(len(x) // B):
        nat.write(SEND, nativeengine.RING_MIC, mic[pre + i * B:pre + (i + 1) * B])
        a.append(nat.render(SEND, B))
        g = duck.process(mic[i * B:(i + 1) * B], B, -12.0)
        b.append(x[i * B:(i + 1) * B] * g)
    a, b = np.concatenate(a)[2 * B:], np.concatenate(b)[2 * B:]
    assert a.min() < 0.3 * 10 ** (-10 / 20)   # it went down
    np.testing.assert_allclose(a, b, atol=2e-4)


def engine_for(outs=("main", "mon", "obs")):
    e = Engine()
    for o in outs:
        setattr(e, f"{o}_stream", FakeStream())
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


@needs_dll
@pytest.mark.parametrize("out", ["main", "mon", "obs"])
def test_a_whole_output_is_the_python_one(out):
    """Every output's whole chain, set up as a busy session (a voice chat mode, the EQ,
    ducking, the limiter and mono, sounds over 100 %, the radio, a captured program and
    the mic in), against EngineBus making the same output."""
    e = engine_for()
    e.dest = destination.resolve({"key": "discord"})
    e.eq_gains, e.eq_target = [4, 2, 0, -1, 2, 3, 1], "all"
    e.duck_db, e.sound_vol, e.mic_gate = -12.0, 1.5, False
    e.radio_live = e.radio_monitor = True
    e.obs_voice, e.obs_vol, e.mon_vol = True, 0.8, 0.9
    n = nativeengine.NativeEngine(LIBS)
    lane = nativeengine.LANES[out]
    try:
        n.close()
        heard(n, lane)
        e.native = n
        src = e.add_aux("game")
        src.monitor = True
        e.play("song", music(1.0, amp=0.3), 0.9)
        rng = np.random.default_rng(5)
        radio = music(1.2, amp=0.15, seed=7)
        prog = music(1.2, amp=0.15, seed=9)
        mic = (rng.standard_normal((int(1.2 * SR), 2)) * 0.02).astype(np.float32)
        mic[SR // 3:SR // 2] *= 10.0
        work = {"main": e._main, "mon": e._mon, "obs": e._obs}[out]
        py, nv = [], []
        for i in range(int(1.0 * SR) // B):
            sl = slice(i * B, (i + 1) * B)
            e.feed_radio(radio[sl])
            e.feed_aux(src, prog[sl])
            e._mic(mic[sl])
            assert e._native_ok(out)
            o = np.zeros((B, 2), np.float32)
            work(o, B)
            py.append(o)
            nv.append(n.render(lane, B))
        a, b = np.concatenate(nv)[4 * B:], np.concatenate(py)[4 * B:]
        assert np.abs(b).max() > 0.05
        # (the Python side's filters run in float32: the lane's in doubles)
        np.testing.assert_allclose(a, b, atol=1e-4)
    finally:
        n.close()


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
    nat.play(HEAR, x, 1.0)
    out, st, nxt = [], 0.0, 0
    for i in range(len(x) // block):
        if i * block >= nxt:
            st = float(rng.choice([-12, -7, -5, 0, 3, 7, 12, 19, 24, 36]))
            nxt += int(rng.uniform(0.15, 0.5) * SR)
        nat.params(HEAR, pitch_params(st))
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


def run_engine(e, out, frames, n, lane, change=None):
    """`out` made by EngineBus and by its lane, block by block (`change(e, i)` before
    block i); both, after the first few blocks."""
    work = {"main": e._main, "mon": e._mon, "obs": e._obs}[out]
    py, nv = [], []
    for i in range(frames // B):
        if change is not None:
            change(e, i)
        assert e._native_ok(out)
        o = np.zeros((B, 2), np.float32)
        work(o, B)
        py.append(o)
        nv.append(n.render(lane, B))
    return np.concatenate(nv)[4 * B:], np.concatenate(py)[4 * B:]


@needs_dll
@pytest.mark.parametrize("speed", [0.025, 0.1, 0.5, 0.8, 1.3, 2.0, 3.7, 10.0, 40.0])
@pytest.mark.parametrize("kind", ["one-shot", "loop", "int16"])
def test_the_live_speed_is_the_python_one(speed, kind):
    """Sounds read at the live speed (faster ones lowpassed first, a one-shot's ends
    continued), with keep pitch's correction through the pitch shifter, and the app's own
    playback left at speed 1 and unshifted: the whole headphones output against EngineBus."""
    e = engine_for(("mon",))
    # (Keep pitch past four octaves, ~0.06x, has no Python reference: see the Redline test)
    e.sound_speed, e.sound_keep_pitch = speed, abs(12 * np.log2(speed)) <= 48
    n = nativeengine.NativeEngine(LIBS)
    try:
        n.close()
        heard(n, HEAR)
        e.native = n
        x = music(0.4 if kind == "one-shot" else 0.15, amp=0.3)
        if kind == "int16":
            x = (x * 32767).astype(np.int16)
        e.play("song", x, 0.9, loop=kind != "one-shot")
        e.play("beep:preview", tone(0.6, 660.0, 0.1), 1.0)   # (the app's own: fixed)
        a, b = run_engine(e, "mon", int(0.7 * SR), n, HEAR)
        assert np.abs(b).max() > 0.05
        np.testing.assert_allclose(a, b, atol=1e-4)
    finally:
        n.close()



def sound_voice_spec(preset):
    from soundboard import voicefx
    return {"enabled": True, "effects": {t: dict(c, on=True)
                                         for t, c in voicefx.PRESETS[preset].items()}}


@needs_dll
@pytest.mark.parametrize("preset", ["Deep voice", "Cathedral", "Male voice", "Megaphone"])
def test_a_voice_on_the_sounds_is_the_python_one(preset, monkeypatch):
    """The Live controls setup's voice on your sounds, run by each lane's own C++ chain:
    on, changed to another voice, off and on again, against EngineBus doing the same."""
    from soundboard.voicefx import native as vnative
    monkeypatch.setattr(vnative, "_libs", LIBS)   # (the voice effects' C++, as the app has it)
    e = engine_for(("mon",))
    n = nativeengine.NativeEngine(LIBS)
    try:
        n.close()
        heard(n, HEAR)
        e.native = n
        e.sound_speed, e.sound_pitch = 1.3, 2.0   # (after the live speed and pitch)
        e.play("song", music(0.3, amp=0.3), 0.9, loop=True)
        e.play("beep:preview", tone(0.6, 660.0, 0.1), 1.0)   # (the app's own: no voice)
        plan = {0: sound_voice_spec(preset), 30: sound_voice_spec("Chipmunk"), 60: {},
                75: sound_voice_spec(preset)}

        def change(e, i):
            if i in plan:
                e.set_sound_voice(plan[i])
        a, b = run_engine(e, "mon", int(1.0 * SR), n, HEAR, change)
        assert np.abs(b).max() > 0.05
        np.testing.assert_allclose(a, b, atol=1e-4)
    finally:
        n.close()


def test_a_voice_on_the_sounds_with_python_only_effects_plays_without_it(monkeypatch,
                                                                           caplog):
    from soundboard.voicefx import native as vnative
    e = engine_native()
    e.play("pad", tone(), 1.0)
    monkeypatch.setattr(vnative, "all_native", lambda effects: False)
    e.set_sound_voice(sound_voice_spec("Deep voice"))
    with caplog.at_level(logging.WARNING, logger="soundboard"):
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
    from soundboard.voicefx import native as vnative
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
    from soundboard.voicefx import native as vnative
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
    from soundboard import voicefx
    from soundboard.voicefx import native as vnative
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


FX_PLANS = {
    "shelf": [{"bass": 9.0, "treble": -6.0}, {"bass": 9.0, "treble": 4.0, "muffle": 0.5}, {}],
    "crunch": [{"crunch": 0.6}, {"crunch": 0.9}, {}],
    "echo": [{"echo": 0.7}, {"echo": 0.3}, {}],
    "reverb": [{"reverb": 0.8}, {"reverb": 0.4}, {}],
    "all": [{"bass": 6.0, "crunch": 0.4, "echo": 0.5, "reverb": 0.6, "volume": 250.0},
            {"bass": 6.0, "crunch": 0.4, "echo": 0.5, "reverb": 0.6, "volume": 60.0},
            {"muffle": 0.3, "echo": 0.5, "volume": 100.0}, {}],
    "flush": [{"echo": 0.8, "reverb": 0.7}, "flush", {"echo": 0.8, "reverb": 0.7}],
}


@needs_dll
@pytest.mark.parametrize("plan", list(FX_PLANS))
def test_the_live_effects_are_the_python_ones(plan):
    """The Effects knobs on the sounds bus (livefx.LiveFx): turned on, moved, turned off
    (each fades out), stop all (they fade back to dry and start over), the volume over and
    under 100 %, and the silence after the sound, where it rests: the whole headphones
    output against EngineBus."""
    steps = list(FX_PLANS[plan])
    e = engine_for(("mon",))
    n = nativeengine.NativeEngine(LIBS)
    blocks = int(1.6 * SR) // B

    def change(e, i):
        step = steps[min(i * len(steps) * 2 // blocks, len(steps) - 1)]
        if step == "flush":
            e._fx_gen["sounds"] = e._fx_gen.get("sounds", 0) + 1
            step = {}
            steps[steps.index("flush")] = steps[0]   # (once)
        e.sound_fx = livefx.clean(step)

    try:
        n.close()
        heard(n, HEAR)
        e.native = n
        e.play("song", music(0.7, amp=0.5), 0.9)
        a, b = run_engine(e, "mon", blocks * B, n, HEAR, change)
        assert np.abs(b).max() > 0.05
        np.testing.assert_allclose(a, b, atol=1e-5)
    finally:
        n.close()


# (block, sid, stage or None) steps: a sound's own live stage, as Edit sound sets it
ECHOEY = (1.25, 3.0, ({"echo": 0.5}, {"bass": 6.0, "volume": 150.0}), 1.5)
STAGE_PLANS = {
    "from the start, rings out": [(0, "a", ECHOEY)],
    "on mid-way, then off": [(10, "a", (0.8, -4.0, ({"reverb": 0.6},), 0.7)),
                             (60, "a", None)],
    "moved, a stage added and taken off": [
        (0, "a", (1.0, 0.0, ({"crunch": 0.5},), 1.0)),
        (30, "a", (1.0, 5.0, ({"crunch": 0.8}, {"muffle": 0.4}), 2.0)),
        (70, "a", (1.0, 5.0, ({"crunch": 0.8},), 2.0))],
    "two staged, one not, live speed and effects on": [
        (0, "a", (1.1, -2.0, ({"echo": 0.4},), 1.0)),
        (0, "b", (0.9, 0.0, ({"reverb": 0.5, "volume": 80.0},), 1.2))],
    "volume only, then pitched, then volume only again": [
        (0, "a", (1.0, 0.0, (), 1.5)), (25, "a", (1.0, 4.0, (), 1.5)),
        (60, "a", (1.0, 0.0, (), 1.5))],
}


@needs_dll
@pytest.mark.parametrize("plan", list(STAGE_PLANS))
def test_a_sounds_own_live_stage_is_the_python_one(plan):
    """Sounds playing with their own live stage (livefx.SoundStage: read faster, shifted,
    each Live controls stage, the boost and the clip), set as they start or mid-way, moved
    and taken off (it fades out), a one-shot's echo ringing out past its end: the whole
    headphones output against EngineBus."""
    steps = STAGE_PLANS[plan]
    e = engine_for(("mon",))
    if plan.startswith("two"):
        e.sound_speed = 1.15
        e.sound_fx = {"bass": 4.0, "echo": 0.3}
    n = nativeengine.NativeEngine(LIBS)
    blocks = int(1.6 * SR) // B

    def change(e, i):
        for at, sid, stage in steps:
            if at == i and at:
                e.set_sound_live(sid, stage)

    try:
        n.close()
        heard(n, HEAR)
        e.native = n
        for at, sid, stage in steps:
            if at == 0:
                e.set_sound_live(sid, stage)
        e.play("a", music(0.6, amp=0.4), 0.9)
        e.play("b", music(0.5, amp=0.3, seed=2), 0.8, loop=True)
        e.play("c", tone(0.4, 330.0, 0.2), 0.7)
        a, b = run_engine(e, "mon", blocks * B, n, HEAR, change)
        assert np.abs(b).max() > 0.05
        np.testing.assert_allclose(a, b, atol=1e-4)
    finally:
        n.close()


@needs_dll
def test_volume_only_stages_make_no_pitch_buffers():
    """A sound's own stage that only changes its volume needs no pitch shifter: no 4 MiB
    pitch buffer on any output. Once one is pitched, every slot on that output has one."""
    e = engine_for()
    n = nativeengine.NativeEngine(LIBS)
    outs = {"main": e._main, "mon": e._mon, "obs": e._obs}
    lanes = [nativeengine.LANES[o] for o in outs]

    def blocks(k):
        for _ in range(k):
            for out, work in outs.items():
                assert e._native_ok(out)   # (sends the lane its settings)
                work(np.zeros((B, 2), np.float32), B)
            for lane in lanes:
                n.render(lane, B)
    try:
        n.close()
        for lane in lanes:
            heard(n, lane)
        e.native = n
        bufs = n.counters()["pitch_bufs"]
        e.set_sound_live("a", (1.0, 0.0, (), 1.5))
        e.set_sound_live("b", (1.2, 0.0, ({"echo": 0.3},), 0.8))
        e.play("a", music(0.3), 0.9)
        e.play("b", music(0.3, seed=2), 0.9)
        blocks(6)
        slots = [n.lane_counters(lane)["stage_slots"] for lane in lanes]
        assert min(slots) >= 2
        assert n.counters()["pitch_bufs"] == bufs or all(
            n.lane_counters(lane)["stage_pitch_bufs"] == slots[k]   # (pitched here before)
            for k, lane in enumerate(lanes))
        e.set_sound_live("a", (1.0, 3.0, (), 1.5))
        blocks(3)
        for lane in lanes:
            k = n.lane_counters(lane)
            assert k["stage_pitch_bufs"] == k["stage_slots"]
    finally:
        n.close()


# (pitch, effects) steps for the radio's or the programs' live pitch and effects
BUS_PLANS = {
    "pitch": [(5.0, {}), (5.0, {}), (-7.0, {}), (0.0, {})],
    "effects": [(0.0, {"bass": 6.0, "echo": 0.6}), (0.0, {"reverb": 0.7, "volume": 150.0}),
                (0.0, {})],
    "both, then a flush": [(3.0, {"crunch": 0.5, "echo": 0.7}), "flush",
                           (-4.0, {"muffle": 0.4, "reverb": 0.5, "volume": 70.0})],
}


@needs_dll
@pytest.mark.parametrize("plan", list(BUS_PLANS))
@pytest.mark.parametrize("bus", ["radio", "apps"])
@pytest.mark.parametrize("out", ["main", "mon"])
def test_the_radio_and_programs_live_pitch_and_effects_are_the_python_ones(out, bus, plan):
    """The radio's or the captured programs' (two of them, summed first) own live pitch and
    effects (EngineRender._live): on, moved, off (each fades out), stopping the radio (a
    flush), with a sound playing next to them through their own: what's sent and the
    headphones against EngineBus."""
    lane = nativeengine.LANES[out]
    steps = list(BUS_PLANS[plan])
    e = engine_for((out,))
    e.dest = destination.resolve({"key": "discord"}) if out == "main" else None
    e.radio_live = e.radio_monitor = True
    n = nativeengine.NativeEngine(LIBS)
    blocks = int(1.4 * SR) // B
    radio = music(1.6, amp=0.3, seed=7)
    progs = [music(1.6, amp=0.2, seed=9), music(1.6, amp=0.2, seed=11)]
    srcs = []

    def change(eng, i):
        step = steps[min(i * len(steps) // blocks, len(steps) - 1)]
        if step == "flush":
            eng._fx_gen[bus] = eng._fx_gen.get(bus, 0) + 1
            k = steps.index("flush")
            steps[k] = steps[k - 1]   # (once)
            step = steps[k]
        st, fx = step
        setattr(eng, f"{bus}_pitch", st)
        setattr(eng, f"{bus}_fx", livefx.clean(fx))
        sl = slice(i * B, (i + 1) * B)
        if bus == "radio":
            eng.feed_radio(radio[sl])
        else:
            for src, x in zip(srcs, progs):
                eng.feed_aux(src, x[sl])
    try:
        n.close()
        heard(n, lane)
        e.native = n
        if bus == "apps":
            for k in ("game", "music"):
                src = e.add_aux(k)
                src.monitor = True
                srcs.append(src)
        e.play("song", music(0.5, amp=0.2, seed=3), 0.8)
        a, b = run_engine(e, out, blocks * B, n, lane, change)
        assert np.abs(b).max() > 0.05
        np.testing.assert_allclose(a, b, atol=1e-4)
    finally:
        n.close()


# a sound's volume line (SoundMeta.volume_line): seconds from its start (or, < 0, before
# its end), level, bend
LINE = ((0.0, 0.1, 0.0), (0.12, 1.0, 0.6), (0.3, 0.4, -0.8), (-0.15, 0.9, 0.3), (0.0, 0.0, 0.0))
LINE_PLANS = {
    "as it plays": dict(),
    "at the live speed": dict(speed=1.37),
    "slowed, with keep pitch": dict(speed=0.8, keep=True),
    "with its own live stage": dict(stage=(1.2, 2.0, ({"echo": 0.4},), 1.3)),
    "dragged mid-way, then taken off": dict(drag=True),
    "with a fade-out it replaces": dict(fade_out=0.2),
    "a long bendy line, sought back and on": dict(line=tuple(
        (round(0.9 * k / 255, 5), round(0.5 + 0.5 * np.sin(k * 0.7), 4),
         round(float(np.sin(k * 1.3)), 3)) for k in range(256)), seek=True),
    "a long bendy line, sped up and dragged": dict(line=tuple(
        (round(0.9 * k / 255, 5), round(0.5 + 0.5 * np.cos(k * 0.4), 4),
         round(float(np.cos(k)), 3)) for k in range(256)), speed=1.6, drag=True),
}


@needs_dll
@pytest.mark.parametrize("plan", list(LINE_PLANS))
def test_a_sounds_volume_line_is_the_python_one(plan):
    """A one-shot playing with its volume line (volumeline.gain over where it's read): as
    it is, at the live speed, slowed, with its own live stage, a line dragged while it
    plays and then taken off (its plain fades again), a line in place of its fade-out:
    what's sent against EngineBus."""
    cfg = LINE_PLANS[plan]
    e = engine_for(("main",))
    e.dest = destination.resolve({"key": "discord"})
    e.sound_speed = cfg.get("speed", 1.0)
    e.sound_keep_pitch = cfg.get("keep", False)
    n = nativeengine.NativeEngine(LIBS)

    def change(eng, i):
        if cfg.get("seek") and i in (30, 45):
            eng.seek("song", 0.1 if i == 30 else 0.6)   # (back, then on past where it was)
        if not cfg.get("drag"):
            return
        if i == 20:
            eng.set_line("song", [[0.0, 1.0, 0.0], [0.4, 0.2, 0.5], [0.0, 1.0, 0.0]])
        elif i == 50:
            eng.set_line("song", None)
    try:
        n.close()
        heard(n, SEND)
        e.native = n
        v = e.play("song", music(0.9, amp=0.4), 0.9, line=cfg.get("line", LINE),
                   fade_out=cfg.get("fade_out", 0.0))
        assert v is not None and v.line is not None
        if "stage" in cfg:
            v.live = cfg["stage"]
        a, b = run_engine(e, "main", int(1.2 * SR), n, SEND, change)
        assert np.abs(b).max() > 0.05
        np.testing.assert_allclose(a, b, atol=1e-4)
    finally:
        n.close()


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


@needs_dll
@pytest.mark.parametrize("out", ["main", "mon"])
def test_a_play_take_is_the_python_one(out):
    """Record from what's playing (Engine.start_play_take): the sounds as you hear them and
    the radio through its effects, at its volume, sent or not, no program, no mic. The
    lane's take against the blocks EngineBus appends, block for block."""
    lane = nativeengine.LANES[out]
    e = engine_for((out,))
    e.dest = destination.resolve({"key": "discord"}) if out == "main" else None
    e.radio_live = False   # (not sent: still in the take)
    e.radio_monitor = out == "mon"
    e.radio_vol, e.sound_vol = 0.7, 1.3
    e.radio_fx = livefx.clean({"echo": 0.5})
    n = nativeengine.NativeEngine(LIBS)
    radio = music(1.2, amp=0.3, seed=7)
    prog = music(1.2, amp=0.3, seed=9)
    try:
        n.close()
        heard(n, lane)
        e.native = n
        src = e.add_aux("game")
        src.monitor = True
        e.play("song", music(0.6, amp=0.3), 0.8)
        take = e.start_play_take()
        assert e.play_take_out == out
        work = {"main": e._main, "mon": e._mon}[out]
        got = []
        for i in range(int(0.9 * SR) // B):
            sl = slice(i * B, (i + 1) * B)
            e.feed_radio(radio[sl])
            e.feed_aux(src, prog[sl])
            assert e._native_ok(out)
            work(np.zeros((B, 2), np.float32), B)
            n.render(lane, B)
            got.append(n.take(lane))
        a, b = np.concatenate(got), np.concatenate(e.stop_play_take())
        assert len(a) == len(b) and np.abs(b).max() > 0.05
        np.testing.assert_allclose(a, b, atol=1e-5)
        assert take is not None
    finally:
        n.close()


@pytest.mark.parametrize("speed", [0.1, 0.5, 1.0, 1.00005, 1.3, 4.0, 10.0, 40.0])
@pytest.mark.parametrize("loop", [False, True])
@needs_dll
def test_python_reads_each_voice_where_its_render_would_have_it(speed, loop):
    """While a lane plays an output, Python keeps no place of its own: it reads the
    lane's (native_places), at the live speed the same place and the same end as its own
    mixing would have."""
    mixed = engine_for(("mon",))
    tracked, n = lane_engine(("mon",))
    try:
        for e in (mixed, tracked):
            e.sound_speed = speed
        x = tone(0.2)
        vm = mixed.play("pad", x, 1.0, loop=loop)
        vt = tracked.play("pad", x, 1.0, loop=loop)
        vf = tracked.play("beep:preview", x, 1.0)   # (the app's own: always speed 1)
        for _ in range(int(0.3 * SR) // B):
            mixed._render("mon", B)
            lane_block(tracked, n, "mon")
            n_ = len(x)
            want = vm.pos["mon"] % n_ if loop else vm.pos["mon"]
            got = vt.pos["mon"] % n_ if loop else vt.pos["mon"]
            assert got == pytest.approx(want, abs=0.05) or ("mon" in vm.done and "mon" in vt.done)
            assert ("mon" in vt.done) == ("mon" in vm.done)
        assert "mon" in vf.done
    finally:
        n.close()


# ------------------------------------------------------------------- the routing

class FakeNative:
    """Stands in for NativeEngine: notes what the engine asks of it."""

    def tidy(self):
        pass

    def __init__(self):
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

    def is_open(self, lane):
        return self.device[lane] is not None

    def alive(self, lane):
        return self.is_open(lane) and self.live[lane]

    def heard(self, lane):
        return self.on[lane]

    def peak(self, lane):
        return 0.25

    def meter(self, lane):
        return 0.25, 0.125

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
    o = np.zeros((B, 2), np.float32)
    {"main": e._cb_main, "mon": e._cb_mon, "obs": e._cb_obs}[out](o, B, None, None)
    return o


def tick(e, out):
    """A block, then the UI's tick (what the lanes hold is read then)."""
    o = block(e, out)
    e.native_tick()
    return o


# ------------------------------------------------------------------- Python not mixing

def test_while_a_lane_plays_python_mixes_nothing(monkeypatch):
    e = engine_native()
    e.play("pad", tone(), 1.0)
    for out in ("main", "mon", "obs"):
        block(e, out)          # (Python fades out over this one)
    mixed = []
    for name in ("_main", "_mon", "_obs", "_render"):
        monkeypatch.setattr(e, name, lambda *a, _n=name, **k: mixed.append(_n))
    for out in ("main", "mon", "obs"):
        for _ in range(2, 6):
            assert not block(e, out).any()
        assert e.native.heard(nativeengine.LANES[out])
    assert not mixed
    e.native_tick()
    assert min(e.level_main, e.level_mon, e.level_obs) >= 0.25   # (the lane's peak)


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
        v.stopping = True
        e.native_places()
        assert "mon" in v.done
    finally:
        n.close()


def test_the_rings_python_would_read_are_drained_while_the_lane_plays():
    e = engine_native()
    e.play("pad", tone(), 1.0)
    src = e.add_aux("game")
    src.monitor = True
    block(e, "mon")
    block(e, "mon")
    chunk = music(B / SR, amp=0.1)
    for _ in range(int(1.5 * SR) // B):
        e.feed_aux(src, chunk)
        e.feed_radio(chunk)
        block(e, "mon")
    assert e.native.heard(HEAR)
    # read as fast as they're written: never over their most, so nothing was skipped
    assert src.ring_mon.overflows == 0 and e.ring_rmon.overflows == 0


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
    for _ in range(3):
        took = len(take)
        block(e, "main")
        assert len(take) == took + 1 and float(take[-1].max()) == 0.5   # the lane's block
    e.stop_play_take()
    block(e, "main")
    assert not {c[1]: c[2] for c in e.native.did("params")}[nativeengine.LANE_SEND].take


def test_past_the_lanes_speed_it_plays_at_their_limit():
    """(The controls never go there: the lanes' range covers Redline times a sound's own.)"""
    e = engine_native()
    v = e.play("pad", tone(2.0), 1.0)
    for _ in range(2):
        block(e, "mon")
    at = v.pos["mon"]
    e.sound_speed = 100.0
    assert not block(e, "mon").any() and e.native.heard(HEAR)
    assert {c[1]: c[2] for c in e.native.did("params")}[HEAR].speed == nativeengine.MAX_SPEED
    assert v.pos["mon"] == pytest.approx(at + nativeengine.MAX_SPEED * B, abs=2)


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


def test_the_mic_pump_only_tracks_python_and_hands_back_what_it_sent():
    e = engine_native(direct=True)
    v = e.play("pad", tone(), 1.0)
    e._last_cb["main"] = 0.0
    assert e._native_pump_track(B) and v.pos["main"] == B
    # the stall watch sees what's sent being made (else it reopens the mic every 0.5 s)
    assert time.monotonic() - e._last_cb["main"] < 1.0
    e.main_tap = []
    e._native_params("main")   # (as _native_pump_ok sends them)
    assert e._native_pump_track(B) and v.pos["main"] == 2 * B
    assert e._native_pump_track(B) and float(e.main_tap[-1].max()) == 0.25


def test_an_also_play_on_device_added_while_sending_gets_the_send_lane():
    """Setup -> Devices -> Also play on, a device added (or taken off) while the send lane
    already plays: its new copies bits reach C++ (else the new device stays silent)."""
    from soundboard.audio.enginenative import NativeCopy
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
    v = e.play("pad", tone(), 1.0)
    for out in ("main", "mon", "obs"):
        block(e, out)          # (Python fades out over this one)
        assert not block(e, out).any()
        assert e.native.heard(nativeengine.LANES[out])
        assert v.pos[out] == 2 * B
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
    from soundboard.audio.enginenative import MAX_ST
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
    from soundboard.audio.enginenative import MAX_ST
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
    with caplog.at_level(logging.WARNING, logger="soundboard"):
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
    from soundboard.audio import engine as eng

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
    e.native.open = lambda lane, name: False
    e.set_mon_device("Headphones")
    assert e.mon_stream is None and "isn't available" in e.errors["mon"]
    assert e._key_due("mon", time.monotonic() + 60) == "retry"
    e.native.open = lambda lane, name: True   # (free again)
    e.set_mon_device("Headphones")
    assert e.mon_stream is not None and "mon" not in e.errors


def test_an_output_whose_lane_stopped_playing_is_opened_again():
    e = engine_native()
    e.names["mon"] = "Headphones"
    e.mon_stream = FakeStream()
    now = time.monotonic()
    e._last_cb["mon"] = now   # (its stream's callback still runs)
    assert e._key_due("mon", now) is None
    e.native.live[HEAR] = False   # unplugged, or taken by another app
    assert e._key_due("mon", now) is None   # (a moment's grace)
    e._last_cb["mon"] = now + 2
    assert e._key_due("mon", now + 2) == "lane"
    e.native.live[HEAR] = True
    assert e._key_due("mon", now + 3) is None and "mon" not in e._lane_down


def test_a_lane_that_raises_is_silent_and_says_so_once(monkeypatch, caplog):
    e = engine_native()
    e.play("pad", tone(), 1.0)

    def boom(out):
        raise RuntimeError("no")
    monkeypatch.setattr(e, "_native_params", boom)
    with caplog.at_level(logging.ERROR, logger="soundboard"):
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


def mon_engine(mode, n):
    """An engine whose headphones' lane plays `mode` from its first block (no fade: the
    lane comes in already switched, and EngineBus starts on that path), with a song, a
    preview and a program playing, the radio live and listened to, and the mic coming in."""
    e = engine_for(("main", "mon"))
    e.dest = destination.resolve({"key": "discord"})
    e.eq_gains, e.eq_target = [4, 2, 0, -1, 2, 3, 1], "all"
    e.duck_db, e.sound_vol, e.mic_gate = -12.0, 1.4, True
    e.radio_live = e.radio_monitor = True
    e.mon_vol = 0.9
    if mode in ("hear", "sent"):
        e.mic_check = True
    elif mode == "mine":
        e.mic_check, e.sending = True, False
    elif mode == "voice":
        e.voice_test = True
    else:
        e.monitor_sounds = False
    e._last_cb["main"] = time.monotonic() if mode == "sent" else 0.0
    n.close()
    heard(n, HEAR)   # (its fade in, before anything that remembers what it played)
    n.active(HEAR, False)   # (unheard: it switches at once)
    e.native = n
    assert e._native_ok("mon") and e._nat_mon == mode
    n.active(HEAR, True)
    e._mon_path = MON_PATHS[mode]
    return e


@needs_dll
@pytest.mark.parametrize("mode", ["hear", "mine", "voice", "previews", "sent"])
def test_every_way_of_hearing_yourself_is_the_python_one(mode):
    """The headphones' lane in each way you hear yourself (mic check as others hear it, mic
    check with only your voice out, Test voice, previews alone, what's sent itself) against
    EngineBus._mon making the same block."""
    n = nativeengine.NativeEngine(LIBS)
    try:
        e = mon_engine(mode, n)
        src = e.add_aux("game")
        src.monitor = True
        e.play("song", music(1.0, amp=0.3), 0.9)
        e.play("pv", music(1.0, amp=0.2, seed=4), 0.7, preview=True, only="mon")
        rng = np.random.default_rng(5)
        radio = music(1.2, amp=0.15, seed=7)
        prog = music(1.2, amp=0.15, seed=9)
        mic = (rng.standard_normal((int(1.2 * SR), 2)) * 0.02).astype(np.float32)
        mic[SR // 3:SR // 2] *= 10.0
        py, nv = [], []
        for i in range(int(1.0 * SR) // B):
            sl = slice(i * B, (i + 1) * B)
            e.feed_radio(radio[sl])
            e.feed_aux(src, prog[sl])
            e._mic(mic[sl])
            if mode == "sent":   # what's sent made by EngineBus, into the headphones' ring
                e._last_cb["main"] = time.monotonic()   # (as the send lane hands it over)
                sent = np.zeros((B, 2), np.float32)
                e._main(sent, B)
                n.write(HEAR, nativeengine.RING_SENT, sent)
            assert e._native_ok("mon") and e._nat_mon == mode
            o = np.zeros((B, 2), np.float32)
            e._mon(o, B)
            py.append(o)
            nv.append(n.render(HEAR, B))
        a, b = np.concatenate(nv)[4 * B:], np.concatenate(py)[4 * B:]
        assert np.abs(b).max() > 0.05
        np.testing.assert_allclose(a, b, atol=1e-4)
    finally:
        n.close()


@needs_dll
def test_switching_mic_check_on_mid_song_fades_and_lands_on_the_python_one():
    n = nativeengine.NativeEngine(LIBS)
    try:
        e = mon_engine("previews", n)
        e.monitor_sounds = True
        e.play("song", tone(2.0, amp=0.3), 0.9)
        mic = tone(2.0, f=200.0, amp=0.05)
        nv, py = [], []
        for i in range(int(1.5 * SR) // B):
            if i == 30:
                e.mic_check = True
            e._mic(mic[i * B:(i + 1) * B])
            assert e._native_ok("mon")
            o = np.zeros((B, 2), np.float32)
            e._mon(o, B)
            py.append(o)
            nv.append(n.render(HEAR, B))
        a = np.concatenate(nv)
        assert e._nat_mon == "hear"
        # through silence, not a jump: the fade-out block ends near silence, then it's back
        # (with no whole silent block in between: the next one fades in)
        lv = [float(np.abs(x[-B // 16:]).max()) for x in nv[28:40]]
        assert min(lv) < 0.25 * max(lv)
        assert np.abs(np.diff(a[:, 0])).max() < 0.1   # (a 440 Hz tone at 0.3: no click)
        # ... and once the limiters have the same past, it's EngineBus's again
        np.testing.assert_allclose(a[-SR // 4:], np.concatenate(py)[-SR // 4:], atol=2e-3)
    finally:
        n.close()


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
@pytest.mark.parametrize("out", ["main", "mon"])
def test_the_playing_meter_is_the_python_one(out):
    """What's playing before the mic (EngineBus._bus's `play`: sounds after their volume,
    over 100 % too, the radio and a program at theirs), from each lane that has the meter
    (the stream output has none)."""
    e = engine_for((out,))
    e.radio_live = e.radio_monitor = True
    e.radio_vol, e.sound_vol = 0.6, 1.4
    lane = nativeengine.LANES[out]
    n = nativeengine.NativeEngine(LIBS)
    try:
        n.close()
        heard(n, lane)
        e.native = n
        src = e.add_aux("game")
        src.live = src.monitor = src.stream = True
        e.play("song", music(0.5, amp=0.3), 0.9)
        radio, prog = music(1.0, amp=0.4, seed=7), music(1.0, amp=0.3, seed=9)
        work = {"main": e._main, "mon": e._mon, "obs": e._obs}[out]
        meters = []
        for i in range(int(0.8 * SR) // B):
            sl = slice(i * B, (i + 1) * B)
            e.feed_radio(radio[sl])
            e.feed_aux(src, prog[sl])
            assert e._native_ok(out)
            e.level_play = 0.0
            work(np.zeros((B, 2), np.float32), B)
            n.render(lane, B)
            meters.append((e.level_play, n.playing(lane)))
        py_m, nat_m = np.array(meters[4:]).T
        assert py_m.max() > 0.1 and py_m[-10:].max() > 0.1   # (radio and program, past the song)
        np.testing.assert_allclose(nat_m, py_m, atol=1e-4)
    finally:
        n.close()


@needs_dll
def test_test_voice_leaves_what_is_sent_on_its_lane_without_your_mic():
    e = engine_for(("main",))
    e.voice_test = True
    n = nativeengine.NativeEngine(LIBS)
    try:
        n.close()
        heard(n, SEND)
        e.native = n
        e.play("song", music(0.5, amp=0.3), 0.9)
        mic = (np.random.default_rng(2).standard_normal((SR, 2)) * 0.2).astype(np.float32)
        a, b = run_engine_fed(e, n, mic)
        assert np.abs(b).max() > 0.05
        np.testing.assert_allclose(a, b, atol=1e-4)
    finally:
        n.close()


def run_engine_fed(e, n, mic):
    py, nv = [], []
    for i in range(int(0.4 * SR) // B):
        e._mic(mic[i * B:(i + 1) * B])
        assert e._native_ok("main")
        o = np.zeros((B, 2), np.float32)
        e._main(o, B)
        py.append(o)
        nv.append(n.render(SEND, B))
    return np.concatenate(nv)[4 * B:], np.concatenate(py)[4 * B:]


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
            nat.play(HEAR, tone(), 1.0)
            time.sleep(0.1)
            assert nat.alive(HEAR)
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
def test_every_way_failing_refuses_the_lane(nat):
    nat.hold.ob_eng_open_fail(0xFFFF)
    try:
        assert not nat.open(HEAR, "some speakers", null=True)
        assert nat.open_way(HEAR) == -1 and not nat.alive(HEAR)
    finally:
        nat.hold.ob_eng_open_fail(0)
    assert nat.open(HEAR, "some speakers", null=True) and nat.open_way(HEAR) == 0
    nat.close(HEAR)
