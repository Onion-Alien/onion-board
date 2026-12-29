"""Clean mic run by the native mic pump (obengine.cpp's ob_mp_clean*, voicefx.cleanmic's
Cleaner at 48 kHz in C++) and the pump's quiet mode (ob_mp_quiet*: Python isn't handed each
block). The C++ is checked against Python's Cleaner on the same input. Needs the engine DLL
(tools/buildtools/build_engine.py) and RNNoise (tools/buildtools/fetch_rnnoise.py) for
the network strengths; skips without them."""
from __future__ import annotations

import ctypes
import os
import threading
import time
import types
from unittest.mock import Mock

import numpy as np
import pytest

from engine.playback import nativeengine
from engine.playback.enginenative import MicPumpLink
from engine.mic import micring as dm
from engine.dsp.voicefx import VoiceChain, cleanmic, deepfilter

from test_micpump import (Effect, Link, eng, nat, publish, ring, ring_file,  # noqa: F401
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


@needs_rn   # (Python's Cleaner needs it even at "off"; without it the pump never cleans)
@pytest.mark.parametrize("strength", ["off", "light", "normal"])
@pytest.mark.parametrize("opts", [{}, {"volume": 150, "agc": True}, {"sense": -40}])
def test_the_pumps_clean_mic_is_pythons(nat, strength, opts):  # noqa: F811
    assert hand_rnnoise(nat)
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


@needs_rn
@pytest.mark.parametrize("strength", ["light", "normal"])
def test_rnnoise_sleeps_on_digital_silence_and_wakes_on_the_first_sample(nat, strength):  # noqa: F811
    lib = cleanmic._load()
    assert lib is not None
    ptr = ctypes.POINTER(ctypes.c_float)
    calls = 0

    @ctypes.CFUNCTYPE(ctypes.c_float, ctypes.c_void_p, ptr, ptr)
    def count_frame(state, out, inp):
        nonlocal calls
        calls += 1
        return lib.rnnoise_process_frame(state, out, inp)

    def addr(fn):
        return ctypes.cast(fn, ctypes.c_void_p).value

    frame = 480
    mode = STRENGTH[strength]
    assert nat.mic_rnnoise(addr(lib.rnnoise_create), addr(count_frame), addr(lib.rnnoise_destroy))
    try:
        assert nat.mic_clean_run(voice_like(0.1), 160, True, mode)
        silence = np.zeros(100 * frame, np.float32)
        assert nat.mic_clean_run(silence, 160, False, mode)
        assert calls < 50
        assert not np.any(silence[-frame:])

        before = calls
        quiet = np.zeros(frame, np.float32)
        quiet[-1] = 1e-5
        assert nat.mic_clean_run(quiet, 160, False, mode)
        assert calls == before + 1
    finally:
        assert hand_rnnoise(nat)


def test_bad_arguments_are_refused():
    n = nativeengine.NativeEngine(LIBS)
    try:
        assert not n.mic_clean_run(np.zeros(4, np.float32), 0, True, 0)   # (block 0: bad)
    finally:
        n.close()


@needs_rn
def test_muting_only_silences_clean_mic_when_no_one_is_using_it(eng, monkeypatch):  # noqa: F811
    chain = eng.voice_chain = VoiceChain()
    chain.set_clean(True, "normal", {"volume": 150})
    chain.settings_only(SR)
    apply_clean = Mock(wraps=eng.native.mic_clean)
    monkeypatch.setattr(eng.native, "mic_clean", apply_clean)
    link = MicPumpLink(eng)
    try:
        link.flags()
        apply_clean.assert_called_with(True, 2, 1.5, None, False)
        eng.mic_muted = True
        link.flags()
        apply_clean.assert_called_with(True, 2, 0.0, None, False)
        for name, value in (("mic_check", True), ("voice_test", True),
                            ("_take", []), ("_mic_rec", [])):
            previous = getattr(eng, name)
            setattr(eng, name, value)
            link.flags()
            apply_clean.assert_called_with(True, 2, 1.5, None, False)
            setattr(eng, name, previous)
        eng.mic_muted = False
        eng.mic_enabled = False
        link.flags()
        apply_clean.assert_called_with(True, 2, 0.0, None, False)
        eng.mic_enabled = True
        link.flags()
        apply_clean.assert_called_with(True, 2, 1.5, None, False)
    finally:
        eng._native_pump_ended()


# ------------------------------------------------------------------ in the running pump

SEND = nativeengine.LANE_SEND
B = dm.BLOCK


@needs_rn   # (no RNNoise: the app leaves Clean mic to Python, voicefx.native.clean_here)
def test_the_pump_cleans_with_no_python_insert(nat, ring):  # noqa: F811
    assert hand_rnnoise(nat)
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


def test_a_lanes_frames_are_its_clock(nat):  # noqa: F811
    f0 = nat.frames(SEND)
    assert f0 >= 0
    nat.render(SEND, 480)
    nat.render(SEND, 240)
    assert nat.frames(SEND) == f0 + 720
    assert nat.frames(-1) == -1


# ------------------------------------------------------------------ Strong (DeepFilterNet)

class _FakeLadspa:
    """In-process C-callable LADSPA plugin matching deep_filter_mono's ABI for pump tests."""

    def __init__(self, scale: float = 0.5, delay_s: float = 0.0,
                 hang: threading.Event | None = None):
        self.scale = scale
        self.delay_s = delay_s
        self.hang = hang
        self.hang_s = 5.0
        self.runs = 0
        self.starts = 0
        self._in = None
        self._out = None
        self._last = np.zeros(480, np.float32)
        self._handle = ctypes.c_int(1)
        ul = ctypes.c_ulong
        fp = ctypes.POINTER(ctypes.c_float)

        def instantiate(desc_p, rate):
            self.starts += 1
            return ctypes.addressof(self._handle)

        def connect_port(h, port, ptr):
            if port == 0:
                self._in = ptr
            elif port == 1:
                self._out = ptr

        def activate(h):
            self._last[:] = 0.0

        def run(h, n):
            if self.hang is not None and self.runs >= 3:
                self.hang.wait(self.hang_s)
            if self.delay_s > 0.0:
                time.sleep(self.delay_s)
            self.runs += 1
            if self._in and self._out:
                inp = np.ctypeslib.as_array(self._in, shape=(n,))
                out = np.ctypeslib.as_array(self._out, shape=(n,))
                out[:] = self._last[:n]
                self._last[:n] = inp * np.float32(self.scale)

        self._f_inst = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ul)(instantiate)
        self._f_conn = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ul, fp)(connect_port)
        self._f_act = ctypes.CFUNCTYPE(None, ctypes.c_void_p)(activate)
        self._f_run = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ul)(run)
        self._desc = deepfilter._Descriptor(
            UniqueID=0, Label=b"deep_filter_mono", Properties=0,
            Name=b"FakeDF", Maker=b"Test", Copyright=b"MIT", PortCount=8,
            instantiate=self._f_inst, connect_port=self._f_conn,
            activate=self._f_act, run=self._f_run,
        )

        def ladspa_descriptor(idx):
            return ctypes.addressof(self._desc) if idx == 0 else 0

        self._f_desc = ctypes.CFUNCTYPE(ctypes.c_void_p, ul)(ladspa_descriptor)
        self.addr = ctypes.cast(self._f_desc, ctypes.c_void_p).value


@needs_rn
def test_the_pump_runs_strong_with_a_fake_plugin(nat, ring):  # noqa: F811
    assert hand_rnnoise(nat)
    fake = _FakeLadspa(scale=0.5)
    assert nat.mic_deepfilter(fake.addr)
    nat.mic_flags(True, False, None)
    nat.mic_clean(True, 3, 1.0)   # Strong
    try:
        started(nat, ring)
        Effect(ring).run(0.5)
        time.sleep(0.05)
        nat.mic_stop()
    finally:
        nat.mic_clean(False)
        nat.mic_deepfilter(None)
        nat.mic_flags(False, False, None)   # (the pump's flags outlive the test)
    st = nat.mic_stats()
    assert st["late"] == 0 and st["inserted"] == 0
    assert nat.mic_clean_strong_err() == 0
    assert fake.runs >= 25
    out = ring.data[B:ring.write_pos]
    tail = out[-4800:]
    # Effect writes a 0.3 amplitude sine; fake plugin halves it to ~0.15
    assert 0.08 < float(np.max(np.abs(tail))) < 0.22
    level, peak_db, open_db = nat.mic_clean_meter()
    assert level > 0.0 and peak_db > -40.0


@needs_rn
def test_strong_starts_one_plugin_at_a_time(nat, ring, monkeypatch):  # noqa: F811
    """deep_filter.dll crashes the app when two of its plugins start at once, and with
    Strong on, every launch starts two: Python's and the mic pump's own."""
    assert hand_rnnoise(nat)
    fake = _FakeLadspa()
    starting, most, starts = [], [], []

    def instantiate(desc_p, rate):
        starting.append(1)
        starts.append(threading.get_ident())
        for _ in range(30):
            most.append(len(starting))
            time.sleep(0.01)
        starting.pop()
        return ctypes.addressof(fake._handle)
    slow = fake._desc.instantiate = type(fake._f_inst)(instantiate)
    descriptor = ctypes.CFUNCTYPE(ctypes.POINTER(deepfilter._Descriptor),
                                  ctypes.c_ulong)(fake.addr)
    monkeypatch.setattr(deepfilter, "_load_own",
                        lambda use: types.SimpleNamespace(ladspa_descriptor=descriptor))
    monkeypatch.setattr(nativeengine, "get", lambda: nat)
    ours = [threading.Thread(target=deepfilter._Plugin, args=(use,)) for use in deepfilter.USES]
    assert nat.mic_deepfilter(fake.addr)
    nat.mic_flags(True, False, None)
    nat.mic_clean(True, 3, 1.0)
    try:
        started(nat, ring)
        for t in ours:
            t.start()
        Effect(ring).run(0.5)
        for t in ours:
            t.join(10)
        until = time.monotonic() + 5
        while (len(starts) < 3 or starting) and time.monotonic() < until:
            time.sleep(0.01)
        nat.mic_stop()
    finally:
        nat.mic_clean(False)
        nat.mic_deepfilter(None)
        nat.mic_flags(False, False, None)
    assert slow and len(starts) == 3 and max(most) == 1


@needs_rn
def test_slow_strong_plugin_drops_to_normal_without_stalling_pump(nat, ring):  # noqa: F811
    assert hand_rnnoise(nat)
    hang = threading.Event()
    fake = _FakeLadspa(scale=0.5, hang=hang)
    assert nat.mic_deepfilter(fake.addr)
    nat.mic_flags(True, False, None)
    nat.mic_clean(True, 3, 1.0)
    try:
        started(nat, ring)
        Effect(ring).run(0.85)   # past DF_STALL_S (0.5 s): drops to Normal, never waits
        time.sleep(0.05)
        err = nat.mic_clean_strong_err()
        nat.mic_stop()
    finally:
        hang.set()
        nat.mic_clean(False)
        nat.mic_deepfilter(None)
        nat.mic_flags(False, False, None)   # (the pump's flags outlive the test)
    st = nat.mic_stats()
    assert st["late"] == 0 and st["inserted"] == 0
    assert err == 5   # DF_AGAIN: Normal till it's tried again
    assert nat.mic_voice_blocks() >= 60
    # After dropping to Normal (RNNoise), the pump keeps emitting finite cleaned audio
    tail = ring.data[max(B, ring.write_pos - 4800):ring.write_pos]
    assert np.all(np.isfinite(tail)) and float(np.max(np.abs(tail))) > 0.0
    assert nat.mic_clean_meter()[0] > 0.0


@needs_rn
def test_strong_comes_back_after_one_stall(nat, ring):  # noqa: F811
    """The bug: held up for half a second once (a busy PC), Strong stayed off until
    Clean mic was set again, though its plugin answered straight after."""
    assert hand_rnnoise(nat)
    go = threading.Event()
    fake = _FakeLadspa(hang=go)
    assert nat.mic_deepfilter(fake.addr)
    nat.mic_flags(True, False, None)
    nat.mic_clean(True, 3, 1.0)
    mic = Effect(ring)
    try:
        started(nat, ring)
        mic.t.start()
        assert wait_for(lambda: nat.mic_clean_strong_err() != 0)   # stalled
        go.set()                                                   # answers again
        runs = fake.runs
        back = wait_for(lambda: nat.mic_clean_strong_err() == 0 and fake.runs > runs + 50, 6)
        mic.stop.set()
        mic.t.join()
        nat.mic_stop()
    finally:
        go.set()
        mic.stop.set()
        nat.mic_clean(False)
        nat.mic_deepfilter(None)
        nat.mic_flags(False, False, None)
    assert back
    tail = ring.data[np.arange(ring.write_pos - 4800, ring.write_pos) % dm.CAPACITY]
    assert 0.08 < float(np.max(np.abs(tail))) < 0.22   # the plugin's half of the 0.3 sine


class _Strong:
    """Strong through mic_clean_run (no pump: mic time as fast as it's fed)."""

    def __init__(self, n):
        self.n, self.go = n, threading.Event()
        self.go.set()
        self.fake = _FakeLadspa(hang=self.go)
        assert hand_rnnoise(n) and n.mic_deepfilter(self.fake.addr)
        self.fresh = True

    def feed(self, seconds: float):
        for _ in range(round(seconds * 100)):
            assert self.n.mic_clean_run(np.full(480, 0.1, np.float32), 480, self.fresh, 3)
            self.fresh = False

    def until(self, what, most: float = 60.0) -> float:
        """Fed (the plugin's thread keeping up) until what(): the mic time it took."""
        for k in range(round(most * 100)):
            if what():
                return k / 100
            self.feed(0.01)
            time.sleep(0.0005)
        raise AssertionError("not in time")

    def works(self, seconds: float = 0.2):
        until = self.fake.runs + seconds * 100
        for _ in range(round(seconds * 100) + 1000):
            if self.fake.runs >= until:
                break
            self.feed(0.08)
            time.sleep(0.0005)
        assert self.fake.runs >= until
        assert self.n.mic_clean_strong_err() == 0

    def stall(self) -> int:
        """Hold the plugin up until Strong stops: why it says it did."""
        self.go.clear()
        self.until(lambda: self.n.mic_clean_strong_err() != 0, 5)
        self.go.set()
        return self.n.mic_clean_strong_err()

    def close(self):
        self.go.set()
        time.sleep(0.05)   # (its thread out of our Python before it's stopped)
        self.n.mic_clean(False)
        self.n.mic_deepfilter(None)


@pytest.fixture
def strong(nat):  # noqa: F811
    s = _Strong(nat)
    yield s
    s.close()


@needs_rn
def test_strong_that_keeps_stalling_stays_off_after_three_tries(strong):
    for wait in (2, 10, 30):
        strong.works()
        assert strong.stall() == 5   # DF_AGAIN: not said on the card, it's tried again
        took = strong.until(lambda: strong.n.mic_clean_strong_err() == 0)
        assert wait - 0.1 <= took < wait + 3
    strong.works()
    assert strong.stall() == 4       # DF_STALLED: for good
    runs = strong.fake.runs
    strong.feed(60)
    assert strong.n.mic_clean_strong_err() == 4 and strong.fake.runs <= runs + 1


@needs_rn
def test_strong_that_never_answers_again_is_given_up(strong):
    strong.works()
    strong.go.clear()
    strong.until(lambda: strong.n.mic_clean_strong_err() != 0, 5)
    strong.fake.hang_s = 60.0
    strong.feed(2 + 10 + 10 + 10 + 30)
    assert strong.n.mic_clean_strong_err() == 5
    strong.feed(11)
    assert strong.n.mic_clean_strong_err() == 4


@needs_rn
def test_five_good_minutes_give_strong_its_tries_back(strong):
    for _ in range(3):
        strong.works()
        assert strong.stall() == 5
        strong.until(lambda: strong.n.mic_clean_strong_err() == 0)
    strong.works(305)
    assert strong.stall() == 5


def _through(strong, what, most: float) -> list[int]:
    """Fed as fast as the plugin's thread goes until what(): the codes seen on the way."""
    codes: list[int] = []
    for _ in range(round(most / 0.08)):
        code = strong.n.mic_clean_strong_err()
        if not codes or codes[-1] != code:
            codes.append(code)
        if what():
            return codes
        strong.feed(0.08)
        time.sleep(0.0005)
    raise AssertionError(f"not in time: {codes}")


def _late(strong) -> int:
    """Every run late, at the mic's own pace, until Strong stops: the runs before that."""
    before = strong.fake.runs
    strong.fake.delay_s = 0.011
    for _ in range(200):
        if strong.n.mic_clean_strong_err():
            return before
        strong.feed(0.01)
        time.sleep(0.013)
    raise AssertionError("never stopped")


@needs_rn
def test_strong_comes_back_after_a_crowded_spell(strong):
    """The bug: a PC that woke the plugin late 40 times (a game loading) lost Strong until
    the app was restarted, "too slow on this PC", though it was quick again right after."""
    strong.works()
    _late(strong)
    strong.fake.delay_s = 0.0
    assert strong.n.mic_clean_strong_err() == 6   # DF_RESTING: Normal cleans meanwhile
    runs = strong.fake.runs
    codes = _through(strong, lambda: strong.n.mic_clean_strong_err() == 0, 3000)
    assert codes == [6, 0]
    # a fresh plugin (the old one's added delay never goes), once it kept up on silence
    assert strong.fake.starts == 2 and strong.fake.runs - runs >= 1000
    strong.works()


@needs_rn
def test_a_plugin_too_slow_for_the_pc_stops_for_good(strong):
    strong.works()
    late = _late(strong)
    codes = _through(strong, lambda: strong.n.mic_clean_strong_err() == 3, 3000)
    assert codes == [6, 3]              # never back in between
    # 40 late ones (the plugin ends the app at about 100), then three of each fresh one's
    assert strong.fake.runs - late <= 41 + 10 * 3 and strong.fake.starts == 11
    runs = strong.fake.runs
    strong.fake.delay_s = 0.0
    strong.feed(60)
    assert strong.n.mic_clean_strong_err() == 3 and strong.fake.runs == runs


def _real_df_path():
    env = os.environ.get("ONIONBOARD_TEST_DEEPFILTER", "")
    if env and os.path.isfile(env):
        return env
    p = deepfilter.path()
    return str(p) if p.is_file() else ""


REAL_DF = _real_df_path()


@needs_rn
@pytest.mark.skipif(not REAL_DF, reason="deep_filter.dll isn't downloaded here")
def test_the_pump_runs_strong_matching_python(nat, ring, monkeypatch):  # noqa: F811
    from pathlib import Path
    monkeypatch.setattr(deepfilter, "path", lambda: Path(REAL_DF))
    assert hand_rnnoise(nat)
    addr = deepfilter.descriptor_addr()
    assert addr
    assert nat.mic_deepfilter(addr)
    nat.mic_flags(True, False, None)
    nat.mic_clean(True, 3, 1.0)
    sig = voice_like(2.0, seed=7)
    # Warm up 0.6 s of silence so DeepFilterNet instantiates before sig begins,
    # then feed sig at real-time 10 ms cadence + 0.1 s tail silence.
    warm = np.zeros(int(0.6 * SR), np.float32)
    tail_z = np.zeros(int(0.1 * SR), np.float32)
    feed = np.concatenate([warm, sig, tail_z])
    chunks = []
    try:
        started(nat, ring)
        rd = ring.write_pos
        t0 = time.perf_counter()
        for k, i in enumerate(range(0, len(feed), B), 1):
            blk = feed[i:i + B]
            if len(blk) < B:
                blk = np.pad(blk, (0, B - len(blk)))
            publish(ring, np.stack([blk, blk], 1))
            while (d := t0 + k * B / SR - time.perf_counter()) > 0:
                time.sleep(d)
            wp = ring.write_pos
            if wp > rd:
                chunks.append(ring.data[np.arange(rd, wp) % dm.CAPACITY].copy())
                rd = wp
        time.sleep(0.05)
        wp = ring.write_pos
        if wp > rd:
            chunks.append(ring.data[np.arange(rd, wp) % dm.CAPACITY].copy())
        err = nat.mic_clean_strong_err()
        nat.mic_stop()
    finally:
        nat.mic_clean(False)
        nat.mic_deepfilter(None)
        nat.mic_flags(False, False, None)   # (the pump's flags outlive the test)
    assert err == 0
    st = nat.mic_stats()
    assert st["late"] == 0 and st["inserted"] == 0
    got_all = np.concatenate(chunks)
    want = cleanmic.clean_clip(sig, SR, "strong")
    # Align got_all[len(warm):] with want over a search window covering prime + plugin lag
    got_seg = got_all[len(warm):]
    assert len(got_seg) >= len(want)
    mid_a, mid_b = int(0.4 * SR), int(1.6 * SR)
    ref = want[mid_a:mid_b]
    best_lag, best_err = 0, float("inf")
    for lag in range(0, min(6000, len(got_seg) - mid_b), 48):
        cand = got_seg[mid_a + lag:mid_b + lag]
        e = float(np.sqrt(np.mean((cand - ref) ** 2)))
        if e < best_err:
            best_err, best_lag = e, lag
    for lag in range(max(0, best_lag - 48), min(len(got_seg) - mid_b, best_lag + 49)):
        cand = got_seg[mid_a + lag:mid_b + lag]
        e = float(np.sqrt(np.mean((cand - ref) ** 2)))
        if e < best_err:
            best_err, best_lag = e, lag
    aligned = got_seg[mid_a + best_lag:mid_b + best_lag]
    corr = float(np.corrcoef(aligned, ref)[0, 1])
    assert corr > 0.98, (corr, best_err, best_lag)
    assert best_err < 0.015, (best_err, corr, best_lag)

