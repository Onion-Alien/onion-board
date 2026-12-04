"""The voice changer's effects in C++ (native/engine/obvoice.cpp, voicefx.native): each one
held to its Python on the same input, block by block, with its settings moved half-way;
the filter designs held to dsp's; whole voices (every preset whose effects are all in C++)
through VoiceChain with and without the twins and through the pump's own chain; and the
native mic pump making the voice itself (no Python insert).

No real mic anywhere: test signals, and a thread standing in for the mic effect as in
test_micpump. Needs the DLL built (scripts/buildtools/build_engine.py); skips elsewhere."""
from __future__ import annotations

import ctypes
import time

import numpy as np
import pytest

from soundboard import voicefx
from soundboard.audio import dsp, nativeengine
from soundboard.voicefx import PRESETS, REGISTRY, native

LIBS = nativeengine.load() if nativeengine._path().is_file() else None
pytestmark = pytest.mark.skipif(LIBS is None, reason="obengine isn't built here")
TOL = 2e-5   # (float32 maths in both; the worst seen is ~3e-7)


@pytest.fixture(autouse=True)
def twins():
    native.use(LIBS)
    voicefx.set_light(False)
    yield
    native.use(None)
    voicefx.set_light(False)


def voice(rate: int, secs: float = 2.0, seed: int = 1) -> np.ndarray:
    """A voice-like test signal: a gliding buzz with pauses, a gap of silence and a hiss."""
    rng = np.random.default_rng(seed)
    n = int(rate * secs)
    t = np.arange(n) / rate
    f0 = 140 + 60 * np.sin(2 * np.pi * 0.7 * t)
    ph = 2 * np.pi * np.cumsum(f0) / rate
    v = sum(np.sin(k * ph) / k for k in range(1, 12)) * 0.2
    v *= (np.sin(2 * np.pi * 1.3 * t) > -0.3)
    x = v + 0.01 * rng.standard_normal(n)
    x[int(n * 0.45):int(n * 0.5)] = 0
    return x.astype(np.float32)


def blocks(n: int, seed: int = 2, size: int | None = None):
    rng = np.random.default_rng(seed)
    i = 0
    while i < n:
        b = size or int(rng.choice([1, 64, 441, 480, 512, 1024, 2000]))
        yield i, min(n, i + b)
        i += b


def compare(etype: str, cfg: dict, cfg2: dict | None = None, rate: int = 48000,
            size: int | None = None, light: bool = False) -> tuple[float, float]:
    """(the worst difference, Python's peak) of effect `etype` run in Python and in C++."""
    cls = REGISTRY[etype]
    a, b = cls(rate, cfg), cls(rate, cfg)
    if light:
        a.set_light(True)
        b.set_light(True)
    tw = native.Twin(b, LIBS)
    x = voice(rate)
    ya, yb = np.zeros_like(x), np.zeros_like(x)
    bl = list(blocks(len(x), size=size))
    for j, (s, e) in enumerate(bl):
        if cfg2 is not None and j == len(bl) // 2:
            a.set_values(cfg2)
            b.set_values(cfg2)
        ya[s:e] = a.run(x[s:e].copy(), rate)
        yb[s:e] = tw.run(b, x[s:e].copy())
    return float(np.abs(ya - yb).max()), float(np.abs(ya).max())


def moved(etype: str, cfg: dict) -> dict:
    """cfg with its first setting moved (a slider dragged mid-call; not one that turns on
    the effect's own random numbers)."""
    p = next(q for q in REGISTRY[etype].params if q.key not in RANDOM.get(etype, ()))
    out = dict(cfg)
    out[p.key] = p.clamp(float(cfg.get(p.key, p.default)) * 0.7 + p.hi * 0.1)
    return out


# settings whose sound comes from the effect's own random numbers (the radio's hiss and
# squelch, the robot's breath, when a glitch strikes): held to Python by level below
RANDOM = {"radio": ("noise", "squelch"), "extra_radio": ("noise", "squelch"),
          "robot": ("noise",), "extra_robot": ("noise",), "glitch": ("amount",)}


def quiet_radio(t: str, c: dict) -> dict:
    return dict(c, **{k: 0 for k in RANDOM.get(t, ())})


CASES = [(name, t, quiet_radio(t, c)) for name, p in PRESETS.items()
         for t, c in p.items() if t in native.SLOT and isinstance(c, dict)]


@pytest.mark.parametrize("name,etype,cfg", CASES, ids=[f"{n}-{t}" for n, t, _ in CASES])
def test_every_preset_effect_matches_python(name, etype, cfg):
    err, pk = compare(etype, cfg, moved(etype, cfg))
    assert pk > 0.01 and err < TOL, (err, pk)


@pytest.mark.parametrize("etype,cfg", [
    ("pitch", {"semitones": -5}),
    ("pitch", {"semitones": 7, "formant": 3}),
    ("pitch", {"semitones": 0, "tune": 1}),
    ("compressor", {"threshold": -30, "ratio": 6, "boost": 8}),
    ("tone", {"bass": 8, "treble": -6}),
    ("echo", {"delay": 300, "feedback": 50}),
    ("reverb", {"size": 80}),
    ("chorus", {"voices": 4, "depth": 60}),
    ("distortion", {"amount": 70}),
    ("radio", {"noise": 0, "squelch": 0}),
])
@pytest.mark.parametrize("rate", [44100, 48000])
def test_more_settings_and_rates_match_python(etype, cfg, rate):
    cfg = {k: v for k, v in cfg.items() if k in {q.key for q in REGISTRY[etype].params}}
    err, pk = compare(etype, cfg, moved(etype, cfg), rate=rate)
    assert pk > 0.01 and err < TOL, (err, pk)


@pytest.mark.parametrize("size", [1, 480])
def test_fixed_block_sizes_match_python(size):
    cfg = PRESETS["Cave"]["reverb"]
    err, _ = compare("reverb", cfg, size=size)
    assert err < TOL
    err, _ = compare("pitch", {"semitones": 4}, size=size)
    assert err < TOL


@pytest.mark.parametrize("etype", ["reverb", "pitch", "chorus", "echo"])
def test_use_less_cpu_matches_python(etype):
    cfg = next(c for _, t, c in CASES if t == etype)
    err, pk = compare(etype, cfg, light=True)
    assert pk > 0.01 and err < TOL, (err, pk)


def test_every_setting_of_every_ported_effect_matches_python():
    """Each setting at its low and high end, one at a time."""
    worst = []
    for etype in native.SLOTS:
        if etype == "voice_output":   # (a finish, not a run: below)
            continue
        cls = REGISTRY[etype]
        base = {q.key: q.default for q in cls.params}
        base = quiet_radio(etype, base)
        for q in cls.params:
            if q.key in RANDOM.get(etype, ()):
                continue
            for v in (q.lo, q.hi):
                err, _ = compare(etype, dict(base, **{q.key: v}))
                if err >= TOL:
                    worst.append((etype, q.key, v, err))
    assert not worst, worst


@pytest.mark.parametrize("latency", [0.0, 0.0123, 0.05])
def test_the_voice_blend_and_output_matches_python(latency):
    rate = 48000
    cls = REGISTRY["voice_output"]
    for cfg, cfg2 in (({"mix": 1, "level": 0}, {"mix": 0.3, "level": -9}),
                      ({"mix": 0, "level": 6}, {"mix": 1, "level": -24})):
        a, b = cls(rate, cfg), cls(rate, cfg)
        tw = native.Twin(b, LIBS)
        dry = voice(rate)
        wet = voice(rate, seed=5)[::-1].copy()
        ya, yb = np.zeros_like(dry), np.zeros_like(dry)
        bl = list(blocks(len(dry)))
        for j, (s, e) in enumerate(bl):
            if j == len(bl) // 2:
                a.set_values(cfg2)
                b.set_values(cfg2)
            ya[s:e] = a.finish(dry[s:e].copy(), wet[s:e].copy(), rate, latency)
            yb[s:e] = tw.finish(b, dry[s:e].copy(), wet[s:e].copy(), latency)
        assert np.abs(ya).max() > 0.01
        np.testing.assert_allclose(yb, ya, atol=TOL)


def test_the_radio_hiss_and_squelch_sound_the_same():
    """(Their own random numbers: the same level, not the same samples.)"""
    rate = 48000
    for cfg in ({"noise": 60, "squelch": 0}, {"noise": 0, "squelch": 80},
                {"noise": 50, "squelch": 50}):
        cls = REGISTRY["radio"]
        a, b = cls(rate, cfg), cls(rate, cfg)
        tw = native.Twin(b, LIBS)
        x = voice(rate, 3.0)
        ya = np.concatenate([a.run(x[s:e].copy(), rate) for s, e in blocks(len(x))])
        yb = np.concatenate([tw.run(b, x[s:e].copy()) for s, e in blocks(len(x))])
        for part in (slice(0, len(x) // 3), slice(len(x) // 3, None)):
            ra = float(np.sqrt(np.mean(ya[part] ** 2)))
            rb = float(np.sqrt(np.mean(yb[part] ** 2)))
            assert abs(ra - rb) <= 0.08 * ra + 1e-4, (cfg, ra, rb)


@pytest.mark.parametrize("etype,cfg,cfg2", [
    ("robot", {"follow": 1, "noise": 0}, None),
    ("robot", {"freq": 55, "noise": 0, "mix": 0.6}, {"freq": 300, "noise": 0, "mix": 1}),
    ("monk", {"follow": 1, "calls": 0.7, "words": 0}, {"follow": 0.2, "note": -7, "words": 0.8}),
    ("monk", {"follow": 0, "mix": 0.4}, None),
    ("harmony", {"voices": 4, "level": 1}, {"voices": 2, "first": -12, "level": 0.3}),
    ("harmony", {"voices": 2}, {"voices": 4, "third": 3, "fourth": -5}),
    ("wah", {"rate": 8, "resonance": 8}, {"rate": 0.3, "depth": 0}),
    ("flanger", {"rate": 5, "feedback": 0.9}, {"depth": 0.2, "feedback": 0}),
    ("helmet", {"size": 0.5, "ring": 0.9}, {"size": 8}),
    ("shout", {"threshold": -40, "drive": 30}, {"threshold": -3}),
    ("bitcrush", {"bits": 2, "rate": 1000}, {"bits": 16, "rate": 24000, "mix": 0.3}),
    ("ringmod", {"freq": 5}, {"freq": 2000, "mix": 0.5}),
    ("growl", {"amount": 1, "tone": 300}, {"tone": 3000}),
    ("polish", {"deess": 1, "warmth": 1, "ceiling": -12}, {"deess": 0, "warmth": 0}),
    ("wobble", {"rate": 12, "vibrato": 40, "tremolo": 1}, {"vibrato": 0}),
])
@pytest.mark.parametrize("rate", [44100, 48000])
def test_the_rest_of_the_voice_changer_matches_python(etype, cfg, cfg2, rate):
    err, pk = compare(etype, cfg, cfg2, rate=rate)
    assert pk > 0.01 and err < TOL, (err, pk)


def test_the_robot_uses_less_cpu_like_python():
    for light in (False, True):
        err, pk = compare("robot", {"noise": 0}, light=light)
        assert pk > 0.01 and err < TOL, (light, err, pk)
    # and flipped mid-voice
    rate = 48000
    cls = REGISTRY["robot"]
    a, b = cls(rate, {"noise": 0}), cls(rate, {"noise": 0})
    tw = native.Twin(b, LIBS)
    x = voice(rate)
    half = len(x) // 2
    ya = [a.run(x[:half].copy(), rate)]
    yb = [tw.run(b, x[:half].copy())]
    a.set_light(True)
    b.set_light(True)
    ya.append(a.run(x[half:].copy(), rate))
    yb.append(tw.run(b, x[half:].copy()))
    np.testing.assert_allclose(np.concatenate(yb), np.concatenate(ya), atol=TOL)


def _level(etype: str, cfg: dict, secs: float = 4.0):
    rate = 48000
    cls = REGISTRY[etype]
    a, b = cls(rate, cfg), cls(rate, cfg)
    tw = native.Twin(b, LIBS)
    x = voice(rate, secs)
    ya = np.concatenate([a.run(x[s:e].copy(), rate) for s, e in blocks(len(x))])
    yb = np.concatenate([tw.run(b, x[s:e].copy()) for s, e in blocks(len(x))])
    return x, ya, yb


def test_the_robot_breath_sounds_the_same():
    """(Its own random numbers: the same level, not the same samples.)"""
    for nz in (0.2, 1.0):
        _, ya, yb = _level("robot", {"noise": nz})
        ra, rb = (float(np.sqrt(np.mean(y ** 2))) for y in (ya, yb))
        assert abs(ra - rb) <= 0.05 * ra, (nz, ra, rb)


def test_glitches_come_as_often_as_python_s():
    """How often a glitch strikes and how much of the voice it takes, over a long take:
    the C++ one rolls its own dice, so the counts match, not the moments."""
    runs = {"py": [], "cpp": []}
    for _ in range(6):
        x, ya, yb = _level("glitch", {"amount": 0.8, "length": 60}, secs=3.0)
        for key, y in (("py", ya), ("cpp", yb)):
            runs[key].append(float(np.mean(np.abs(y - x) > 1e-6)))
    pa, pb = np.mean(runs["py"]), np.mean(runs["cpp"])
    assert pa > 0.02 and abs(pa - pb) <= 0.5 * pa, (pa, pb)
    _, ya, yb = _level("glitch", {"amount": 0})
    np.testing.assert_array_equal(ya, yb)


# ------------------------------------------------------------------ filter designs

def _designs():
    hold = LIBS[1]
    hold.ob_vfx_matched.argtypes = [ctypes.c_int] + [ctypes.c_double] * 4 + [ctypes.c_void_p]
    hold.ob_vfx_matched.restype = None
    hold.ob_vfx_butter.argtypes = [ctypes.c_int, ctypes.c_int] + [ctypes.c_double] * 3 + [
        ctypes.c_void_p]
    hold.ob_vfx_butter.restype = ctypes.c_int
    return hold


@pytest.mark.parametrize("rate", [44100, 48000])
def test_the_eq_designs_match_python(rate):
    hold = _designs()
    row = np.zeros(6)
    for k, kind in enumerate(("peak", "lowshelf", "highshelf")):
        for f0 in (60.0, 900.0, 6000.0, 18000.0):
            for g in (-12.0, -3.0, 4.0, 15.0):
                for q in (0.5, 0.707, 2.0):
                    hold.ob_vfx_matched(k, f0, g, rate, q, row.ctypes.data)
                    want = dsp.matched_biquad(kind, f0, g, rate, q)
                    np.testing.assert_allclose(row, want, atol=1e-6, rtol=1e-6)


def test_the_butterworth_designs_match_python():
    hold = _designs()
    out = np.zeros((native.MAXP, 6))
    for rate in (44100.0, 48000.0):
        for order in (1, 2, 4):
            for kind, btype, wn in ((0, "low", (3000.0, 0.0)), (1, "high", (120.0, 0.0)),
                                    (2, "band", (300.0, 3400.0))):
                n = hold.ob_vfx_butter(order, kind, wn[0], wn[1], rate, out.ctypes.data)
                want = dsp.butter(order, wn[0] if kind < 2 else wn, btype, fs=rate)
                assert n == len(want)
                np.testing.assert_allclose(out[:n], want, atol=1e-9, rtol=1e-9)


# ------------------------------------------------------------------ whole voices

FULL = [n for n, p in PRESETS.items()
        if all(t in native.SLOT for t, c in p.items() if isinstance(c, dict))]


def spec(name: str, quiet: bool = False) -> dict:
    """A preset as Edit voice saves it; `quiet`: with its random parts off (RANDOM)."""
    return {"enabled": True,
            "effects": {t: dict(quiet_radio(t, c) if quiet else c, on=True)
                        for t, c in PRESETS[name].items()}}


def run_chain(chain: voicefx.VoiceChain, x: np.ndarray, rate: int, size: int = 480):
    out = np.zeros_like(x)
    for s in range(0, len(x), size):
        b = np.stack([x[s:s + size]] * 2, 1)
        out[s:s + size] = chain.process(b, rate)[:, 0]
    return out


def test_most_presets_are_all_in_cpp():
    assert len(FULL) >= 60


@pytest.mark.parametrize("name", FULL)
def test_each_whole_voice_sounds_the_same_three_ways(name):
    """Python's chain, the chain with its C++ twins and the pump's own chain (with the
    effects' own random numbers off: those are held by level above)."""
    rate = nativeengine.RATE
    x = voice(rate)
    native.use(None)
    py = voicefx.VoiceChain()
    py.configure(spec(name, quiet=True))
    want = run_chain(py, x, rate)
    assert all(e.twin is None for e in py._effects)
    native.use(LIBS)
    tw = voicefx.VoiceChain()
    tw.configure(spec(name, quiet=True))
    got = run_chain(tw, x, rate)
    assert native.all_native(tw._effects)
    pv = native.PumpVoice(LIBS)
    assert pv.sync(tw)
    pv.reset()
    pump = np.concatenate([pv.run(x[s:s + 480]) for s in range(0, len(x), 480)])
    assert np.abs(want).max() > 0.01
    np.testing.assert_allclose(got, want, atol=TOL * 5)
    np.testing.assert_allclose(pump, want, atol=TOL * 5)


def test_the_pump_chain_follows_a_moved_slider():
    rate = nativeengine.RATE
    x = voice(rate)
    native.use(None)
    py = voicefx.VoiceChain()
    py.configure(spec("Cave"))
    native.use(LIBS)
    tw = voicefx.VoiceChain()
    tw.configure(spec("Cave"))
    pv = native.PumpVoice(LIBS)
    half = len(x) // 2 // 480 * 480
    want = run_chain(py, x[:half], rate)
    run_chain(tw, x[:8], rate)   # (the twins made)
    assert pv.sync(tw)
    pump = np.concatenate([pv.run(x[s:s + 480]) for s in range(0, half, 480)])
    s2 = spec("Cave")
    s2["effects"]["reverb"]["size"] = 20
    py.configure(s2)
    tw.configure(s2)
    want = np.concatenate([want, run_chain(py, x[half:], rate)])
    run_chain(tw, np.zeros(8, np.float32), rate)   # (the new settings swapped in)
    assert pv.sync(tw)
    pump = np.concatenate([pump] + [pv.run(x[s:s + 480]) for s in range(half, len(x), 480)])
    np.testing.assert_allclose(pump, want, atol=TOL * 5)


def test_what_the_pump_cant_make_stays_python():
    pv = native.PumpVoice(LIBS)
    c = voicefx.VoiceChain()
    c.configure(spec("Chipmunk"))
    run_chain(c, voice(48000, 0.05), 48000)
    assert pv.sync(c)
    s = spec("Chipmunk")
    s["effects"]["cat"] = {"on": True}   # (still Python's)
    c.configure(s)
    run_chain(c, voice(48000, 0.05), 48000)
    assert not native.all_native(c._effects) and not pv.sync(c)
    c.configure(spec("Chipmunk"))
    run_chain(c, voice(44100, 0.05), 44100)   # not the pump's rate
    assert not pv.sync(c)
    run_chain(c, voice(48000, 0.05), 48000)
    assert pv.sync(c)
    c.replace = True
    assert not pv.sync(c)
    c.replace = False
    c.source = object()
    assert not pv.sync(c)


# ------------------------------------------------------------------ the pump makes it

def test_the_pump_makes_your_voice_without_python(tmp_path):
    from soundboard.mic import micring as dm
    from test_micpump import Effect, publish, send_params, sine
    B, SR = dm.BLOCK, dm.RATE
    p = tmp_path / "ring2.bin"
    p.write_bytes(dm.new_ring_bytes())
    ring = dm.RingWriter(p)
    ring.set_lead(0.03)
    nat = nativeengine.NativeEngine(LIBS)
    try:
        nat.close()
        nat.pull(nativeengine.LANE_SEND)
        nat.params(nativeengine.LANE_SEND, send_params())
        chain = voicefx.VoiceChain()
        chain.configure(spec("Male voice"))
        run_chain(chain, voice(SR, 0.02), SR)
        pv = native.PumpVoice(LIBS)
        assert pv.sync(chain)
        pv.reset()
        assert nat.mic_voice(pv.h)
        nat.mic_flags(True, True, None)   # (no Python insert comes: it never waits)
        before = nat.mic_voice_blocks()
        publish(ring, sine(0, B))
        pos = ring.mic_write_pos
        assert nat.mic_start(nativeengine.LANE_SEND, ring.address(), pos) == 0
        Effect(ring).run(0.3)
        time.sleep(0.05)
        nat.mic_stop()
        st = nat.mic_stats()
        assert st["late"] == 0 and st["sent"] >= 25, st
        assert nat.mic_voice_blocks() - before == st["sent"]
        # what's sent is that voice made from the clean mic, from its first frame
        native.use(None)
        py = voicefx.VoiceChain()
        py.configure(spec("Male voice"))
        clean = sine(pos, ring.write_pos)[:, 0]
        want = run_chain(py, clean, SR, B)
        got = ring.data[:ring.write_pos].copy()
        assert np.abs(want).max() > 0.05
        np.testing.assert_allclose(got, want, atol=1e-4)
    finally:
        nat.mic_voice(None)
        nat.mic_stop()
        nat.close()
        ring.close()


def test_the_pump_refuses_a_chain_at_another_rate():
    nat = nativeengine.NativeEngine(LIBS)
    try:
        h = LIBS[1].ob_vc_new(44100)
        assert h and not nat.mic_voice(h)
        LIBS[1].ob_vc_free(h)
        assert nat.mic_voice(None)   # (cleared)
    finally:
        nat.close()


# ------------------------------------------------------------------ the engine's side

@pytest.fixture
def eng():
    from soundboard.audio.engine import Engine
    from soundboard.mic import micring as dm
    nat = nativeengine.NativeEngine(LIBS)
    e = Engine()
    e.native = nat
    e.main_direct = True
    e.direct_mode = dm.MODE_REPLACE
    e.rates["mic"] = nativeengine.RATE
    yield e
    nat.mic_voice(None)
    nat.close()


def test_the_engine_hands_the_pump_a_voice_it_can_make(eng):
    from soundboard.audio.enginenative import MicPumpLink
    link = MicPumpLink(eng)
    chain = voicefx.VoiceChain()
    chain.configure(spec("Ghost"))
    run_chain(chain, voice(nativeengine.RATE, 0.02), nativeengine.RATE)
    eng.voice_chain, eng.voice_level = chain, False
    assert link.flags()[:2] == (True, True) and eng._nat_voice
    eng.voice_level = True   # Keep my voice at one volume: Python's
    link.flags()
    assert not eng._nat_voice
    eng.voice_level = False
    link.flags()
    assert eng._nat_voice
    link.ended()
    assert not eng._nat_voice


def test_python_skips_the_voice_the_pump_makes(eng):
    chain = voicefx.VoiceChain()
    chain.configure(spec("Ghost"))
    eng.voice_chain, eng.voice_level = chain, False
    eng.main_stream = object()   # (only "is there one")
    x = np.stack([voice(nativeengine.RATE, 0.01)] * 2, 1)
    y = eng._mic_direct(x.copy(), nativeengine.RATE)
    assert np.abs(y).max() > 0.01   # Python made it (the pump doesn't yet)
    eng._native_pump_voice(chain)
    assert eng._nat_voice
    y = eng._mic_direct(x.copy(), nativeengine.RATE)
    assert isinstance(y, np.ndarray) and y.shape == x.shape and not y.any()   # never your voice
    eng.mic_check = True   # something here hears it: Python makes it too
    y = eng._mic_direct(x.copy(), nativeengine.RATE)
    assert np.abs(y).max() > 0.01


PHASE2 = ("wobble", "flanger", "wah", "helmet", "shout", "bitcrush", "ringmod", "growl",
          "polish", "robot", "monk", "harmony")


@pytest.mark.parametrize("rate", [8000, 16000, 96000, 192000])
def test_the_rest_matches_python_at_any_mic_rate(rate):
    worst = []
    for etype in PHASE2:
        cfg = quiet_radio(etype, {})
        err, _ = compare(etype, cfg, moved(etype, cfg), rate=rate)
        if err >= TOL:
            worst.append((etype, err))
    assert not worst, worst


def test_hostile_blocks_never_break_an_effect():
    """Silence, full scale, clipped junk and odd block sizes (one sample, the C++ limit and
    past it) through every effect: always a finite block of the same length."""
    rate = 48000
    rng = np.random.default_rng(9)
    for etype in native.SLOTS:
        if etype == "voice_output":
            continue
        cls = REGISTRY[etype]
        cfg = {q.key: float(rng.uniform(q.lo, q.hi)) for q in cls.params}
        e = cls(rate, cfg)
        tw = native.Twin(e, LIBS)
        for x in (np.zeros(480, np.float32), np.ones(1, np.float32),
                  np.full(8192, -1, np.float32), np.sign(rng.standard_normal(8193)).astype(
                      np.float32) * 4, voice(rate, 0.3)):
            y = tw.run(e, x.copy())
            assert y.shape == x.shape and np.isfinite(y).all(), etype
