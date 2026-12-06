"""The voice changer's effects in C++ (native/engine/obvoice.cpp, voicefx.native): each one
held to its Python (soundboard/audio/reference/voicelegacy, what the app ran before) on the
same input, block by block, with its settings moved half-way;
the filter designs held to dsp's; whole voices (every preset, and mixed-in voices) through
VoiceChain with and without the twins and through the pump's own chain; and the native mic
pump making the voice itself (no Python insert).

The voices that roll dice (which call an animal makes, a blip's note, the breath) run with
every draw fixed on both sides (`Still` here, obvoice.cpp's ob_vfx_still), so the rest is
held to Python exactly; with the dice on they're held by level.

No real mic anywhere: test signals, and a thread standing in for the mic effect as in
test_micpump. Needs the DLL built (scripts/buildtools/build_engine.py); skips elsewhere."""
from __future__ import annotations

import ctypes
import time

import numpy as np
import pytest

from soundboard import voicefx
from soundboard.audio import dsp, nativeengine
from soundboard.audio.reference.voicelegacy import LEGACY
from soundboard.voicefx import PRESETS, REGISTRY, native

LIBS = nativeengine.load() if nativeengine._path().is_file() else None
pytestmark = pytest.mark.skipif(LIBS is None, reason="obengine isn't built here")
TOL = 2e-5   # (float32 maths in both; the worst seen is ~3e-7)
_BUILT_IN = {t: REGISTRY[t] for t in LEGACY}


def python_side(on: bool) -> None:
    """Chains made from now on build the built-in effects as their Python (on) or as the
    app's, run in C++ (off). Put back after every test."""
    REGISTRY.update(LEGACY if on else _BUILT_IN)


class Still:
    """numpy's generator as the critters use it, every draw a fixed one: the same draws as
    obvoice.cpp's CRng when ob_vfx_still is on."""

    def __init__(self):
        self.k = 0

    def _z(self, n: int) -> np.ndarray:
        z = np.sin(np.arange(self.k, self.k + n) * 0.7071 + 0.3)
        self.k += n
        return z

    def standard_normal(self, n=None):
        return self._z(1)[0] if n is None else self._z(n)

    def normal(self, loc=0.0, scale=1.0):
        return loc + scale * self._z(1)[0]

    def random(self):
        return 0.5

    def uniform(self, a=0.0, b=1.0):
        return a + (b - a) * 0.5

    def integers(self, n):
        return 0


DICE = [True]   # the critters' draws fixed (a test that wants them random sets False)


@pytest.fixture(autouse=True)
def twins(monkeypatch):
    from soundboard.audio.reference.voicelegacy import animals
    made = animals._Critter.__init__

    def init(self, rate, values=None):
        made(self, rate, values)
        if DICE[0]:
            self.rng = Still()
    monkeypatch.setattr(animals._Critter, "__init__", init)
    # no recorded calls unless a test hands them in (a chain asks for them in the background,
    # and a copy downloaded earlier on this PC would land mid-test on one side only)
    from soundboard.voicefx import critters
    monkeypatch.setattr(critters, "_calls", {})
    monkeypatch.setattr(critters, "fetch", lambda *a, **k: None)
    monkeypatch.setattr(critters, "stretch_later", lambda *a, **k: None)
    DICE[0] = True
    # put back what the next file finds (not "looked for and not there": that sticks)
    monkeypatch.setattr(native, "_libs", native._libs)
    native.use(LIBS)
    LIBS[1].ob_vfx_still(1)
    voicefx.set_light(False)
    yield
    python_side(False)
    LIBS[1].ob_vfx_still(0)
    voicefx.set_light(False)


def dice_on():
    """The critters' random numbers random again, both sides."""
    DICE[0] = False
    LIBS[1].ob_vfx_still(0)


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
    a, b = LEGACY[cls.type](rate, cfg), cls(rate, cfg)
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
    ("pitch_loud", {"quiet": -5, "loud": 12, "quiet_db": -50, "loud_db": -15}),
    ("pitch_loud", {"quiet": 3, "loud": -8, "quiet_db": -30, "loud_db": -20}),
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
        a, b = LEGACY[cls.type](rate, cfg), cls(rate, cfg)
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
        a, b = LEGACY[cls.type](rate, cfg), cls(rate, cfg)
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
    a, b = LEGACY[cls.type](rate, {"noise": 0}), cls(rate, {"noise": 0})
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
    a, b = LEGACY[cls.type](rate, cfg), cls(rate, cfg)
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
    the C++ one rolls its own dice, so the counts match, not the moments. (Two minutes:
    their ratio's spread is about 0.06 then, so the bound is many spreads wide. Short takes
    flaked: over 3 s the spread was 0.47.)"""
    x, ya, yb = _level("glitch", {"amount": 0.8, "length": 60}, secs=120.0)
    pa, pb = (float(np.mean(np.abs(y - x) > 1e-6)) for y in (ya, yb))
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


def test_every_preset_is_all_in_cpp():
    assert len(FULL) == len(PRESETS)


@pytest.mark.parametrize("name", FULL)
def test_each_whole_voice_sounds_the_same_three_ways(name):
    """Python's chain, the chain with its C++ twins and the pump's own chain (with the
    effects' own random numbers off: those are held by level above)."""
    rate = nativeengine.RATE
    x = voice(rate)
    python_side(True)
    py = voicefx.VoiceChain()
    py.configure(spec(name, quiet=True))
    want = run_chain(py, x, rate)
    assert all(e.twin is None for e in py._effects)
    python_side(False)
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
    half = len(x) // 2 // 480 * 480
    python_side(True)
    py = voicefx.VoiceChain()
    py.configure(spec("Cave"))
    want = run_chain(py, x[:half], rate)
    python_side(False)
    tw = voicefx.VoiceChain()
    tw.configure(spec("Cave"))
    pv = native.PumpVoice(LIBS)
    run_chain(tw, x[:8], rate)   # (the twins made)
    assert pv.sync(tw)
    pump = np.concatenate([pv.run(x[s:s + 480]) for s in range(0, half, 480)])
    s2 = spec("Cave")
    s2["effects"]["reverb"]["size"] = 20
    python_side(True)
    py.configure(s2)
    want = np.concatenate([want, run_chain(py, x[half:], rate)])
    python_side(False)
    tw.configure(s2)
    run_chain(tw, np.zeros(8, np.float32), rate)   # (the new settings swapped in)
    assert pv.sync(tw)
    pump = np.concatenate([pump] + [pv.run(x[s:s + 480]) for s in range(half, len(x), 480)])
    np.testing.assert_allclose(pump, want, atol=TOL * 5)


def test_what_the_pump_cant_make_stays_python(monkeypatch):
    pv = native.PumpVoice(LIBS)
    c = voicefx.VoiceChain()
    c.configure(spec("Chipmunk"))
    run_chain(c, voice(48000, 0.05), 48000)
    assert pv.sync(c)

    class AddOn(voicefx.Effect):   # (an add-on's effect: Python's)
        type = "zz_addon"
        name = "Add-on"

        def run(self, x, rate):
            return x
    s = spec("Chipmunk")
    s["effects"]["zz_addon"] = {"on": True}
    monkeypatch.setitem(REGISTRY, "zz_addon", AddOn)
    c.configure(s)
    run_chain(c, voice(48000, 0.05), 48000)
    assert not native.all_native(c._effects) and not pv.sync(c)
    monkeypatch.delitem(REGISTRY, "zz_addon")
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
        python_side(True)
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
    eng.voice_level = True   # Keep my voice at one volume: the pump's too
    link.flags()
    assert eng._nat_voice and eng._nat_level
    eng.voice_level = False
    link.flags()
    assert eng._nat_voice and not eng._nat_level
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
          "polish", "robot", "monk", "harmony", "cat", "dog", "goat", "sheep", "cow", "duck",
          "pig", "farm", "fart", "chatter", "drums", "whistle", "kazoo", "nasal_hum",
          "arcade_melody")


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


# ------------------------------------------------------------------ the voices that listen

CRITTERS = ("cat", "dog", "goat", "sheep", "cow", "duck", "pig", "farm", "fart", "chatter",
            "drums", "whistle", "kazoo", "nasal_hum", "arcade_melody")


def _calls(seed: int, count: int, secs: float = 0.4) -> tuple[np.ndarray, ...]:
    """Stand-in recorded calls (critters.RATE, about CALL_RMS loud), each its own length."""
    rng = np.random.default_rng(seed)
    out = []
    for i in range(count):
        n = int(critters_rate() * secs * (0.6 + 0.3 * i))
        t = np.arange(n) / critters_rate()
        c = np.sin(2 * np.pi * (300 + 90 * i) * t) * np.hanning(n) * 0.14
        out.append((c + 0.01 * rng.standard_normal(n)).astype(np.float32))
    return tuple(out)


def critters_rate() -> int:
    from soundboard.voicefx import critters
    return critters.RATE


@pytest.fixture
def recorded(monkeypatch):
    """Every call and drum 'downloaded' (stand-ins)."""
    from soundboard.voicefx import critters
    got = {}
    for i, kind in enumerate(("cat", "dog", "goat", "sheep", "cow", "duck", "pig", "fart",
                              "cowbell", "donkey", "drum-kick", "drum-snare", "drum-hat",
                              "drum-crash")):
        got[kind] = _calls(i, 2 + i % 3)
    monkeypatch.setattr(critters, "_calls", got)
    return got


@pytest.mark.parametrize("etype", CRITTERS)
@pytest.mark.parametrize("rate", [44100, 48000])
def test_the_made_up_critters_match_python(etype, rate):
    """No recordings yet (or offline): the calls, blips, drums and tunes made in code."""
    cfg = {q.key: q.default for q in REGISTRY[etype].params}
    err, pk = compare(etype, cfg, moved(etype, cfg), rate=rate)
    assert pk > 0.01 and err < TOL, (err, pk)


@pytest.mark.parametrize("etype", ("cat", "dog", "goat", "sheep", "cow", "duck", "pig",
                                   "farm", "fart", "drums"))
@pytest.mark.parametrize("calls", [0.0, 0.6])
def test_the_recorded_calls_play_like_python(recorded, etype, calls):
    cfg = {q.key: q.default for q in REGISTRY[etype].params}
    if "calls" in cfg:
        cfg["calls"] = calls
    err, pk = compare(etype, cfg, moved(etype, cfg))
    assert pk > 0.01 and err < TOL, (err, pk)


def test_calls_that_come_in_mid_word_are_picked_up(monkeypatch):
    """The download lands while you talk: the next call is a recording, on both sides."""
    from soundboard.voicefx import critters
    monkeypatch.setattr(critters, "_calls", {})
    rate = 48000
    a, b = LEGACY["cat"](rate, {}), REGISTRY["cat"](rate, {})
    tw = native.Twin(b, LIBS)
    x = voice(rate)
    ya, yb = np.zeros_like(x), np.zeros_like(x)
    for s, e in blocks(len(x)):
        if s >= len(x) // 3 and "cat" not in critters._calls:
            critters._calls["cat"] = _calls(5, 3)
        ya[s:e] = a.run(x[s:e].copy(), rate)
        yb[s:e] = tw.run(b, x[s:e].copy())
    assert np.abs(ya).max() > 0.01
    np.testing.assert_allclose(yb, ya, atol=TOL)


def test_a_replaced_set_of_calls_stays_alive_for_cpp(recorded):
    """Calls handed to C++ and then replaced (a new length) are kept, not freed under it."""
    import gc
    import weakref
    from soundboard.voicefx import critters
    e = REGISTRY["dog"](48000, {})
    tw = native.Twin(e, LIBS)
    tw.run(e, voice(48000, 0.1))
    old = weakref.ref(critters._calls["dog"][0])
    critters._calls["dog"] = _calls(9, 2)
    tw.run(e, voice(48000, 0.1))
    gc.collect()
    assert old() is not None   # (kept by the twin until KEEP_S of audio has run past it)


def test_a_replaced_set_goes_once_enough_audio_has_run_past_it(recorded, monkeypatch):
    """Not after a time: a voice that's off for minutes runs nothing, and a call it started
    before may still be playing when it comes back. Gone once it has run KEEP_S past it."""
    import gc
    import weakref
    from soundboard.voicefx import critters
    monkeypatch.setattr(native, "KEEP_S", 0.2)
    e = REGISTRY["dog"](48000, {})
    tw = native.Twin(e, LIBS)
    tw.run(e, voice(48000, 0.1))
    old = weakref.ref(critters._calls["dog"][0])
    critters._calls["dog"] = _calls(9, 2)
    tw.run(e, voice(48000, 0.1))
    time.sleep(0.3)                # (time alone lets nothing go)
    tw.run(e, voice(48000, 0.05))
    gc.collect()
    assert old() is not None
    for _ in range(3):             # 0.15 s more run: past KEEP_S
        tw.run(e, voice(48000, 0.05))
    gc.collect()
    assert old() is None


@pytest.mark.parametrize("name", ["Deep voice", "Chipmunk", "Cave"])
def test_a_settings_only_chain_shows_the_same_latency(name):
    """Its twins make their C++ effect when asked for the latency (the Voice tab's)."""
    rate = nativeengine.RATE
    a = voicefx.VoiceChain()
    a.configure(spec(name))
    a.settings_only(rate)
    assert all(e.twin is not None and e.twin.h is None for e in a._effects)
    b = voicefx.VoiceChain()
    b.configure(spec(name))
    run_chain(b, np.zeros(8, np.float32), rate)
    assert a.latency() == pytest.approx(b.latency())
    if name != "Cave":
        assert a.latency() > 0
    pv = native.PumpVoice(LIBS)   # (and hands its settings over like a run one)
    assert pv.sync(a)


def test_the_pumps_chain_lets_go_of_a_voice_switched_off():
    import gc
    import weakref
    pv = native.PumpVoice(LIBS)
    c = voicefx.VoiceChain()
    c.configure(spec("Chipmunk"))
    run_chain(c, voice(48000, 0.05), 48000)
    assert pv.sync(c)
    gone = [weakref.ref(e) for e in c._effects]
    c.enabled = False
    assert not pv.sync(c)
    del c
    gc.collect()
    assert all(r() is None for r in gone)


def test_presets_cycled_on_the_pump_dont_pile_up_their_calls(recorded, monkeypatch):
    import gc
    import weakref
    monkeypatch.setattr(native, "KEEP_S", 0.05)
    pv = native.PumpVoice(LIBS)
    c = voicefx.VoiceChain()
    first = None
    for _ in range(2):
        for t in ("dog", "cat", "goat", "drums", "farm"):
            c.configure({"enabled": True, "effects": {t: {"on": True}}})
            run_chain(c, voice(48000, 0.02), 48000)
            assert pv.sync(c)
            assert list(pv._banks) == [(-1, native.SLOT[t])]
            if first is None:
                first = weakref.ref(pv._banks[(-1, native.SLOT[t])][3])   # (its pointers)
            pv.run(np.zeros(4800, np.float32))   # (0.1 s run: past KEEP_S)
    assert len(pv._kept) <= 2
    gc.collect()
    assert first() is None   # (the first set, handed back once C++ ran well past it)


def test_the_pumps_chain_counts_what_it_ran():
    pv = native.PumpVoice(LIBS)
    assert pv._ran() == 0
    pv.run(np.zeros(1000, np.float32))
    pv.run(np.zeros(20000, np.float32))   # (in pieces of MAXB: all counted)
    assert pv._ran() == 21000


def _beds(rng, sounds: int):
    from soundboard.voicefx.backdrop import Beds
    loops = {k: (0.3 * rng.standard_normal(int(48000 * (0.5 + i * 0.1)))).astype(np.float32)
             for i, k in enumerate(("rain", "wind", "engine", "crowd", "space", "fire",
                                    "window"))}
    snd = tuple((f"s{i}", (0.2 * rng.standard_normal(30000 + 7 * i)).astype(np.float32),
                 0.3 + 0.2 * i) for i in range(sounds))
    return Beds(loops, snd)


@pytest.mark.parametrize("rate", [44100, 48000])
@pytest.mark.parametrize("talk", [0, 1])
def test_the_background_matches_python(rate, talk):
    """Its loops (and board sounds) behind your voice, sliders and sounds changing."""
    rng = np.random.default_rng(4)
    cfg = {"rain": 0.6, "wind": 0.3, "crowd": 1.0, "talk": talk}
    a, b = LEGACY["backdrop"](rate, cfg), REGISTRY["backdrop"](rate, cfg)
    tw = native.Twin(b, LIBS)
    beds1, beds2 = _beds(rng, 3), _beds(rng, 1)
    x = voice(rate)
    ya, yb = np.zeros_like(x), np.zeros_like(x)
    bl = list(blocks(len(x)))
    for j, (s, e) in enumerate(bl):
        beds = None if j < 3 else beds1 if j < len(bl) // 2 else beds2
        if j == len(bl) * 3 // 4:
            a.set_values(dict(cfg, rain=0.0, fire=0.8))
            b.set_values(dict(cfg, rain=0.0, fire=0.8))
        a.beds = b.beds = beds
        ya[s:e] = a.run(x[s:e].copy(), rate)
        yb[s:e] = tw.run(b, x[s:e].copy())
    assert np.abs(ya - x).max() > 0.01
    np.testing.assert_allclose(yb, ya, atol=TOL)


def _layered(amount: float) -> dict:
    """Your voice through Mecha, with a Cat and a Chipmunk mixed in. Mecha without its pitch
    step: that one is ~3e-7 off Python, and the Cat's ear turns so small a change into a
    1e-4 one (Python against itself does the same), which isn't what this checks."""
    s = spec("Mecha", quiet=True)
    del s["effects"]["pitch"]
    s["effects"]["layers"] = {"stack": [
        {"voice": "Cat", "on": True, "amount": amount,
         "effects": {"cat": {"on": True}, "reverb": {"on": True, "size": 40}}},
        {"voice": "Chipmunk", "on": True, "amount": 1.0,
         "effects": {t: dict(c, on=True) for t, c in PRESETS["Chipmunk"].items()}}]}
    return s


def test_mixed_in_voices_sound_the_same_three_ways():
    rate = nativeengine.RATE
    x = voice(rate)
    half = len(x) // 2 // 480 * 480
    python_side(True)
    py = voicefx.VoiceChain()
    py.configure(_layered(0.5))
    want = run_chain(py, x[:half], rate)
    py.configure(_layered(0.8))   # (its amount moved: a glide)
    want = np.concatenate([want, run_chain(py, x[half:], rate)])
    python_side(False)
    tw = voicefx.VoiceChain()
    tw.configure(_layered(0.5))
    got = run_chain(tw, x[:half], rate)
    assert native.all_native(tw._effects)
    assert any(native.native_layer(e) for e in tw._effects)
    tw.configure(_layered(0.8))
    got = np.concatenate([got, run_chain(tw, x[half:], rate)])
    np.testing.assert_allclose(got, want, atol=TOL * 5)
    # the pump's own chain, the same way (the slider moved half-way)
    tw2 = voicefx.VoiceChain()
    tw2.configure(_layered(0.5))
    run_chain(tw2, x[:8], rate)
    pv = native.PumpVoice(LIBS)
    assert pv.sync(tw2)
    pv.reset()
    pump = [pv.run(x[s:s + 480]) for s in range(0, half, 480)]
    tw2.configure(_layered(0.8))
    run_chain(tw2, np.zeros(8, np.float32), rate)
    assert pv.sync(tw2)
    pump += [pv.run(x[s:s + 480]) for s in range(half, len(x), 480)]
    np.testing.assert_allclose(np.concatenate(pump), want, atol=TOL * 5)


def _three_ways(specs: list[dict]):
    """Python's chain and the pump's own chain, through `specs` one after another (each for
    an equal share of the voice): the pump's output, Python's."""
    rate = nativeengine.RATE
    x = voice(rate, 3.0)
    cut = [len(x) * i // len(specs) // 480 * 480 for i in range(len(specs))] + [len(x)]
    python_side(True)
    py = voicefx.VoiceChain()
    want = []
    for i, s in enumerate(specs):
        py.configure(s)
        want.append(run_chain(py, x[cut[i]:cut[i + 1]], rate))
    python_side(False)
    tw = voicefx.VoiceChain()
    pv = native.PumpVoice(LIBS)
    pump = []
    for i, s in enumerate(specs):
        tw.configure(s)
        run_chain(tw, np.zeros(8, np.float32), rate)
        assert pv.sync(tw)
        if not i:
            pv.reset()
        pump += [pv.run(x[j:j + 480]) for j in range(cut[i], cut[i + 1], 480)]
    return np.concatenate(pump), np.concatenate(want)


def _pitched_layer(amount: float, semitones: float) -> dict:
    s = spec("Cave", quiet=True)
    s["effects"]["layers"] = {"stack": [
        {"voice": "x", "on": True, "amount": amount,
         "effects": {"pitch": {"on": True, "semitones": semitones}}}]}
    return s


@pytest.mark.parametrize("amount", [0.01, 0.4, 1.0])
def test_a_mixed_in_voice_blends_like_python(amount):
    """Hardly any of it, some of it and all of it (its delay line used, then not)."""
    got, want = _three_ways([_pitched_layer(amount, 5)])
    assert np.abs(want).max() > 0.01
    np.testing.assert_allclose(got, want, atol=TOL * 5)


def test_a_mixed_in_voice_whose_delay_changes_mid_play_is_python_s():
    """Its pitch moved (so its delay), blended in, full, and back to partly."""
    got, want = _three_ways([_pitched_layer(0.5, 5), _pitched_layer(0.5, -7),
                             _pitched_layer(1.0, -7), _pitched_layer(0.3, 3)])
    np.testing.assert_allclose(got, want, atol=TOL * 5)


def test_pitch_switched_off_then_on_again_is_python_s():
    """Its history keeps being written while it's off: the restart reads it back."""
    rate = 48000
    on = {q.key: q.default for q in REGISTRY["pitch"].params}
    on.update(semitones=4, tune=0.6)
    off = dict(on, semitones=0, tune=0, size=0)
    a, b = LEGACY["pitch"](rate, on), REGISTRY["pitch"](rate, on)
    tw = native.Twin(b, LIBS)
    x = voice(rate, 3.0)
    ya, yb = np.zeros_like(x), np.zeros_like(x)
    bl = list(blocks(len(x)))
    for j, (s, e) in enumerate(bl):
        if j * 3 == len(bl) or j * 3 == 2 * len(bl):
            cfg = off if j * 3 == len(bl) else on
            a.set_values(cfg)
            b.set_values(cfg)
        ya[s:e] = a.run(x[s:e].copy(), rate)
        yb[s:e] = tw.run(b, x[s:e].copy())
    assert np.abs(ya).max() > 0.01
    np.testing.assert_allclose(yb, ya, atol=TOL)


def test_a_mixed_in_voice_with_its_own_blend_stays_python():
    s = spec("Chipmunk")
    s["effects"]["layers"] = {"stack": [{"voice": "x", "on": True, "amount": 0.5, "effects": {
        "pitch": {"on": True, "semitones": 3}, "voice_output": {"on": True}}}]}
    c = voicefx.VoiceChain()
    c.configure(s)
    run_chain(c, voice(48000, 0.05), 48000)
    assert not native.all_native(c._effects)
    assert not native.PumpVoice(LIBS).sync(c)


def test_the_pump_plays_the_recorded_calls(recorded):
    rate = nativeengine.RATE
    x = voice(rate)
    s = spec("Farm") if "Farm" in PRESETS else {"enabled": True,
                                                "effects": {"farm": {"on": True}}}
    python_side(True)
    py = voicefx.VoiceChain()
    py.configure(s)
    want = run_chain(py, x, rate)
    python_side(False)
    tw = voicefx.VoiceChain()
    tw.configure(s)
    run_chain(tw, x[:8], rate)
    pv = native.PumpVoice(LIBS)
    assert pv.sync(tw)
    pv.reset()
    pump = np.concatenate([pv.run(x[s_:s_ + 480]) for s_ in range(0, len(x), 480)])
    assert np.abs(want).max() > 0.01
    np.testing.assert_allclose(pump, want, atol=TOL * 5)


def _loudness(etype: str, cfg: dict, cpp: bool, secs: float = 6.0) -> float:
    rate = 48000
    e = (REGISTRY if cpp else LEGACY)[etype](rate, cfg)
    tw = native.Twin(e, LIBS) if cpp else None
    x = voice(rate, secs, seed=3)
    y = np.concatenate([tw.run(e, x[s:s + 480].copy()) if tw else e.run(x[s:s + 480].copy(),
                                                                         rate)
                        for s in range(0, len(x), 480)])
    return float(np.sqrt(np.mean(y.astype(np.float64) ** 2)))


@pytest.mark.parametrize("etype", ("dog", "fart", "chatter", "whistle", "kazoo", "farm",
                                   "drums"))
def test_with_the_dice_on_they_sound_as_loud_as_python(recorded, etype):
    """Random calls, blips, breath and flutter: the same loudness as Python's, over a
    minute each (their ratio's spread is then about 0.015, the farm's 0.045: each call is
    an animal of its own loudness, so it gets a wider bound; which one it picks is
    test_the_farm_picks_like_python's. Three 6 s takes flaked, the farm's often)."""
    dice_on()
    if etype in ("dog", "fart"):   # (their made-up calls: the breath and jitter)
        from soundboard.voicefx import critters
        critters._calls.pop(etype, None)
    cfg = {q.key: q.default for q in REGISTRY[etype].params}
    py = _loudness(etype, cfg, False, secs=60.0)
    cpp = _loudness(etype, cfg, True, secs=60.0)
    assert py > 0.005 and abs(cpp / py - 1) < (0.25 if etype == "farm" else 0.15), (py, cpp)


def test_the_farm_picks_like_python(recorded):
    """Which animal (and how often a cowbell or donkey) comes from the same odds: each
    recording is its own tone, so the mix of tones says who called."""
    from soundboard.voicefx import critters
    dice_on()
    kinds = ("goat", "duck", "pig", "sheep", "cow", "cowbell", "donkey")
    n = int(critters.RATE * 0.25)
    t = np.arange(n) / critters.RATE
    for i, k in enumerate(kinds):
        critters._calls[k] = ((np.sin(2 * np.pi * (400 + 400 * i) * t) * 0.14)
                              .astype(np.float32),)
    rate = 48000
    talk = np.zeros(rate * 600, np.float32)   # syllables: 0.3 s on, 0.5 s off (~750 calls)
    tt = np.arange(len(talk)) / rate
    talk[(tt % 0.8) < 0.3] = 0.1
    talk *= np.sin(2 * np.pi * 150 * tt).astype(np.float32)

    def share(cpp: bool) -> np.ndarray:
        e = (REGISTRY if cpp else LEGACY)["farm"](rate, {})
        tw = native.Twin(e, LIBS) if cpp else None
        y = np.concatenate([tw.run(e, talk[s:s + 480].copy()) if tw else
                            e.run(talk[s:s + 480].copy(), rate)
                            for s in range(0, len(talk), 480)])
        spec_ = np.abs(np.fft.rfft(y)) ** 2
        f = np.fft.rfftfreq(len(y), 1 / rate)
        got = np.array([spec_[(f > 400 + 400 * i - 100) & (f < 400 + 400 * i + 100)].sum()
                        for i in range(len(kinds))])
        return got / got.sum()
    py, cpp = share(False), share(True)
    assert np.abs(py - cpp).max() < 0.1, (py, cpp)


@pytest.mark.parametrize("name", ["Chipmunk", "Cave", "Robot", "Male voice"])
def test_a_whole_line_renders_in_one_cpp_call_like_python(name, monkeypatch):
    """VoiceChain.render (the computer voice's lines, the AI voice preview) runs the whole
    voice as one C++ chain: the same as Python's effects one after another."""
    rate = 48000
    x = voice(rate, 1.5)
    calls = []
    real = native.render
    monkeypatch.setattr(native, "render", lambda *a, **k: calls.append(1) or real(*a, **k))
    python_side(True)
    py = voicefx.VoiceChain()
    py.configure(spec(name, quiet=True))
    want = py.render(x, rate)
    python_side(False)
    c = voicefx.VoiceChain()
    c.configure(spec(name, quiet=True))
    got = c.render(x, rate)
    assert calls and got.shape == x.shape and np.abs(want).max() > 0.01
    np.testing.assert_allclose(got, want, atol=TOL * 5)


def test_a_rendered_line_with_mixed_in_voices_is_python_s():
    rate = nativeengine.RATE
    x = voice(rate, 1.5)
    python_side(True)
    py = voicefx.VoiceChain()
    py.configure(_layered(0.6))
    want = py.render(x, rate)
    python_side(False)
    c = voicefx.VoiceChain()
    c.configure(_layered(0.6))
    got = c.render(x, rate)
    np.testing.assert_allclose(got, want, atol=TOL * 5)


def test_a_line_with_an_add_on_effect_still_renders(monkeypatch):
    class Half(voicefx.Effect):   # (an add-on's effect: its own Python)
        type = "zz_half"
        name = "Half"

        def run(self, x, rate):
            return x * np.float32(0.5)
    monkeypatch.setitem(REGISTRY, "zz_half", Half)
    s = spec("Chipmunk", quiet=True)
    c = voicefx.VoiceChain()
    c.configure(s)
    x = voice(48000, 1.0)
    full = c.render(x, 48000)
    s["effects"]["zz_half"] = {"on": True}
    c.configure(s)
    assert native.render(c._effects or [Half(48000)], x, 48000) is None
    np.testing.assert_allclose(c.render(x, 48000), full * 0.5, atol=TOL * 5)
