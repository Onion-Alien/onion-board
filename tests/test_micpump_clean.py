"""Clean mic run by the native mic pump (obengine.cpp's ob_mp_clean*, voicefx.cleanmic's
Cleaner at 48 kHz in C++) and the pump's quiet mode (ob_mp_quiet*: Python isn't handed each
block). The C++ is checked against Python's Cleaner on the same input. Needs the engine DLL
(scripts/buildtools/build_engine.py) and RNNoise (scripts/buildtools/fetch_rnnoise.py) for
the network strengths; skips without them."""
from __future__ import annotations

import ctypes
import time

import numpy as np
import pytest

from soundboard.audio import nativeengine
from soundboard.mic import micring as dm
from soundboard.voicefx import cleanmic

from test_micpump import (Effect, Link, eng, nat, ring, ring_file,  # noqa: F401  (fixtures)
                         started, wait_for)

LIBS = nativeengine.load() if nativeengine._path().is_file() else None
pytestmark = pytest.mark.skipif(LIBS is None, reason="obengine isn't built here")
needs_rn = pytest.mark.skipif(not cleanmic.available(), reason="no RNNoise here")
SR = 48000
STRENGTH = {"off": 0, "light": 1, "normal": 2}


def hand_rnnoise(n) -> bool:
    lib = cleanmic._load()
    if lib is None:
        return False
    addr = (lambda fn: ctypes.cast(fn, ctypes.c_void_p).value)
    return n.mic_rnnoise(addr(lib.rnnoise_create), addr(lib.rnnoise_process_frame),
                         addr(lib.rnnoise_destroy))


def voice_like(seconds: float, seed: int = 1) -> np.ndarray:
    """Talk-ish bursts over a little room noise: the gate opens and closes, AGC moves."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    t = np.arange(n) / SR
    env = (np.sin(2 * np.pi * 1.3 * t) > 0.2).astype(np.float32)
    v = 0.2 * np.sin(2 * np.pi * 180 * t) * (1 + 0.5 * np.sin(2 * np.pi * 3 * t))
    v += 0.08 * np.sin(2 * np.pi * 540 * t)
    return (env * v + 0.003 * rng.standard_normal(n)).astype(np.float32)


@pytest.mark.parametrize("strength", ["off", pytest.param("light", marks=needs_rn),
                                      pytest.param("normal", marks=needs_rn)])
@pytest.mark.parametrize("opts", [{}, {"volume": 150, "agc": True}, {"sense": -40}])
def test_the_pumps_clean_mic_is_pythons(nat, strength, opts):  # noqa: F811
    if strength != "off" or cleanmic.available():
        assert hand_rnnoise(nat) or strength == "off"
    x = voice_like(2.0)
    py = cleanmic.Cleaner(SR, strength, cleanmic.options(opts) if opts else {})
    want = np.concatenate([py.process(x[i:i + 480]) for i in range(0, len(x), 480)])
    py.close()
    got = x.copy()
    assert nat.mic_clean_run(got, 480, True, STRENGTH[strength],
                             cleanmic.options(opts)["volume"] / 100 if opts else 1.0,
                             cleanmic.options(opts)["sense"] if opts else None,
                             bool(opts.get("agc")))
    assert got.shape == want.shape
    # the same samples, up to float rounding (RNNoise is the same library both ways)
    assert np.max(np.abs(got - want)) < 2e-3, np.max(np.abs(got - want))
    assert np.sqrt(np.mean((got - want) ** 2)) < 1e-4


def test_the_clean_mic_in_blocks_of_any_size_is_the_same(nat):  # noqa: F811
    x = voice_like(1.0, seed=3)
    a, b = x.copy(), x.copy()
    assert nat.mic_clean_run(a, 480, True, 0)
    assert nat.mic_clean_run(b, 160, True, 0)
    assert np.array_equal(a, b)


def test_bad_arguments_are_refused():
    n = nativeengine.NativeEngine(LIBS)
    try:
        assert not n.mic_clean_run(np.zeros(4, np.float32), 0, True, 0)   # (block 0: bad)
    finally:
        n.close()


# ------------------------------------------------------------------ in the running pump

SEND = nativeengine.LANE_SEND
B = dm.BLOCK


def test_the_pump_cleans_with_no_python_insert(nat, ring):  # noqa: F811
    nat.mic_flags(True, False, None)   # (Python's insert wanted: the pump's own clean wins)
    nat.mic_clean(True, 0, 0.5)   # no network: Input volume, the high-pass and the gate
    try:
        started(nat, ring)
        Effect(ring).run(0.4)
        time.sleep(0.05)
        nat.mic_stop()
    finally:
        nat.mic_clean(False)
    st = nat.mic_stats()
    assert st["late"] == 0 and st["inserted"] == 0   # nothing waited for Python
    assert nat.mic_voice_blocks() >= 30
    out = ring.data[B:ring.write_pos]
    assert 0.0 < np.abs(out).max() < 0.2   # the 0.3 sine, at half volume, gated
    level, peak_db, open_db = nat.mic_clean_meter()
    assert level > 0.0 and peak_db > -40.0


def test_quiet_python_gets_counts_not_blocks(nat, ring):  # noqa: F811
    buf = np.zeros((nativeengine.MIC_BLOCK, 2), np.float32)
    started(nat, ring)
    nat.mic_quiet(True)
    while nat.mic_take(buf)[0]:   # (what came before)
        pass
    nat.mic_quiet_take()
    Effect(ring).run(0.3)
    time.sleep(0.05)
    assert nat.mic_take(buf)[0] == 0   # nothing handed over one by one
    pk, frames, live, blocks, end, nonzero, dead = nat.mic_quiet_take()
    assert live >= 25 * B and frames >= live and blocks >= 25
    assert abs(pk - 0.3) < 0.01 and nonzero and dead == -1
    assert end == ring.mic_write_pos
    assert nat.mic_quiet_take()[1] == 0   # (taken: zeroed)
    nat.mic_quiet(False)
    Effect(ring).run(0.1)
    time.sleep(0.03)
    assert nat.mic_take(buf)[0] > 0   # each block again
    nat.mic_stop()


def test_quiet_the_pump_feeds_the_stream_outputs_lane(nat, ring):  # noqa: F811
    obs = nativeengine.LANE_STREAM
    nat.pull(obs)
    started(nat, ring)
    nat.mic_quiet(True, obs)
    before = nat.ring_stats(obs, nativeengine.RING_MIC)
    Effect(ring).run(0.2)
    nat.mic_quiet(False)   # (returns once the pump no longer writes it)
    after = nat.ring_stats(obs, nativeengine.RING_MIC)
    nat.mic_stop()
    assert after != before


def test_a_lanes_frames_are_its_clock(nat):  # noqa: F811
    f0 = nat.frames(SEND)
    assert f0 >= 0
    nat.render(SEND, 480)
    nat.render(SEND, 240)
    assert nat.frames(SEND) == f0 + 720
    assert nat.frames(-1) == -1


def test_the_engine_goes_quiet_only_when_nothing_of_pythons_reads_the_mic(eng):  # noqa: F811
    from soundboard.audio.enginenative import MicPumpLink
    link = MicPumpLink(eng)
    eng.voice_chain = None
    assert link.quiet()[0]
    eng._take = []   # a take: Python needs the blocks
    assert not link.quiet()[0]
    eng._take = None
    eng.mic_check = True   # hearing yourself through Python
    eng._nat_hear = False
    assert not link.quiet()[0]
    eng._nat_hear = True   # ...or through the pump
    assert link.quiet()[0]
    eng.mic_check = False

    class Chain:   # a voice the pump can't make (an AI voice, a tap)
        active, changes_voice, tap = True, True, None
    eng.voice_chain = Chain()
    eng._nat_voice = False
    assert not link.quiet()[0]
    eng._nat_voice = True
    assert link.quiet()[0]
    Chain.tap = staticmethod(lambda m, r: None)   # speech: reads the voice
    assert not link.quiet()[0]


def test_quiet_counts_reach_the_meter_and_the_stall_watch(eng):  # noqa: F811
    from soundboard.audio.enginenative import MicPumpLink
    link = MicPumpLink(eng)
    eng.level_mic = 0.0
    link.meter(0.4, 3, 1)
    assert eng.level_mic == pytest.approx(0.4) and eng._mic_dead == 1
    link.meter(0.0, 10, -1)
    assert eng.level_mic < 0.4 * 0.85 ** 9 and eng._mic_dead is None


class QuietLink(Link):
    """MicPumpLink's stand-in, with quiet mode: `quiet_v` is what the engine would say."""

    def __init__(self, n):
        super().__init__(n, (False, False, None))
        self.quiet_v, self.on_n, self.meters = (True, -1), 0, []

    def quiet(self):
        return self.quiet_v

    def quiet_on(self):
        self.on_n += 1

    def meter(self, peak, blocks, dead):
        self.meters.append((peak, blocks, dead))


def test_the_stream_goes_quiet_and_still_keeps_every_sounds_place(ring_file, nat):  # noqa: F811
    rendered, seen = [0], [0]

    def render(out, frames, t, status):
        rendered[0] += frames

    def mic(x, rate):
        seen[0] += len(x)

    link = QuietLink(nat)
    s = dm.DirectMicStream(render, path=ring_file, mic_callback=mic, lead_s=0.03, native=link)
    w = dm.RingWriter(ring_file)
    eff = Effect(w)
    try:
        s.start()
        eff.t.start()
        assert wait_for(lambda: s._nat_on and s._quiet[0])
        assert link.on_n == 1
        time.sleep(0.1)
        seen0, made0, sent0 = seen[0], rendered[0], nat.mic_stats()["sent"]
        time.sleep(0.4)
        sent = nat.mic_stats()["sent"] - sent0
        assert sent >= 30
        assert seen[0] - seen0 <= 2 * B   # Python wasn't handed the blocks...
        assert rendered[0] - made0 >= (sent - 6) * B   # ...but every sound moved on
        assert link.meters and abs(max(m[0] for m in link.meters) - 0.3) < 0.01
        link.quiet_v = (False, -1)   # a take starts: each block to Python again
        assert wait_for(lambda: not s._quiet[0])
        seen1 = seen[0]
        assert wait_for(lambda: seen[0] - seen1 >= 10 * B)
    finally:
        eff.stop.set()
        eff.t.join()
        s.close()
        w.close()
    assert nat.mic_state() == nativeengine.MIC_OFF
