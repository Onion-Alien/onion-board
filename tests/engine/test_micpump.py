"""The native mic pump (obengine.cpp's ob_mp_*, nativeengine.NativeEngine.mic_*, the native
path of micring.DirectMicStream and enginenative's MicPumpLink).

No real mic and no real mic effect anywhere: a thread here stands in for the effect,
publishing clean mic into a ring file in a temp folder, as test_directmic does. Needs the
DLL built (tools/buildtools/build_engine.py); skips elsewhere."""
from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time

import numpy as np
import pytest

from engine.playback import nativeengine
from engine.playback.engine import Engine
from engine.playback.enginenative import LANES, MicPumpLink
from engine.mic import directmic
from engine.mic import micring as dm

LIBS = nativeengine.load() if nativeengine._path().is_file() else None
needs_dll = pytest.mark.skipif(LIBS is None, reason="obengine isn't built here")
SEND = nativeengine.LANE_SEND
B = dm.BLOCK
SR = dm.RATE
pytestmark = needs_dll


@pytest.fixture
def ring_file(tmp_path):
    p = tmp_path / "ring2.bin"
    p.write_bytes(dm.new_ring_bytes())
    return p


def send_params(**kw) -> nativeengine.Params:
    """The send lane passing the mic through as it is (no limiter, no shaping)."""
    p = dict(send_shape=1, mic=1.0, mic_on=1, send=1.0)
    p.update(kw)
    return nativeengine.Params(**p)


@pytest.fixture
def nat():
    n = nativeengine.NativeEngine(LIBS)
    n.close()
    n.pull(SEND)
    n.params(SEND, send_params())
    yield n
    n.mic_stop()
    n.mic_level(None)   # (the pump keeps it: left on, the next test's voice is levelled)
    n.close()


@pytest.fixture
def ring(ring_file, nat):
    w = dm.RingWriter(ring_file)
    w.set_lead(0.03)
    yield w
    nat.mic_stop()   # (its thread reads the ring: stopped before that's let go of, as
    w.close()        # DirectMicStream does; a test that ends with it running crashed here)


def sine(start: int, n: int, f: float = 300.0, amp: float = 0.3) -> np.ndarray:
    t = np.arange(start, start + n) / SR
    m = (amp * np.sin(2 * np.pi * f * t)).astype(np.float32)
    return np.stack([m, m], 1)


def publish(w: dm.RingWriter, x: np.ndarray, publisher: int = 7, rate: int = SR):
    """Stand in for the effect: append clean mic (frames, 2) at `rate`."""
    pos = w.mic_write_pos
    w.mic[np.arange(pos, pos + len(x)) % dm.MIC_CAPACITY] = x
    h = w.h[0]
    h["publisher"], h["mic_rate"] = publisher, rate
    h["mic_write_pos"] = pos + len(x)
    h["mic_tick"] = dm._tick()


class Effect:
    """Publishes a block of clean mic every 10 ms on its own thread, frame f = sine(f)."""

    def __init__(self, w: dm.RingWriter):
        self.w, self.stop = w, threading.Event()
        self.t = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        t0 = time.perf_counter()
        k = 0
        while not self.stop.is_set():
            k += 1
            while (d := t0 + k * B / SR - time.perf_counter()) > 0:
                time.sleep(d)
            pos = self.w.mic_write_pos
            publish(self.w, sine(pos, B))

    def run(self, seconds: float):
        self.t.start()
        time.sleep(seconds)
        self.stop.set()
        self.t.join()


class Inserter:
    """Python's side of the pump: takes each block and hands back fn(block, seq)."""

    def __init__(self, n: nativeengine.NativeEngine, fn):
        self.n, self.fn, self.stop = n, fn, threading.Event()
        self.blocks = 0
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def _run(self):
        buf = np.zeros((nativeengine.MIC_BLOCK, 2), np.float32)
        while not self.stop.is_set():
            k, seq, _end, _live = self.n.mic_take(buf)
            if not k:
                time.sleep(0.001)
                continue
            self.blocks += 1
            y = self.fn(buf[:k].copy(), seq)
            if y is not None:
                self.n.mic_insert(seq, y)

    def close(self):
        self.stop.set()
        self.t.join()


def started(nat, w) -> int:
    publish(w, sine(0, B))   # the clean mic is live
    pos = w.mic_write_pos
    assert nat.mic_start(SEND, w.address(), pos) == 0
    return pos


def sent(w: dm.RingWriter) -> np.ndarray:
    return w.data[:w.write_pos].copy()


def tone_level(x: np.ndarray, f: float, start: int) -> float:
    """x's amplitude at f (frames from ring frame `start`, ring frame k = mic frame k + B)."""
    t = (np.arange(len(x)) + start) / SR
    return float(np.abs(np.mean(x * np.exp(-2j * np.pi * f * t))) * 2)


# ------------------------------------------------------------------ the DLL's pump

def test_the_clean_mic_goes_out_with_no_python(nat, ring):
    pos = started(nat, ring)
    Effect(ring).run(0.3)
    time.sleep(0.05)
    end = nat.mic_stop()
    st = nat.mic_stats()
    assert end == ring.mic_write_pos   # all of it taken and sent, in step
    assert ring.write_pos == end - pos and st["sent"] >= 25
    assert st["clean"] == st["sent"] and st["late"] == 0 and st["lost"] == 0
    # ring frame k is clean-mic frame pos + k (its mono mix)
    want = sine(pos, ring.write_pos)[:, 0]
    np.testing.assert_allclose(sent(ring)[B:], want[B:], atol=1e-5)
    h = ring.h[0]   # the sync pair: the effect fills in from the same moment
    assert int(h["sync_wp"]) == ring.write_pos and int(h["sync_mic"]) == end
    assert dm._tick() - int(h["board_tick"]) < 1000


@pytest.mark.skipif(sys.platform != "win32", reason="the wait is Windows' (elsewhere Python looks)")
def test_python_waits_for_the_pumps_next_block_instead_of_looking(nat, ring):
    started(nat, ring)
    eff = Effect(ring)
    eff.t.start()
    buf = np.zeros((nativeengine.MIC_BLOCK, 2), np.float32)
    try:
        while nat.mic_take(buf)[0]:   # (what's queued so far)
            pass
        took, t0 = 0, time.perf_counter()
        while time.perf_counter() - t0 < 0.3:
            assert nat.mic_wait(0.2)   # wakes as the pump hands one over
            while nat.mic_take(buf)[0]:
                took += 1
        assert took >= 20   # every block, with no looking in between
    finally:
        eff.stop.set()
        eff.t.join()
    nat.mic_stop()
    t0 = time.perf_counter()
    nat.mic_wait(0.05)   # stopped: nothing comes, it waits the time out at most
    assert time.perf_counter() - t0 < 0.5


@pytest.mark.skipif(sys.platform != "win32", reason="the wait is Windows' (elsewhere Python looks)")
def test_quiet_hands_python_no_block_and_switching_loses_or_doubles_none(nat, ring):
    started(nat, ring)
    eff = Effect(ring)
    eff.t.start()
    buf = np.zeros((nativeengine.MIC_BLOCK, 2), np.float32)
    seqs, frames = [], [0]

    def drain():
        while (got := nat.mic_take(buf))[0] > 0:
            seqs.append(got[1])
            frames[0] += got[0]

    try:
        time.sleep(0.2)
        drain()
        nat.hold.ob_mp_quiet(1, -1)   # nothing of Python's needs the mic
        drain()   # (what was queued before)
        before, wakes, t0 = len(seqs), 0, time.perf_counter()
        while time.perf_counter() - t0 < 2.0:
            wakes += nat.lib.ob_mp_wait(80) == 1   # (1: a block came, 0: timed out)
            drain()
        assert len(seqs) == before and wakes <= 1   # not one block, not one wake-up
        pk, quiet = nat.mic_quiet_take()
        assert quiet >= 1.8 * SR and 0.25 < pk < 0.35   # (the meter: the sine's 0.3)
        nat.hold.ob_mp_quiet(0, -1)   # Python needs it again: every block from here on
        time.sleep(0.3)
        drain()
        assert len(seqs) - before >= 25
    finally:
        eff.stop.set()
        eff.t.join()
    nat.mic_stop()
    drain()
    pk, rest = nat.mic_quiet_take()
    assert len(set(seqs)) == len(seqs) and seqs == sorted(seqs)   # none twice
    assert frames[0] + quiet + rest == ring.write_pos   # every block sent: Python's or counted
    assert nat.mic_stats()["lost"] == 0


def test_an_insert_in_time_is_what_goes_out(nat, ring):
    # a lead long enough that the pump waits its longest (0.25 s) for each insert: with the
    # fixture's 30 ms it gives Python 15 ms, which a busy test machine misses now and then
    # (that block goes out silent, as it should, but this test is about the ones in time)
    ring.set_lead(0.5)
    nat.mic_flags(True, True, None)
    ins = Inserter(nat, lambda x, seq: x * 0.5)
    pos = started(nat, ring)
    Effect(ring).run(0.3)
    time.sleep(0.05)
    nat.mic_stop()
    ins.close()
    st = nat.mic_stats()
    assert st["inserted"] >= st["sent"] - 1 and st["sent"] >= 25, st
    want = 0.5 * sine(pos, ring.write_pos)[:, 0]
    np.testing.assert_allclose(sent(ring)[2 * B:], want[2 * B:], atol=1e-5)


def test_a_late_insert_never_lets_a_changed_voice_out_and_the_sounds_go_on(nat, ring):
    sound = (0.2 * np.sin(2 * np.pi * 1000 * np.arange(SR) / SR)).astype(np.float32)
    assert nat.play(SEND, np.stack([sound, sound], 1).copy(), 1.0, loop=True)
    nat.mic_flags(True, True, None)   # waits for an insert that never comes
    ins = Inserter(nat, lambda x, seq: None)
    started(nat, ring)
    Effect(ring).run(0.4)
    time.sleep(0.1)
    nat.mic_stop()
    ins.close()
    st = nat.mic_stats()
    assert st["late"] == st["sent"] >= 25 and st["inserted"] == 0, st
    x = sent(ring)[4 * B:]
    assert tone_level(x, 300, 0) < 0.003       # no voice at all (it was 0.3)
    assert tone_level(x, 1000, 0) > 0.15       # the sound plays on
    assert ins.blocks >= st["sent"]   # Python had every block sent (some taken, never sent)


def test_a_late_insert_with_your_own_voice_sends_the_clean_mic(nat, ring):
    nat.mic_flags(True, False, None)
    ins = Inserter(nat, lambda x, seq: None)
    pos = started(nat, ring)
    Effect(ring).run(0.3)
    time.sleep(0.1)
    nat.mic_stop()
    ins.close()
    want = sine(pos, ring.write_pos)[:, 0]
    np.testing.assert_allclose(sent(ring)[B:], want[B:], atol=1e-5)
    assert nat.mic_stats()["late"] >= 25


def test_a_dead_mic_channel_is_copied_over(nat, ring):
    nat.mic_flags(False, False, None)   # (the pump finds the dead channel itself)
    publish(ring, sine(0, B))
    pos = ring.mic_write_pos
    assert nat.mic_start(SEND, ring.address(), pos) == 0
    for _ in range(10):
        x = sine(ring.mic_write_pos, B)
        x[:, 1] = 0.0
        publish(ring, x)
        time.sleep(B / SR)
    time.sleep(0.05)
    nat.mic_stop()
    want = sine(pos, ring.write_pos)[:, 0]   # the mean of two live channels: not halved
    np.testing.assert_allclose(sent(ring)[B:], want[B:], atol=1e-5)


def feed(ring, blocks, nat=None, lane=None, out=None):
    """Publish these blocks of clean mic one by one, in step with the pump (and render a
    pulled lane's block after each, into `out`, as its device would)."""
    for x in blocks:
        publish(ring, x)
        time.sleep(B / SR)
        if lane is not None:
            y = nat.render(lane, B)
            if out is not None:
                out.append(y)
    time.sleep(0.05)


def long_dead_blocks() -> list[np.ndarray]:
    """The right channel dead for 0.9 s (long enough to be found: ~0.5 s), then back."""
    blocks = []
    for k in range(120):
        x = sine(k * B, B, amp=0.2)
        x[:, 1] *= 0.0 if 10 <= k < 100 else 0.5
        blocks.append(x)
    return blocks


def test_it_finds_a_dead_channel(nat, ring):
    """The right channel dies, then comes back: once it's found dead what's sent is the
    left alone (not half of it), and with both alive it's their mean."""
    blocks = long_dead_blocks()
    pos = started(nat, ring)
    feed(ring, blocks)
    nat.mic_stop()
    got = sent(ring)[:len(blocks) * B].reshape(len(blocks), B)
    def left(k):
        return np.allclose(got[k], blocks[k][:, 0], atol=1e-5)

    def mean(k):
        return np.allclose(got[k], blocks[k].mean(1), atol=1e-5)
    assert all(mean(k) for k in range(0, 10))            # both alive
    assert all(left(k) or mean(k) for k in range(120))   # never anything else
    assert all(left(k) for k in range(75, 100))          # the dead one found
    assert all(mean(k) for k in range(110, 120))         # and back once it's alive
    assert pos == B


def test_the_pump_keeps_your_voice_at_one_volume_as_the_leveler_does(nat, ring):
    """sendfx.VoiceLeveler on what's sent, block for block, with no Python insert at all."""
    from engine.playback.enginenative import _LEVEL_TUNE
    from engine.dsp.sendfx import VoiceLeveler
    blocks = []
    for k in range(80):   # quiet talking, a pause, then loud
        amp = 0.02 if k < 35 else 0.0 if k < 45 else 0.5
        amp *= 1.0 if k % 4 < 2 else 0.5   # (moving, as talk does)
        blocks.append(sine(k * B, B, f=220.0, amp=amp))
    lv = VoiceLeveler(SR)
    want = np.concatenate([lv.process(x.copy())[:, 0] for x in blocks])
    nat.mic_flags(False, False, None)
    nat.mic_level(_LEVEL_TUNE)
    started(nat, ring)
    feed(ring, blocks)
    nat.mic_stop()
    nat.mic_level(None)
    np.testing.assert_allclose(sent(ring)[:len(want)], want, atol=1e-6)
    assert np.abs(want[:30 * B]).max() > 0.025   # (it did turn the quiet voice up)


def test_while_python_inserts_the_pump_leaves_the_levelling_to_it(nat, ring):
    from engine.playback.enginenative import _LEVEL_TUNE
    nat.mic_flags(True, False, None)
    nat.mic_level(_LEVEL_TUNE)
    ins = Inserter(nat, lambda x, seq: x * 0.5)
    started(nat, ring)
    feed(ring, [sine(k * B, B, amp=0.02) for k in range(30)])
    ins.close()
    nat.mic_stop()
    nat.mic_level(None)
    y = np.abs(sent(ring)[10 * B:25 * B]).max()
    # Python's version as it is: not lifted (nor is the plain mic, which fills in for a
    # block Python was late with on a busy PC)
    assert 0.009 < y < (0.021 if nat.mic_stats()["late"] else 0.011)


def test_you_hear_yourself_from_the_pump_until_it_howls(nat, ring):
    """Mic check: the pump feeds the headphones' lane your voice; a steady loud note (the
    mic hearing its own speakers) stops it, once, and the lane's mic ring is emptied."""
    hear = nativeengine.LANE_HEAR
    nat.pull(hear)
    nat.params(hear, send_params())
    nat.active(hear, True)
    nat.mic_flags(False, False, None)
    nat.mic_hear(True)
    started(nat, ring)
    heard: list = []
    feed(ring, [sine(k * B, B, f=150.0 + 40 * np.sin(k), amp=0.05) for k in range(30)],
         nat, hear, heard)
    assert not nat.mic_howled()
    assert 0.03 < np.abs(np.concatenate(heard[10:])).max() < 0.06
    feed(ring, [sine((30 + k) * B, B, f=1000.0, amp=0.5) for k in range(120)],
         nat, hear)   # a howl
    assert nat.mic_howled() and not nat.mic_howled()   # (told once)
    heard = []
    feed(ring, [sine(k * B, B, amp=0.05) for k in range(20)], nat, hear, heard)
    nat.mic_stop()
    assert np.abs(np.concatenate(heard[5:])).max() < 1e-6   # not fed any more
    nat.mic_hear(False)


@needs_dll
@pytest.mark.parametrize("chans", [1, 2, 4])
def test_the_mics_way_in(nat, chans):
    """nativeengine.mic_in (the mic callback's way in, in C++): two channels out, NaN /
    Inf made silent, a dead channel of two filled from the live one (it dies and comes
    back), the meter's peak after that."""
    pw, dead = np.zeros(2, np.float64), np.full(1, -1, np.int32)
    pick = np.zeros(nativeengine.MIC_PICK, np.int32)
    out = np.empty((B, 2), np.float32)
    rng = np.random.default_rng(5)
    found = []
    for k, x in enumerate(long_dead_blocks()):
        x[:, 0] *= 1.0 + 0.3 * rng.standard_normal(B).astype(np.float32)
        if k in (5, 25):
            x[7, k % 2] = np.nan
            x[100, 1 - k % 2] = np.inf
        ind = np.ascontiguousarray(np.tile(x, (1, 2))[:, :chans])   # (4: two spare)
        got_pk = nat.mic_in(ind, out, pw, dead, pick)
        assert np.all(np.isfinite(out)), k
        assert got_pk == pytest.approx(float(np.abs(out).max()), abs=1e-7), k
        clean = np.where(np.isfinite(ind), ind, 0).astype(np.float32)
        if chans == 1:
            np.testing.assert_array_equal(out[:, 0], clean[:, 0], err_msg=f"block {k}")
            np.testing.assert_array_equal(out[:, 1], clean[:, 0], err_msg=f"block {k}")
            continue
        found.append(int(dead[0]))
        if found[-1] == 1:      # the right one dead: the left copied over it
            np.testing.assert_array_equal(out[:, 1], out[:, 0], err_msg=f"block {k}")
        elif found[-1] == -1 and k not in (5, 25):
            np.testing.assert_array_equal(out, clean[:, :2], err_msg=f"block {k}")
    if chans >= 2:
        assert found[:10] == [-1] * 10                 # both alive
        assert all(f == 1 for f in found[75:100])      # the dead right one found...
        assert found[-1] == -1                         # ...and it came back


@pytest.mark.parametrize("what", ["talk", "note", "slide", "pinned", "quiet"])
def test_the_pumps_howl_guard_hears_a_howl_and_not_a_voice(what):
    rate = SR
    t = np.arange(rate * 3) / rate
    rng = np.random.default_rng(2)
    if what == "talk":
        x = 0.3 * np.sin(2 * np.pi * (140 * t + 30 * np.sin(2 * np.pi * 0.7 * t)))
        x *= np.sin(2 * np.pi * 0.4 * t) > -0.3
    elif what == "note":
        x = 0.5 * np.sin(2 * np.pi * 1200 * t)
    elif what == "slide":
        x = 0.5 * np.sin(2 * np.pi * (800 * t + 400 * t * t))
    elif what == "pinned":
        x = np.clip(rng.normal(0, 1.5, len(t)), -1, 1)
    else:
        x = 0.05 * np.sin(2 * np.pi * 1000 * t)
    x = x.astype(np.float32)
    lib = LIBS[1]
    h = lib.ob_howl_new(rate)
    try:
        heard = [bool(lib.ob_howl_feed(h, np.ascontiguousarray(x[s:s + B]).ctypes.data,
                                       len(x[s:s + B]))) for s in range(0, len(x), B)]
    finally:
        lib.ob_howl_free(h)
    # a held note (feedback) and a pinned, clipping mic are howls, found within ~2.5 s;
    # talking, a gliding tone and a quiet one never are
    if what in ("note", "pinned"):
        assert any(heard) and heard.index(True) < 2.5 * rate // B
    else:
        assert not any(heard)

def test_no_step_when_the_voice_switches_between_insert_and_clean(nat, ring):
    nat.mic_flags(True, False, None)
    # every other block is inverted by "the effect" and the others come too late: the
    # voice jumps from -x to x and back each block, ramped
    ins = Inserter(nat, lambda x, seq: -x if seq % 2 == 0 else None)
    started(nat, ring)
    Effect(ring).run(0.4)
    time.sleep(0.1)
    nat.mic_stop()
    ins.close()
    st = nat.mic_stats()
    assert st["inserted"] >= 10 and st["late"] >= 10, st
    x = sent(ring)[B:]
    assert np.abs(np.diff(x)).max() < 0.03   # a 300 Hz sine moves 0.012 a sample at most


def publish_at(w: dm.RingWriter, x: np.ndarray, rate: int, publisher: int = 7):
    # (the rate goes in before the write position, as the effect does: written after, the
    # pump could see the new frames at 48 kHz for a moment, start over and drop them)
    publish(w, x, publisher, rate)


def sine_at(start: int, n: int, rate: int, f: float = 300.0, amp: float = 0.3) -> np.ndarray:
    t = np.arange(start, start + n) / rate
    m = (amp * np.sin(2 * np.pi * f * t)).astype(np.float32)
    return np.stack([m, m], 1)


@pytest.mark.parametrize("rate", [8000, 16000, 44100, 96000, 192000])
def test_the_resampler_matches_pythons(rate):
    """The clean mic at another rate, to 48 kHz (ob_mp_resample, the pump's own) against
    soxr (Python's StreamResampler): the same signal, within -60 dB, nothing past it."""
    import soxr
    rng = np.random.default_rng(rate)
    n = rate   # a second of noise under 80 % of the lower Nyquist (where both are flat)
    f = np.fft.rfft(rng.standard_normal((n, 2)), axis=0)
    f[int(0.4 * min(rate, SR) * n / rate):] = 0
    x = (np.fft.irfft(f, n, axis=0) * 0.1 / np.std(np.fft.irfft(f, n, axis=0))).astype(np.float32)
    x[:, 0] += sine_at(0, n, rate, 1000.0, 0.2)[:, 0]
    x[:, 1] -= sine_at(0, n, rate, 700.0, 0.2)[:, 0]
    y = np.zeros((2 * SR, 2), np.float32)
    k = 0
    for at in range(0, n, 997):   # (in uneven pieces, as the pump takes it)
        piece = np.ascontiguousarray(x[at:at + 997])
        k += LIBS[1].ob_mp_resample(rate, piece.ctypes.data, len(piece),
                                    y[k:].ctypes.data, len(y) - k, int(at == 0))
    got = y[:k]
    want = soxr.ResampleStream(rate, SR, 2, dtype="float32", quality="HQ")
    ref = np.concatenate([want.resample_chunk(x), want.resample_chunk(x[:0], last=True)])
    # soxr's stream starts later (its own delay): line them up, then compare the middle
    best = min(range(-400, 401), key=lambda d: float(np.sum(
        (got[2000:20000, 0] - ref[2000 + d:20000 + d, 0]) ** 2)))
    a, b = got[2000:SR - 4000], ref[2000 + best:SR - 4000 + best]
    err = 10 * np.log10(np.sum((a - b) ** 2) / np.sum(b ** 2))
    assert err < -60.0, (best, err)
    assert abs(k - n * SR / rate) < 256   # (all of it out, less the filter's tail)


@pytest.mark.parametrize("rate", [16000, 44100, 96000])
def test_a_mic_at_another_rate_goes_out_at_48k_in_step(nat, ring, rate):
    nat.mic_flags(False, False, None)   # (the pump's flags are the DLL's: none from before)
    publish_at(ring, sine_at(0, rate // 100, rate), rate)
    pos = ring.mic_write_pos
    sent0 = nat.mic_stats()["sent"]
    assert nat.mic_start(SEND, ring.address(), pos) == 0
    t0 = time.perf_counter()
    k = 0
    while time.perf_counter() - t0 < 0.4:
        k += 1
        while (d := t0 + k * 0.01 - time.perf_counter()) > 0:
            time.sleep(d)
        at = ring.mic_write_pos
        publish_at(ring, sine_at(at, rate // 100, rate), rate)
    time.sleep(0.05)
    end = nat.mic_stop()
    st = nat.mic_stats()
    assert st["late"] == 0 and st["lost"] == 0 and end == ring.mic_write_pos
    # each 10 ms of mic goes out as one block (not a block and a sliver)
    assert st["sent"] - sent0 <= k + 3
    out = sent(ring)
    # 48 kHz frames for the clean mic it took (less the filter's few ms still in it)
    assert abs(len(out) - (end - pos) * SR / rate) < 0.01 * SR
    # the tone, at its own pitch and level: ring frame j is clean-mic time pos/rate + j/48k
    mid = out[len(out) // 4: 3 * len(out) // 4]
    j0 = len(out) // 4
    t = pos / rate + (np.arange(len(mid)) + j0) / SR
    want = 0.3 * np.sin(2 * np.pi * 300.0 * t)
    np.testing.assert_allclose(mid, want, atol=0.01)
    h = ring.h[0]   # the sync pair names the clean mic that went out last
    assert abs(int(h["sync_mic"]) - end) < rate // 50


def test_a_very_fast_mic_that_arrives_in_big_pieces_goes_out_whole(nat, ring):
    # 384 kHz, 25 ms at a time: more than the resampler holds in one go (it once wrote past
    # it), well under the half ring that makes the pump start over when it's late. Each piece
    # comes once the last is taken: by the clock, a busy PC gave it two at once, over half
    rate = 384000
    nat.mic_flags(False, False, None)
    publish_at(ring, sine_at(0, rate // 100, rate), rate)
    pos = ring.mic_write_pos
    skipped0 = nat.counters()["mic_skipped"]
    assert nat.mic_start(SEND, ring.address(), pos) == 0
    for _ in range(16):
        publish_at(ring, sine_at(ring.mic_write_pos, rate // 40, rate), rate)
        assert wait_for(lambda: taken(nat, ring), 10.0)
    end = nat.mic_stop()
    assert end == ring.mic_write_pos
    out, st = sent(ring), nat.mic_stats()
    skipped = nat.counters()["mic_skipped"] - skipped0
    # all of it out, but for what it says it passed over
    voice = len(out) - st["clock"] * B
    assert abs(voice - (end - pos - skipped) * SR / rate) < 0.01 * SR
    if st["clock"]:   # (the PC stood still for 150 ms: to the pump the mic had stopped)
        return
    assert skipped == 0
    mid = out[len(out) // 4: 3 * len(out) // 4]
    j0 = len(out) // 4
    t = pos / rate + (np.arange(len(mid)) + j0) / SR
    np.testing.assert_allclose(mid, 0.3 * np.sin(2 * np.pi * 300.0 * t), atol=0.01)


def taken(nat, w: dm.RingWriter) -> bool:
    """The pump took all the clean mic there is (the mic's heartbeat goes on meanwhile)."""
    w.h[0]["mic_tick"] = dm._tick()
    return nat.mic_stats()["mic_pos"] == w.mic_write_pos


@pytest.mark.parametrize("over", [0, 1])
@pytest.mark.parametrize("rate", [48000, 384000])
def test_what_a_held_up_pump_passes_over_is_counted(nat, ring, rate, over):
    """Held up for more than half the ring (341 ms of a 48 kHz mic, 43 ms of a 384 kHz one),
    it goes on from the newest of the mic, and nothing showed that some never went out: not
    its late or lost blocks, nor where it says it got to. Here the backlog is there when it
    starts, so no timing."""
    nat.mic_flags(False, False, None)
    publish_at(ring, sine_at(0, B, rate), rate)
    pos, behind = ring.mic_write_pos, dm.MIC_CAPACITY // 2 + over
    publish_at(ring, sine_at(pos, behind, rate), rate)
    skipped0 = nat.counters()["mic_skipped"]
    assert nat.mic_start(SEND, ring.address(), pos) == 0
    assert wait_for(lambda: taken(nat, ring), 10.0)
    publish_at(ring, sine_at(ring.mic_write_pos, rate // 100, rate), rate)   # and it goes on
    assert wait_for(lambda: taken(nat, ring), 10.0)
    end, st = nat.mic_stop(), nat.mic_stats()
    skipped = nat.counters()["mic_skipped"] - skipped0
    assert end == ring.mic_write_pos and st["late"] == st["lost"] == 0
    if not st["clock"]:   # (else the PC stood still for 150 ms: the mic had stopped to it)
        assert skipped == (behind if over else 0)
    voice = len(sent(ring)) - st["clock"] * B
    assert abs(voice - (end - pos - skipped) * SR / rate) < 0.002 * SR


def test_add_mode_keeps_the_mic_out_and_writes_its_gated_level(nat, ring):
    nat.params(SEND, send_params(mic_apart=1, mic_gate=1))
    nat.mic_gain(0.8)
    started(nat, ring)
    Effect(ring).run(0.2)
    time.sleep(0.05)
    nat.mic_stop()
    assert np.abs(sent(ring)[2 * B:]).max() < 1e-6   # (Windows keeps the real mic: not here)
    assert float(ring.h[0]["mic_gain"]) == pytest.approx(0.8)   # (nothing playing: gate open)
    nat.mic_gain(None)


def test_add_mode_gate_closes_the_mic_effects_level_while_a_sound_plays(nat, ring):
    nat.params(SEND, send_params(mic_apart=1, mic_gate=1, sounds=1.0, bus=1.0))
    tone = np.tile(sine(0, B), (200, 1))
    assert nat.play(SEND, tone, 1.0, loop=True)
    nat.mic_gain(0.8)
    started(nat, ring)
    Effect(ring).run(0.2)
    time.sleep(0.05)
    nat.mic_stop()
    assert float(ring.h[0]["mic_gain"]) == pytest.approx(0.0, abs=1e-6)
    assert np.abs(sent(ring)[-B:]).max() > 0.1   # (the sound goes out)
    nat.mic_gain(None)


def test_the_engine_tells_the_pump_the_mic_effects_level(eng, monkeypatch):
    got = []
    monkeypatch.setattr(eng.native, "mic_gain", got.append)
    link = MicPumpLink(eng)
    eng.mic_enabled, eng.mic_muted, eng.sending, eng.mic_vol = True, False, True, 0.7
    eng.voice_chain = None
    link.flags()
    eng.mic_muted = True
    link.flags()
    eng.mic_muted = False

    class Chain:
        active, changes_voice = True, True
    eng.voice_chain = Chain()
    link.flags()                      # replace mode: a changed voice never lets yours out
    eng.direct_mode = dm.MODE_ADD
    link.flags()                      # add mode: Windows keeps your real mic as it is
    link.flags()                      # (the same level: not sent again every block)
    assert got == [pytest.approx(0.7), 0.0, pytest.approx(0.7)]


def test_the_send_lane_leaves_the_mic_out_in_add_mode(eng):
    assert MicPumpLink(eng).ok(True)
    real, seen = eng.native.params, []
    eng.native.params = lambda lane, q: seen.append(q.mic_apart) or real(lane, q)
    eng._native_params("main")        # (replace mode: as it was, nothing new to send)
    eng.direct_mode = dm.MODE_ADD
    eng._native_params("main")
    eng.direct_mode = dm.MODE_REPLACE
    eng._native_params("main")
    assert seen == [1, 0]


def wait_for(cond, secs: float = 2.0) -> bool:
    deadline = time.perf_counter() + secs
    while not cond() and time.perf_counter() < deadline:
        time.sleep(0.005)
    return cond()


def test_it_keeps_time_when_the_clean_mic_stops_and_takes_it_back_when_it_comes(nat, ring):
    started(nat, ring)
    assert nat.mic_live() == SR
    Effect(ring).run(0.1)
    assert wait_for(lambda: nat.mic_live() == 0)   # (it stopped: the pump's own clock)
    h = ring.h[0]
    assert int(h["sync_wp"]) == 0 and int(h["sync_mic"]) == 0   # (the sync pair is cleared)
    st0, wp0, t0 = nat.mic_stats(), ring.write_pos, time.perf_counter()
    time.sleep(0.4)
    st, wp, t = nat.mic_stats(), ring.write_pos, time.perf_counter()
    assert nat.mic_state() == nativeengine.MIC_RUNNING and st["handbacks"] == 0
    # nobody reads the ring: whole blocks as they come due, at the mic's speed
    made = wp - wp0
    assert made % B == 0 and abs(made - (t - t0) * SR) <= 3 * B, (made, t - t0)
    assert st["clock"] - st0["clock"] == made // B and st["sent"] - st0["sent"] == made // B
    # back (from another effect, a new publisher): on the clean mic again, from where it is
    eff = Effect(ring)
    eff.t.start()
    try:
        assert wait_for(lambda: nat.mic_live() == SR)
        clock = nat.mic_stats()["clock"]
        time.sleep(0.2)
        st = nat.mic_stats()
        assert st["clock"] == clock and st["handbacks"] == 0
        assert int(h["sync_wp"]) > 0   # (the clean mic's sync pair again)
    finally:
        eff.stop.set()
        eff.t.join()
    assert nat.mic_state() == nativeengine.MIC_RUNNING


def test_it_keeps_the_ring_a_block_ahead_of_a_reader_without_the_clean_mic(nat, ring):
    """The effect still reads the ring (an instance alive) but publishes no clean mic."""
    assert nat.mic_start(SEND, ring.address(), -1) == 0
    assert nat.mic_live() == 0
    slot = ring.slots[0:1]
    slot["owner"], slot["lead"] = 1, 1440
    t0, made0 = time.perf_counter(), ring.write_pos
    worst = 0
    while time.perf_counter() - t0 < 0.4:
        now = int((time.perf_counter() - t0) * SR)
        slot["tick"], slot["read_pos"] = dm._tick(), made0 + now
        time.sleep(0.003)
        if time.perf_counter() - t0 > 0.05:
            worst = min(worst, ring.write_pos - (made0 + int((time.perf_counter() - t0) * SR)))
    assert worst > -B // 2, worst   # (never behind where the reader is)
    assert nat.mic_stats()["clock"] > 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' thread priorities")
def test_it_starts_at_once_on_a_busy_pc(nat, ring):
    """Its thread runs ahead of ordinary work from its first moment. It once started as
    ordinary work and raised itself after: on a busy PC the ring got nothing for up to 0.2 s.
    Busy here: this process on one CPU, which this thread never gives up while it looks."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    me = ctypes.c_void_p(k32.GetCurrentProcess())
    was, whole = ctypes.c_size_t(), ctypes.c_size_t()
    assert k32.GetProcessAffinityMask(me, ctypes.byref(was), ctypes.byref(whole))
    took = []
    assert k32.SetProcessAffinityMask(me, ctypes.c_size_t(was.value & -was.value))
    try:
        for _ in range(9):
            time.sleep(0.02)   # (a fresh turn on the CPU, so it's this thread's for a while)
            wakes, t0 = nat.counters()["pump_wakes"], time.perf_counter()
            assert nat.mic_start(SEND, ring.address(), -1) == 0
            while nat.counters()["pump_wakes"] == wakes and time.perf_counter() - t0 < 0.5:
                pass
            took.append(time.perf_counter() - t0)
            nat.mic_stop()
    finally:
        k32.SetProcessAffinityMask(me, was)
    assert sorted(took)[len(took) // 2] < 0.005, took


def test_with_no_mic_the_pump_naps_and_still_keeps_its_heartbeat(nat, ring):
    """No clean mic: it wakes about once a block (not every millisecond), yet the effect
    always sees it alive, and every block of its own clock is still handed to Python."""
    assert nat.mic_start(SEND, ring.address(), -1) == 0
    time.sleep(0.05)
    c0, st0, t0 = nat.counters(), nat.mic_stats(), time.perf_counter()
    worst = 0
    while time.perf_counter() - t0 < 0.5:
        worst = max(worst, dm._tick() - int(ring.h[0]["board_tick"]))
        time.sleep(0.002)
    c, st, secs = nat.counters(), nat.mic_stats(), time.perf_counter() - t0
    wakes = (c["pump_wakes"] - c0["pump_wakes"]) / secs
    assert 30 < wakes < 400, wakes   # (was ~700-1000 a second)
    assert c["pump_live_wakes"] == c0["pump_live_wakes"]
    assert worst < 150, worst   # (the effect calls it stale at 200 ms)
    made = st["clock"] - st0["clock"]
    assert abs(made * B - secs * SR) <= 3 * B, (made, secs)
    buf = np.zeros((nativeengine.MIC_BLOCK, 2), np.float32)
    took, seqs = 0, []
    while (r := nat.mic_take(buf))[0]:
        took += 1
        seqs.append(r[1])
        assert not r[3]   # (its own clock: timing only)
    assert took and seqs == list(range(seqs[0], seqs[0] + took))   # (none missing, none twice)


def test_a_mic_that_comes_while_it_naps_is_taken_in_time(nat, ring):
    """The clean mic arriving mid-nap: taken within a nap or two, from its first frame, with
    nothing missing; and it stops promptly."""
    assert nat.mic_start(SEND, ring.address(), -1) == 0
    time.sleep(0.1)
    pos0 = ring.mic_write_pos
    eff = Effect(ring)
    t0 = time.perf_counter()
    eff.t.start()
    try:
        assert wait_for(lambda: nat.mic_live() == SR, 1.0)
        assert time.perf_counter() - t0 < 0.15   # (MIC_LIVE_MS)
        time.sleep(0.2)
    finally:
        eff.stop.set()
        eff.t.join()
    time.sleep(0.03)
    t1 = time.perf_counter()
    end = nat.mic_stop()
    assert time.perf_counter() - t1 < 0.25   # (a nap doesn't hold up stopping)
    assert end == ring.mic_write_pos and end > pos0   # (all of it taken)
    st = nat.mic_stats()
    assert st["lost"] == 0 and st["sent"] - st["clock"] >= 15   # (the mic's own blocks)


@pytest.mark.parametrize("what", ["publisher", "rate", "gap"])
def test_it_starts_over_on_anything_odd(nat, ring, what):
    """Another effect, another rate, a jump: it starts over there, as Python's pump does,
    and goes on."""
    started(nat, ring)
    h = ring.h[0]
    rate = SR
    if what == "publisher":
        publish(ring, sine(0, B), publisher=8)
    elif what == "rate":
        rate = 44100
    else:
        h["mic_write_pos"] = int(h["mic_write_pos"]) + dm.MIC_CAPACITY
    sent0 = nat.mic_stats()["sent"]
    t0 = time.perf_counter()
    k = 0
    while time.perf_counter() - t0 < 0.3:   # (the clean mic goes on at its rate)
        k += 1
        while (d := t0 + k * 0.01 - time.perf_counter()) > 0:
            time.sleep(d)
        publish(ring, sine(0, rate // 100), publisher=8 if what == "publisher" else 7,
                rate=rate)
    st = nat.mic_stats()
    assert nat.mic_state() == nativeengine.MIC_RUNNING and st["handbacks"] == 0
    assert nat.mic_live() == rate
    assert st["sent"] - sent0 >= 20 and st["clock"] == 0, st
    nat.mic_stop()


def test_it_is_refused_where_it_cant_run(nat, ring, tmp_path):
    assert nat.mic_start(nativeengine.LANE_HEAR, ring.address(), 0) == -1   # not pulled
    bad = tmp_path / "bad.bin"
    raw = bytearray(dm.new_ring_bytes())
    raw[4] = 9   # another version
    bad.write_bytes(bytes(raw))
    import mmap
    with open(bad, "r+b") as f, mmap.mmap(f.fileno(), dm.FILE_BYTES) as mm:
        a = np.frombuffer(mm, np.uint8, 16)
        assert nat.mic_start(SEND, a.ctypes.data, 0) == -3
        del a
    assert nat.mic_start(SEND, ring.address(), 0) == 0
    assert nat.mic_start(SEND, ring.address(), 0) == -2   # one at a time
    with pytest.raises(RuntimeError):
        nat.render(SEND, B)   # the pump mixes that lane: nobody else may
    nat.mic_stop()


def test_closing_the_lane_stops_the_pump_first(nat, ring):
    started(nat, ring)
    nat.close(SEND)   # (the main output closing: it must let go of the ring before it goes)
    assert nat.mic_state() == nativeengine.MIC_OFF
    assert nat.mic_stop() == -1


def handed(nat, w) -> int:
    """The number of a block the running pump just handed over."""
    publish(w, sine(w.mic_write_pos, B))
    buf = np.zeros((nativeengine.MIC_BLOCK, 2), np.float32)
    until = time.monotonic() + 5
    while time.monotonic() < until:
        n, seq, _end, _live = nat.mic_take(buf)
        if n:
            return seq
        time.sleep(0.001)
    raise AssertionError("no block came")


def test_bad_inserts_are_refused_or_cleaned(nat, ring):
    started(nat, ring)
    seq = handed(nat, ring)
    assert not nat.mic_insert(seq, np.zeros((dm.BLOCK + 1, 2), np.float32))
    assert not nat.mic_insert(seq, np.zeros((5, 1), np.float32))
    assert nat.mic_insert(seq, np.full((8, 2), np.nan, np.float32))


def test_a_block_is_answered_once_and_only_after_it_was_handed_over(nat, ring):
    """An answer written over one the pump may be reading: half of each went out (a click)."""
    started(nat, ring)
    seq, y = handed(nat, ring), np.zeros((B, 2), np.float32)
    assert not nat.mic_insert(seq + 128, y)      # (128 slots: the same one, much later)
    assert nat.mic_insert(seq, y)
    assert not nat.mic_insert(seq, y)


def test_an_answer_from_before_a_restart_is_no_block_of_the_new_run(nat, ring):
    started(nat, ring)
    old = handed(nat, ring)
    nat.mic_stop()
    started(nat, ring)
    assert handed(nat, ring) > old


# ------------------------------------------------------------------ DirectMicStream

class Link:
    """MicPumpLink's stand-in: the lane passes the mic through; `okv` says it can play."""

    lane = SEND

    def __init__(self, n, flags=(True, True, None)):
        self.engine, self.okv, self.flags_v, self.ended_n = n, True, flags, 0
        self.peaks: list[float] = []

    def ok(self, starting):
        if starting:
            self.engine.pull(SEND)
            self.engine.params(SEND, send_params())
        return self.okv

    def flags(self):
        return self.flags_v

    def ended(self):
        self.ended_n += 1
        self.engine.close(SEND)

    def track(self, frames, peak=-1.0):   # (the engine's callback keeps the places: `render`
        if peak >= 0:                     # counts them)
            self.peaks.append(peak)
        return False


def test_the_stream_starts_the_pump_and_starts_it_again_when_it_stops(ring_file, nat):
    rendered = [0]

    def render(out, frames, t, status):   # Python's mix: silence, its frames counted
        out.fill(0)
        rendered[0] += frames

    seen = []

    def mic(x, rate):   # the voice effects: half as loud
        seen.append(len(x))
        return x * 0.5

    link = Link(nat)
    s = dm.DirectMicStream(render, path=ring_file, mic_callback=mic, lead_s=0.03, native=link)
    w = dm.RingWriter(ring_file)
    eff = Effect(w)
    try:
        s.start()
        eff.t.start()
        deadline = time.perf_counter() + 2.0
        while not s._nat_on and time.perf_counter() < deadline:
            time.sleep(0.01)
        assert s._nat_on
        time.sleep(0.3)
        st = nat.mic_stats()
        assert st["sent"] >= 20 and st["inserted"] >= st["sent"] - 3, st
        assert rendered[0] >= (st["sent"] - 3) * B   # Python's mirror kept up
        link.okv = False   # its lane went (a device gone): the pump stops
        deadline = time.perf_counter() + 1.0
        while s._nat_on and time.perf_counter() < deadline:
            time.sleep(0.01)
        assert not s._nat_on and link.ended_n == 1
        wp, made = w.write_pos, rendered[0]
        time.sleep(0.2)
        assert w.write_pos == wp   # Python never writes the ring: the effect fills in
        assert rendered[0] - made >= 10 * B   # (every sound's place still kept)
        link.okv = True    # and once it can, it's on again
        assert wait_for(lambda: s._nat_on)
        assert wait_for(lambda: w.write_pos > wp)
    finally:
        eff.stop.set()
        eff.t.join()
        s.close()
        w.close()
    assert sum(seen) >= rendered[0] - 2 * B
    assert nat.mic_state() == nativeengine.MIC_OFF


@pytest.mark.skipif(sys.platform != "win32", reason="the wait is Windows' (elsewhere Python looks)")
def test_quiet_the_stream_never_runs_python_on_the_mic_and_the_voice_still_goes_out(
        ring_file, nat):
    seen = []

    def mic(x, rate):
        seen.append(len(x))

    link = Link(nat, flags=(False, False))   # (no voice effects: nothing to insert)
    s = dm.DirectMicStream(lambda out, *a: out.fill(0), path=ring_file, mic_callback=mic,
                           lead_s=0.03, native=link)
    w = dm.RingWriter(ring_file)
    eff = Effect(w)
    try:
        s.start()
        eff.t.start()
        assert wait_for(lambda: s._nat_on and len(seen) > 5)
        nat.hold.ob_mp_quiet(1, -1)
        time.sleep(0.1)
        seen.clear()
        wp = w.write_pos
        time.sleep(2.0)
        assert seen == []   # Python's mic callback: not once
        assert w.write_pos - wp >= 1.8 * SR   # the voice still went out
        assert len(link.peaks) >= 10 and max(link.peaks) > 0.25   # the meter still moves
        assert s.mic_silent_s() == 0.0
        nat.hold.ob_mp_quiet(0, -1)
        assert wait_for(lambda: len(seen) >= 20)   # and every block again once it's needed
    finally:
        eff.stop.set()
        eff.t.join()
        s.close()
        w.close()


def test_the_pump_goes_on_while_the_clean_mic_stops_and_comes_back(ring_file, nat):
    """The clean mic stops (the call ended, the effect left): the board's mic is back on its
    own device (mic_stopped), and the pump keeps sending its sounds on its own clock; then it
    comes back, at another rate. The pump runs the whole time."""
    stops = []
    s = dm.DirectMicStream(lambda out, f, t, st: out.fill(0), path=ring_file,
                           mic_callback=lambda x, r: x, lead_s=0.03, native=Link(nat),
                           mic_stopped=lambda: stops.append(1))
    w = dm.RingWriter(ring_file)
    eff = Effect(w)
    try:
        s.start()
        eff.t.start()
        assert wait_for(lambda: s._nat_on and s.mic_live)
        eff.stop.set()
        eff.t.join()
        assert wait_for(lambda: not s.mic_live)
        assert stops == [1] and s._nat_on
        wp = w.write_pos
        time.sleep(0.2)
        assert w.write_pos - wp >= 15 * B   # (the sounds still go out, on time)
        t0, k = time.perf_counter(), 0
        while time.perf_counter() - t0 < 0.3:   # back, at 44.1 kHz
            k += 1
            while (d := t0 + k * 0.01 - time.perf_counter()) > 0:
                time.sleep(d)
            publish(w, sine(0, 441), rate=44100)
        assert s.mic_live and s.mic_rate == 44100 and s._nat_on
        assert stops == [1] and nat.mic_stats()["handbacks"] == 0
    finally:
        eff.stop.set()
        s.close()
        w.close()
    assert nat.mic_state() == nativeengine.MIC_OFF


def test_the_stream_hands_the_pump_its_clock_with_no_clean_mic(ring_file, nat):
    """No clean mic ever came (an effect that only reads, or nobody yet): the pump takes over
    keeping time too, and picks the clean mic up once it comes."""
    s = dm.DirectMicStream(lambda out, f, t, st: out.fill(0), path=ring_file,
                           mic_callback=lambda x, r: x, lead_s=0.03, native=Link(nat))
    w = dm.RingWriter(ring_file)
    eff = Effect(w)
    try:
        s.start()
        assert wait_for(lambda: s._nat_on)
        assert not s.mic_live and nat.mic_live() == 0
        wp = w.write_pos
        time.sleep(0.2)
        assert w.write_pos - wp >= 15 * B and nat.mic_stats()["clock"] >= 15
        eff.t.start()
        assert wait_for(lambda: s.mic_live)
        assert s._nat_on and nat.mic_live() == SR
    finally:
        eff.stop.set()
        eff.t.join()
        s.close()
        w.close()
    assert nat.mic_state() == nativeengine.MIC_OFF


def test_the_log_says_when_the_pump_passed_over_some_of_your_mic(ring_file, nat, caplog):
    w = dm.RingWriter(ring_file)
    stream = dm.DirectMicStream(lambda *a: None, path=ring_file, native=Link(nat))
    try:
        with caplog.at_level(logging.INFO, logger=dm.log.name):
            with stream.lock:   # (its thread isn't started: each step is taken here)
                stream._native_try()
                assert stream._nat_on
                publish(w, sine(0, B))
                assert wait_for(lambda: taken(nat, w), 10.0)
                stream._native_step()
                assert "held up" not in caplog.text   # (the first of a mic isn't one)
                publish(w, sine(B, dm.MIC_CAPACITY // 2 + 1))
                assert wait_for(lambda: taken(nat, w), 10.0)
                stream._skip_look = 0.0
                stream._native_step()
                stream._skip_look = 0.0
                stream._native_step()
        assert caplog.text.count("held up: it passed over 341 ms of the mic") == 1
    finally:
        stream.close()
        w.close()


def test_the_stream_closes_the_pump_before_the_ring(ring_file, nat):
    link = Link(nat)
    s = dm.DirectMicStream(lambda out, f, t, st: out.fill(0), path=ring_file,
                           mic_callback=lambda x, r: x, lead_s=0.03, native=link)
    w = dm.RingWriter(ring_file)
    eff = Effect(w)
    try:
        s.start()
        eff.t.start()
        deadline = time.perf_counter() + 2.0
        while not s._nat_on and time.perf_counter() < deadline:
            time.sleep(0.01)
        assert s._nat_on
    finally:
        s.close()
        eff.stop.set()
        eff.t.join()
        w.close()
    assert nat.mic_state() == nativeengine.MIC_OFF and link.ended_n == 1


def test_without_a_pump_python_never_writes_the_ring(ring_file, caplog):
    """No native engine: the stream still takes the clean mic (the meter, mic check) and
    keeps every sound's place, but writes nothing: the effect fills in with your plain mic.
    Said once."""
    made, seen = [], []
    s = dm.DirectMicStream(lambda out, f, t, st: (made.append(f), out.fill(0.5)),
                           path=ring_file, mic_callback=lambda x, r: seen.append(len(x)),
                           lead_s=0.03)
    w = dm.RingWriter(ring_file)
    try:
        with caplog.at_level(logging.WARNING, logger="engine"):
            s.start()
            for k in range(6):
                publish(w, sine(k * B, B))
                time.sleep(0.03)
        assert s.mic_live and not s._nat_on
        assert seen and sum(made) >= sum(seen) - B
        assert w.write_pos == 0
        assert caplog.text.count("no native mic pump") == 1
    finally:
        s.close()
        w.close()


# ------------------------------------------------------------------ the engine's side

@pytest.fixture
def eng(nat):
    e = Engine()
    e.native = nat
    e.main_direct = True
    e.direct_mode = dm.MODE_REPLACE
    e.rates["mic"] = SR
    yield e
    nat.close()


@pytest.fixture
def direct(eng, ring_file, monkeypatch, tmp_path):
    """The engine sending straight into the mic through the real pump, a stand-in for the
    effect feeding it; `held`: set, the feed's Python thread stands still (a slow disk)."""
    from soundboard.core.startup import bootmark
    monkeypatch.setattr(bootmark, "app_dir", lambda: tmp_path)
    monkeypatch.setattr(eng, "_new_direct",
                        lambda cb, **kw: dm.DirectMicStream(cb, path=ring_file, **kw))
    held, go, track = threading.Event(), threading.Event(), eng._native_pump_track

    def slow(frames, peak=-1.0):
        if held.is_set():
            go.wait(20)
        return track(frames, peak)
    monkeypatch.setattr(eng, "_native_pump_track", slow)
    w = dm.RingWriter(ring_file)
    eff = Effect(w)
    eff.t.start()
    eng.set_main_device(directmic.DEVICE)
    try:
        assert wait_for(lambda: eng.main_stream is not None and eng.main_stream._nat_on
                        and "main" not in eng._fresh)
        yield eng, w, held, go
    finally:
        go.set()
        eng.devices.wait(5)
        eng.set_main_device(None)
        eff.stop.set()
        eff.t.join()
        w.close()


def tick_for(e, w, seconds: float) -> float:
    """The window's ticks for `seconds`; the longest the ring got nothing new."""
    still = 0.0
    wp, at = w.write_pos, time.perf_counter()
    end = at + seconds
    while (now := time.perf_counter()) < end:
        e.check_direct()
        if w.write_pos != wp:
            wp, at = w.write_pos, now
        still = max(still, now - at)
        time.sleep(0.02)
    return still


def test_a_feed_only_late_in_python_is_not_reopened(direct):
    """A PC with a slow disk holds the feed's Python thread for seconds while the pump goes on
    sending: it was closed and opened again, which waited for that same thread."""
    e, w, held, go = direct
    s = e.main_stream
    held.set()
    still = tick_for(e, w, 2.0)
    assert not e.devices.busy                # nothing waits for the held thread
    go.set()
    tick_for(e, w, 0.3)
    assert e.main_stream is s and e.stalls == 0
    assert still < 0.5                       # the pump sent all along


def test_a_feed_late_for_good_or_with_no_pump_is_reopened(direct, monkeypatch):
    from engine.playback import enginedevices
    e, _w, held, _go = direct
    now = time.monotonic()
    held.set()
    e._direct_grace = e._last_cb["main"] = now - 5.0
    assert wait_for(lambda: e._pump_sends()) and e._key_due("main", now) is None
    monkeypatch.setattr(enginedevices, "FEED_LATE_S", 4.0)
    assert e._key_due("main", now) == "stall"
    monkeypatch.setattr(enginedevices, "FEED_LATE_S", 30.0)
    e.native.mic_stop()                      # the pump itself stopped
    e._last_cb["main"] = now - 5.0
    assert e._key_due("main", now) == "stall"


def test_the_engine_lets_the_pump_play_whatever_is_on(eng):
    link = MicPumpLink(eng)
    assert link.ok(True) and eng.native.device[SEND] == "pulled"
    assert link.ok(False)
    eng.sound_speed = 1.5   # the lane plays the live speed too
    assert link.ok(False)
    eng.radio_pitch = 40.0   # Redline's pitch: the lane plays it
    assert link.ok(False)
    eng.radio_pitch = 90.0   # past anything the controls make: at the lane's limit
    assert link.ok(False)
    eng.sound_speed, eng.radio_pitch = 1.0, 0.0
    eng.direct_mode = dm.MODE_ADD   # the mic effect's add mode: the pump too
    assert link.ok(False)
    eng.direct_mode = dm.MODE_REPLACE
    eng.rates["mic"] = 44100   # (the pump resamples the clean mic itself)
    assert link.ok(False)
    eng.rates["mic"] = SR
    link.ended()
    assert eng.native.device[SEND] is None


def test_the_engine_says_how_your_voice_is_treated(eng):
    link = MicPumpLink(eng)
    eng.voice_chain, eng.voice_level = None, False
    assert link.flags() == (False, False)
    eng.voice_level = True   # Keep my voice at one volume: the pump's own, no insert
    assert link.flags() == (False, False)

    class Chain:
        active, changes_voice, tap = True, True, None
    eng.voice_chain = Chain()
    assert link.flags() == (True, True)


def test_the_pump_hands_python_the_mic_only_while_something_of_pythons_needs_it(eng):
    link = MicPumpLink(eng)
    eng.voice_chain = None
    link.flags()
    assert eng._nat_quiet == (1, -1)   # nothing of Python's reads it
    for need, on, off in (("_take", [], None), ("_mic_rec", [], None), ("_mon_fed", True, False),
                          ("voice_test", True, False), ("mic_check", True, False)):
        setattr(eng, need, on)   # (mic check / voice test: no headphones' lane for the pump)
        link.flags()
        assert eng._nat_quiet == (0, -1), need
        setattr(eng, need, off)
        link.flags()
        assert eng._nat_quiet == (1, -1), need

    class Chain:   # an effect with no C++ twin (or Clean mic Strong): Python's insert
        active, changes_voice, tap = True, True, None
    eng.voice_chain = Chain()
    link.flags()
    assert eng._nat_quiet[0] == 0
    eng.voice_chain.active, eng.voice_chain.tap = False, print   # the speech / AI voice tap
    link.flags()
    assert eng._nat_quiet[0] == 0
    eng.voice_chain = None
    eng.obs_voice, eng.obs_stream = True, object()   # the stream output: the pump feeds it
    link.flags()
    assert eng._nat_quiet == (1, LANES["obs"])
    link.ended()
    assert eng._nat_quiet == (0, -1)   # (a new pump starts handing each block over)


def test_the_engine_leaves_the_direct_send_lane_to_the_pump(eng):
    eng.native.pull(SEND)
    eng.main_stream = object()   # (only "is there one")
    v = eng.play("pad", sine(0, 4 * B), 1.0)
    assert v is not None
    out = np.ones((B, 2), np.float32)
    eng._cb_direct(out, B, None, None)   # (what the stream calls while the pump is off)
    assert not out.any()   # silent
    assert not eng.native.heard(SEND)   # (the pump plays it: nobody switches the lane on)


def test_the_mic_callback_hands_back_the_voice_it_made(eng):
    eng.main_stream = object()   # (only "is there one")
    x = sine(0, B)
    y = eng._mic_direct(x.copy(), SR)
    assert isinstance(y, np.ndarray) and y.shape == x.shape


def test_the_engine_hands_hearing_yourself_and_levelling_to_the_pump(eng, monkeypatch):
    nat = eng.native
    nat.pull(nativeengine.LANE_HEAR)
    eng.mon_stream = object()
    link = MicPumpLink(eng)
    eng.mic_check, eng.voice_level = True, True
    link.flags()
    assert eng._nat_hear and eng._nat_level
    eng.main_stream = object()
    eng._mic_direct(sine(0, B), SR)
    assert not eng._mon_fed   # (Python feeds nothing to the headphones: the pump does)
    monkeypatch.setattr(nat, "mic_howled", lambda: True)   # the pump heard a howl
    link.flags()
    assert not eng.mic_check and eng.howl_stopped and not eng._nat_hear
    monkeypatch.setattr(nat, "mic_howled", lambda: False)
    eng.voice_level = False
    link.flags()
    assert not eng._nat_level
    eng.mic_check = True
    link.flags()
    assert eng._nat_hear
    link.ended()
    assert not eng._nat_hear


def test_also_play_on_opens_a_lane_of_the_native_engine(eng, monkeypatch):
    from engine.playback import enginedevices
    real = enginedevices.NativeCopy
    monkeypatch.setattr(enginedevices, "NativeCopy",
                        lambda nat, name, **_k: real(nat, name, null=True))
    eng.set_copy_devices(["Cable A"])
    assert isinstance(eng.copies[0], real)
    eng.native = None   # no native engine: nothing to play it, so no copy
    eng.set_copy_devices(["Cable A", "Cable B"])
    assert [c.name for c in eng.copies] == ["Cable A"]
    eng.copies[0].close()
