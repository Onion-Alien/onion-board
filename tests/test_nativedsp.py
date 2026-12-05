"""The C++ audio maths (native/dsp/obdsp.cpp) against the Python versions it stands in
for: the same output, block by block, whatever the knobs and block sizes. Runs where the
DLL is built (scripts/buildtools/build_dsp.py) and skips elsewhere."""
import threading
import time

import numpy as np
import pytest

from soundboard.audio import dsp, livefx, nativedsp
from soundboard.audio.sendfx import SmartMono
from soundboard.audio.reference.voicelegacy import Compressor, Distortion, Echo, Flanger, Reverb
from soundboard.audio.reference.voicelegacy.parts import _envelope, _harmonics, _Oversampled, _PitchTracker

needs_dll = pytest.mark.skipif(nativedsp.LIB is None, reason="obdsp isn't built here")
F32 = np.float32
TOLERANCE_DB = -100.0   # float rounding, far under anything anyone can hear


def signal(n, seed=1, stereo=False):
    rng = np.random.default_rng(seed)
    t = np.arange(n) / 48000
    m = 0.3 * np.sin(2 * np.pi * 220 * t) + 0.1 * rng.standard_normal(n)
    m[n // 3:n // 2] = 0.0   # silence in the middle: tails ring out
    if stereo:
        return np.stack([m, np.roll(m, 37) * 0.7], 1).astype(F32)
    return m.astype(F32)


def diff_db(a, b):
    worst = float(np.max(np.abs(np.asarray(a, np.float64) - np.asarray(b, np.float64)), initial=0))
    return 20 * np.log10(max(worst, 1e-30))


@pytest.fixture
def switch(monkeypatch):
    """A callable: True runs what follows in C++, False in Python."""
    real = (nativedsp.LIB, nativedsp.HOLD)
    # dsp's filters have no Python version of their own any more: the Python side runs
    # the numpy reference copies (soundboard/audio/reference/filters.py) in their place
    from soundboard.audio import engineparts, reference, sendfx
    from soundboard.audio.reference import filters as ref
    from soundboard.audio.reference.voicelegacy import pitch, polish
    swaps = [(dsp, "_plan", ref.plan)] + [
        (mod, name, getattr(ref, name))
        for mod in (dsp, engineparts, reference, sendfx, pitch, polish)
        for name in ("running_min", "hermite") if hasattr(mod, name)]
    dsp_real = [getattr(mod, name) for mod, name, _ in swaps]

    def use(native: bool):
        lib, hold = real if native else (None, None)
        monkeypatch.setattr(nativedsp, "LIB", lib)
        monkeypatch.setattr(nativedsp, "HOLD", hold)
        for (mod, name, py), fn in zip(swaps, dsp_real):
            monkeypatch.setattr(mod, name, fn if native else py)
        dsp._plans.clear()
    yield use
    dsp._plans.clear()


def both(switch, make, feed):
    """`feed(make())` once in C++, once in Python."""
    switch(True)
    a = feed(make())
    switch(False)
    b = feed(make())
    switch(True)
    return a, b


def blocks(effect, x, sizes, rate=48000):
    out, i, k = [], 0, 0
    while i < len(x):
        n = sizes[k % len(sizes)]
        out.append(effect.run(x[i:i + n].copy(), rate))
        i += n
        k += 1
    return np.concatenate(out)


@needs_dll
@pytest.mark.parametrize("sizes", [[480], [64], [4096], [2000, 7, 480, 1], [1024, 512, 3000]])
@pytest.mark.parametrize("rate", [48000, 44100, 96000])
def test_reverb_matches_python(switch, sizes, rate):
    x = signal(rate)
    for values in ({}, {"size": 0, "tone": 1500, "mix": 1, "predelay": 0},
                   {"size": 1, "tone": 12000, "mix": 0.5, "predelay": 100}):
        a, b = both(switch, lambda v=values: Reverb(rate, v),
                    lambda e: blocks(e, x, sizes, rate))
        assert a.dtype == F32 and len(a) == len(x)
        assert diff_db(a, b) < TOLERANCE_DB


@needs_dll
def test_reverb_moved_knobs_and_light_mode(switch):
    x = signal(48000)

    def feed(e):
        out = []
        for i, at in enumerate(range(0, len(x), 480)):
            e.p = e._values({"size": (i % 50) / 50, "tone": 2000 + 100 * (i % 90), "mix": 0.5,
                             "predelay": (i // 10) % 100})
            if i % 40 == 20:
                e.set_light(not e.light)
            out.append(e.run(x[at:at + 480].copy(), 48000))
        return np.concatenate(out)

    a, b = both(switch, lambda: Reverb(48000, {}), feed)
    assert diff_db(a, b) < TOLERANCE_DB


@needs_dll
def test_reverb_rings_out_like_python(switch):
    x = np.zeros(480, F32)

    def feed(e):
        e.run(signal(4800), 48000)
        rung = []
        for _ in range(1500):
            e.run(x, 48000)
            rung.append(e.rung_out(livefx.REST_FLOOR))
        return np.array(rung)

    a, b = both(switch, lambda: Reverb(48000, {}), feed)
    assert a.any() and not a[0]
    assert abs(int(np.argmax(a)) - int(np.argmax(b))) <= 1


@needs_dll
@pytest.mark.parametrize("fx", [{"reverb": 0.55},
                                {"bass": 6, "reverb": 0.5, "echo": 0.4, "crunch": 0.3},
                                {"muffle": 0.8, "reverb": 0.3, "bass": 4}])
def test_live_effects_match_python(switch, fx):
    """Stereo, with silence (the resting path), a Stop all (the flush) and the knobs going
    back to 0 (the fade-out)."""
    x = signal(96000, stereo=True)
    x[48000:] = 0.0

    def feed(f):
        out = []
        for i, at in enumerate(range(0, len(x), 480)):
            if i == 70:
                f.flush()
            out.append(f.process(x[at:at + 480].copy(), {} if i > 150 else fx).copy())
        return np.concatenate(out)

    a, b = both(switch, lambda: livefx.LiveFx(48000), feed)
    assert a.shape == x.shape
    assert diff_db(a, b) < TOLERANCE_DB


@needs_dll
@pytest.mark.parametrize("dtype", [np.float32, np.float64])
@pytest.mark.parametrize("n", [1, 63, 480, 5000])
def test_filters_match_python(switch, dtype, n):
    x = signal(n * 5).astype(dtype)
    sos = dsp.butter(4, 300, btype="high", fs=48000)
    b, a = [0.2, 0.3], [1.0, -0.5]

    def run(f, zero):
        zi, out = zero, []
        for at in range(0, len(x), n):
            y, zi = f(x[at:at + n], zi)
            out.append(y)
        return np.concatenate(out), zi

    def feed(_):
        s, zs = run(lambda c, z: dsp.sosfilt(sos, c, zi=z), np.zeros((2, 2)))
        t, zt = run(lambda c, z: dsp.lfilter(b, a, c, zi=z), np.zeros(1))
        return s, zs, t, zt, dsp.sosfilt(sos.astype(F32), x.astype(F32))

    got, want = both(switch, lambda: None, feed)
    for p, q in zip(got, want):
        assert diff_db(p, q) < TOLERANCE_DB


@needs_dll
def test_filter_bank_matches_python(switch):
    bank = np.stack([dsp.butter(2, f, btype="low", fs=48000) for f in (200, 2000, 8000)])
    x = signal(4800, stereo=True).T.astype(np.float64)

    def feed(_):
        y, s = dsp.sosfilt_bank(bank, x[:, :2400])
        z, s = dsp.sosfilt_bank(bank, x[:, 2400:], s)
        return np.concatenate([y, z], axis=2), s

    (a, sa), (b, sb) = both(switch, lambda: None, feed)
    assert diff_db(a, b) < TOLERANCE_DB and diff_db(sa, sb) < TOLERANCE_DB


@needs_dll
@pytest.mark.parametrize("filters, rows, sections", [(1, 2, 1), (3, 1, 2), (16, 2, 3), (2, 40, 1),
                                                     (5, 3, 9)])
def test_side_by_side_filters_match_one_at_a_time(switch, filters, rows, sections):
    """(5, 3, 9): more sections than fit side by side, so it goes one at a time."""
    bank = np.stack([np.vstack([dsp.butter(2, 200 + 150 * f + 40 * k, fs=48000)
                                for k in range(sections)]) for f in range(filters)])
    x = np.stack([signal(2000, seed=r + 1) for r in range(rows)]).astype(np.float64)

    def feed(_):
        y, s = dsp.sosfilt_bank(bank, x[:, :1000])
        z, s = dsp.sosfilt_bank(bank, x[:, 1000:], s)
        return np.concatenate([y, z], axis=2), s

    (a, sa), (b, sb) = both(switch, lambda: None, feed)
    assert diff_db(a, b) < TOLERANCE_DB and diff_db(sa, sb) < TOLERANCE_DB


def smooth_stream(x, designs, sizes, fast, axis=0, poke=False):
    """A SmoothSos over x in blocks of `sizes` (cycled), the design switching to
    designs[k] at block k; the output, every block's rung_out and the final zi. `poke`
    reads and writes zi now and then, as the echo's tone filter does."""
    f = dsp.SmoothSos(fade=300)
    f.FAST = fast
    out, rung, sos, i, k, shortcut = [], [], None, 0, 0, 0
    while i < x.shape[axis]:
        sos = designs.get(k, sos)
        m = sizes[k % len(sizes)]
        part = np.take(x, range(i, min(i + m, x.shape[axis])), axis=axis)
        out.append(np.asarray(f.run(part, sos, axis=axis)).copy())
        shortcut += f._fast is not None
        if poke and k % 11 == 5 and f.zi is not None:
            f.zi = f.zi.copy()
        rung.append(f.rung_out(1e-6))
        i, k = i + m, k + 1
    assert (shortcut > k // 2) == fast    # the shortcut takes most blocks, or none
    return np.concatenate(out, axis=axis), rung, f.zi


@pytest.mark.parametrize("native", [True, False])
@pytest.mark.parametrize("shape", ["mono", "stereo", "stereo-last", "float64"])
@pytest.mark.parametrize("sizes", [[480], [1, 63, 512, 7, 480, 1000]])
@pytest.mark.parametrize("poke", [False, True])
def test_steady_filter_is_bit_identical(switch, native, shape, sizes, poke):
    """SmoothSos's steady-state shortcut against every block through sosfilt: the same
    bits, with knobs moving mid-stream (fades), a switch to straight through and back,
    a design with more sections, float32 and float64 designs."""
    if native and nativedsp.LIB is None:
        pytest.skip("obdsp isn't built here")
    switch(native)
    x = signal(48000, stereo=shape != "mono")
    axis = 0
    if shape == "stereo-last":
        x, axis = np.ascontiguousarray(x.T), 1
    if shape == "float64":
        x = x.astype(np.float64)
    lo = dsp.butter(2, 900, fs=48000)
    designs = {0: lo, 20: dsp.butter(2, 400, btype="high", fs=48000).astype(F32),
               21: dsp.butter(2, 500, btype="high", fs=48000), 40: None,
               50: np.vstack([lo, dsp.butter(2, 3000, fs=48000)]), 75: lo}
    got = smooth_stream(x, designs, sizes, True, axis, poke)
    want = smooth_stream(x, designs, sizes, False, axis, poke)
    assert got[0].dtype == want[0].dtype and got[0].shape == want[0].shape
    assert got[0].tobytes() == want[0].tobytes()
    assert got[1] == want[1]
    assert got[2] is not None and got[2].dtype == want[2].dtype
    assert got[2].shape == want[2].shape and got[2].tobytes() == want[2].tobytes()


@pytest.mark.parametrize("native", [True, False])
def test_steady_filter_layout_change_carries_on(switch, native):
    """Blocks that change dtype mid-stream still join exactly as through sosfilt."""
    if native and nativedsp.LIB is None:
        pytest.skip("obdsp isn't built here")
    switch(native)
    x = signal(9600)
    sos = dsp.butter(2, 700, fs=48000)

    def feed(fast):
        f = dsp.SmoothSos()
        f.FAST = fast
        out = []
        for k, at in enumerate(range(0, len(x), 480)):
            part = x[at:at + 480]
            out.append(f.run(part.astype(np.float64) if k % 3 == 1 else part, sos))
        return np.concatenate(out)

    assert feed(True).tobytes() == feed(False).tobytes()


@needs_dll
def test_filter_leaves_the_callers_state_alone():
    zi = np.ones((1, 2))
    keep = zi.copy()
    dsp.sosfilt(dsp.butter(2, 300, fs=48000), np.ones(480), zi=zi)
    assert (zi == keep).all()


@needs_dll
@pytest.mark.parametrize("sizes", [[480], [1], [1000, 3]])
def test_oversampling_and_crunch_match_python(switch, sizes):
    x = signal(9600)

    def os_feed(o):
        out, i, k = [], 0, 0
        while i < len(x):
            n = sizes[k % len(sizes)]
            out.append(o.run(x[i:i + n].copy(), lambda z: np.tanh(z * 3)))
            i += n
            k += 1
        return np.concatenate(out)

    a, b = both(switch, lambda: _Oversampled(48000), os_feed)
    assert a.dtype == F32 and diff_db(a, b) < TOLERANCE_DB
    a, b = both(switch, lambda: Distortion(48000, {"drive": 24}), lambda e: blocks(e, x, sizes))
    assert diff_db(a, b) < TOLERANCE_DB


@needs_dll
def test_echo_matches_python(switch):
    x = signal(48000)
    a, b = both(switch, lambda: Echo(48000, {"delay": 40, "tone": 3000, "feedback": 0.7}),
                lambda e: blocks(e, x, [480, 2000, 1]))
    assert diff_db(a, b) < TOLERANCE_DB


@needs_dll
def test_echo_moved_knobs_match_python(switch):
    x = signal(48000)

    def feed(e):
        out = []
        for i, at in enumerate(range(0, len(x), 480)):
            e.p = e._values({"delay": 100 + 10 * (i // 20), "tone": 12000 if i % 60 > 30 else 3000,
                             "feedback": 0.5, "mix": 0.5})
            out.append(e.run(x[at:at + 480].copy(), 48000))
        return np.concatenate(out)

    a, b = both(switch, lambda: Echo(48000, {}), feed)
    assert a.dtype == F32 and diff_db(a, b) < TOLERANCE_DB


@needs_dll
@pytest.mark.parametrize("sizes", [[480], [1], [7, 2000]])
def test_compressor_matches_python(switch, sizes):
    x = signal(48000)
    x[20000:24000] *= 3     # over the threshold, and back

    def feed(e):
        out, i, k = [], 0, 0
        while i < len(x):
            n = sizes[k % len(sizes)]
            if k % 10 == 5:
                e.p = e._values({"boost": k % 24, "threshold": -30, "ratio": 8})
            out.append(e.run(x[i:i + n].copy(), 48000))
            i += n
            k += 1
        return np.concatenate(out)

    a, b = both(switch, lambda: Compressor(48000, {}), feed)
    # (its level is in float32 dB: one rounding at 60 dB is a little more than elsewhere)
    assert a.dtype == F32 and diff_db(a, b) < -90


@needs_dll
@pytest.mark.parametrize("sizes", [[480], [64], [2000, 1]])
def test_smart_mono_matches_python(switch, sizes):
    m = signal(48000)
    side = np.roll(signal(48000, seed=2), 11)
    # in phase, then a band out of phase (it flips), then back
    x = np.stack([m, m], 1).astype(F32)
    x[16000:32000, 1] = -m[16000:32000]
    x[32000:, 1] = side[32000:]

    def feed(e):
        out, i, k = [], 0, 0
        while i < len(x):
            n = sizes[k % len(sizes)]
            out.append(e.process(x[i:i + n].copy()))
            i += n
            k += 1
        return np.concatenate(out)

    a, b = both(switch, lambda: SmartMono(48000), feed)
    assert a.dtype == F32 and a.shape == x.shape
    assert diff_db(a, b) < TOLERANCE_DB


@needs_dll
def test_harmonics_match_python(switch):
    rng = np.random.default_rng(3)
    ph = np.cumsum(np.full(480, 2 * np.pi * 110 / 48000)) + 1.0
    old, amps = rng.random(40), rng.random(40)
    a, b = both(switch, lambda: None, lambda _: _harmonics(ph, old, amps))
    assert diff_db(a, b) < -200


@needs_dll
def test_envelope_matches_python(switch):
    t = np.random.default_rng(4).random(50)
    lens = np.full(50, 48)
    a, b = both(switch, lambda: None, lambda _: _envelope(t, 1.0, lens, 48000, 0.004, 0.15))
    assert diff_db(a, b) < -200


@needs_dll
def test_flanger_matches_python(switch):
    x = signal(48000)

    def feed(e):
        out = []
        for i, at in enumerate(range(0, len(x), 480)):
            e.p = e._values({"rate": 2, "depth": 1 + (i // 10) % 6, "feedback": (i // 30) * 0.2,
                             "mix": 0.5})
            out.append(e.run(x[at:at + 480].copy(), 48000))
        return np.concatenate(out)

    a, b = both(switch, lambda: Flanger(48000, {}), feed)
    assert a.dtype == F32 and diff_db(a, b) < TOLERANCE_DB


@needs_dll
@pytest.mark.parametrize("rate", [48000, 44100, 16000])
@pytest.mark.parametrize("hz", [0, 80, 110, 220, 440, 900, 3000])
def test_pitch_tracker_matches_python(switch, rate, hz):
    """Once its window is full of sound (before that, on a run of exact zeros, the Python
    version's answer comes from its FFT's rounding noise)."""
    t = np.arange(rate) / rate
    x = 0.2 * np.sin(2 * np.pi * hz * t) + 0.1 * np.sin(4 * np.pi * hz * t)
    x = (x + 0.002 * np.random.default_rng(5).standard_normal(rate)).astype(F32)

    def feed(tr):
        return np.array([tr.update(x[at:at + 480]) for at in range(0, rate - 480, 480)])

    a, b = both(switch, lambda: _PitchTracker(rate), feed)
    full = _PitchTracker(rate).window // 480 + 1
    assert ((a[full:] > 0) == (b[full:] > 0)).all()
    assert np.max(np.abs(a[full:] - b[full:]), initial=0) < 1e-6


def talk(n, seed=2):
    """Syllables and pauses over a room whose noise gets louder halfway: the gate opens,
    holds, closes and learns a new floor."""
    rng = np.random.default_rng(seed)
    t = np.arange(n) / 48000
    on = (np.sin(2 * np.pi * 0.7 * t) > 0.2) * (0.05 + 0.25 * (np.sin(2 * np.pi * 3.1 * t) > 0))
    room = np.where(t < t[-1] / 2, 0.0005, 0.004)
    return (on * np.sin(2 * np.pi * 150 * t) + room * rng.standard_normal(n)).astype(F32)


def tidy_state(t):
    return (t.g, t.open, t.held, t.peak_db, t.floor_db, t.open_db, t.talking)


@needs_dll
@pytest.mark.parametrize("sizes", [[480], [4096], [7, 480, 1000, 1, 2000, 333, 119, 121],
                                   [64, 240, 961]])
def test_clean_mic_gate_is_the_same_as_python(switch, sizes):
    """Bit for bit, every block and every number AGC and the sensitivity bar read, with
    the gate and Input sensitivity changed along the way."""
    from soundboard.voicefx.cleanmic import Tidy
    x = talk(48000 * 6)

    def feed(t):
        out, states, i, k = [], [], 0, 0
        while i < len(x):
            n = sizes[k % len(sizes)]
            t.gate = (k // 40) % 3 != 2
            t.sense = None if (k // 70) % 2 == 0 else -45.0 + (k // 140)
            out.append(t._gate(x[i:i + n].copy()))   # (the high-pass: above)
            states.append(tidy_state(t))
            i += n
            k += 1
        return np.concatenate(out), states

    (a, sa), (b, sb) = both(switch, Tidy, feed)
    assert a.dtype == b.dtype == F32
    assert np.array_equal(a, b) and sa == sb
    assert any(s[1] for s in sa) and not all(s[1] for s in sa)   # it opened and closed



@needs_dll
def test_clean_mic_gate_keeps_up_with_tiny_blocks(switch):
    """A sample or two a block: thousands in its history (it makes room as it goes)."""
    from soundboard.voicefx.cleanmic import Tidy
    x = talk(9600)

    def feed(t):
        out, i, k = [], 0, 0
        while i < len(x):
            n = (1, 2, 5)[k % 3]
            out.append(t._gate(x[i:i + n].copy()))
            i += n
            k += 1
        return np.concatenate(out), tidy_state(t)

    (a, sa), (b, sb) = both(switch, Tidy, feed)
    assert np.array_equal(a, b) and sa == sb

def crush_feed(make, x, sizes, knobs):
    def feed(e):
        out, i, k = [], 0, 0
        while i < len(x):
            n = sizes[k % len(sizes)]
            e.p = e._values(knobs(k))
            out.append(e.run(x[i:i + n].copy(), 48000))
            i += n
            k += 1
        return np.concatenate(out)
    return feed


@needs_dll
@pytest.mark.parametrize("sizes", [[480], [7, 480, 1000, 1, 2000, 333]])
def test_bit_crusher_is_the_same_as_python(switch, sizes):
    """Bit for bit, the bits, sample rate and mix moved every few blocks."""
    from soundboard.audio.reference.voicelegacy import BitCrush
    x = signal(48000 * 2)

    def knobs(k):
        return {"bits": 2 + (k // 5) % 15, "rate": 1000 + 2300 * ((k // 3) % 10),
                "mix": ((k // 7) % 5) / 4}

    a, b = both(switch, lambda: BitCrush(48000, {}),
                crush_feed(BitCrush, x, sizes, knobs))
    assert a.dtype == F32 and np.array_equal(a, b)


@needs_dll
@pytest.mark.parametrize("sizes", [[480], [7, 480, 1000, 1, 2000, 333]])
def test_chorus_matches_python(switch, sizes):
    """To rounding: the C library's sin and numpy's differ in the last bit."""
    from soundboard.audio.reference.voicelegacy import Chorus
    x = signal(48000 * 2)

    def knobs(k):
        return {"rate": 0.1 + (k // 4) % 8, "depth": 0.5 + (k // 6) % 15,
                "mix": ((k // 5) % 5) / 4}

    a, b = both(switch, lambda: Chorus(48000, {}), crush_feed(Chorus, x, sizes, knobs))
    assert a.dtype == F32 and diff_db(a, b) < TOLERANCE_DB


@needs_dll
@pytest.mark.parametrize("sizes", [[480], [7, 480, 1000, 1, 2000, 333]])
def test_wobble_matches_python(switch, sizes):
    """To rounding, as Chorus."""
    from soundboard.audio.reference.voicelegacy import Wobble
    x = signal(48000 * 2)

    def knobs(k):
        return {"rate": 0.3 + (k // 4) % 12, "vibrato": (k // 6) % 41,
                "tremolo": ((k // 5) % 5) / 4}

    a, b = both(switch, lambda: Wobble(48000, {}), crush_feed(Wobble, x, sizes, knobs))
    assert a.dtype == F32 and diff_db(a, b) < TOLERANCE_DB


@needs_dll
def test_new_calls_refuse_bad_arguments():
    lib = nativedsp.HOLD
    x, y = np.zeros(480, F32), np.zeros(480, F32)
    xp, yp = x.ctypes.data, y.ctypes.data
    edges = np.array([0, 240, 480], np.int64)
    bad = np.array([0, 300, 200], np.int64)
    lv = np.zeros(2, F32)
    assert lib.ob_tidy_levels(xp, 480, edges.ctypes.data, 2, lv.ctypes.data) == 0
    assert lib.ob_tidy_levels(xp, 480, bad.ctypes.data, 2, lv.ctypes.data) < 0
    assert lib.ob_tidy_levels(xp, 481, edges.ctypes.data, 2, lv.ctypes.data) < 0
    g = nativedsp.TidyGate(1.0, False, 0.0, -120.0, -70.0, -60.0)
    g.count[0] = len(g.hist)   # a full history: no room for this block
    dec = np.ones(4)
    assert lib.ob_tidy_gate(xp, yp, 480, edges.ctypes.data, 2, lv.ctypes.data, dec.ctypes.data,
                            g.hist.ctypes.data, len(g.hist), g.count.ctypes.data,
                            g.st.ctypes.data, float("nan"), 1) < 0
    ph, hd = np.array([0.5]), np.zeros(1, F32)
    assert lib.ob_bitcrush(xp, yp, 480, ph.ctypes.data, hd.ctypes.data, 1.5, None, 0.1, None,
                           1.0, None) < 0
    ph[0] = float("nan")
    assert lib.ob_bitcrush(xp, yp, 480, ph.ctypes.data, hd.ctypes.data, 0.5, None, 0.1, None,
                           1.0, None) < 0
    hist, p = np.zeros(100, F32), np.zeros(1)
    assert lib.ob_chorus(hist.ctypes.data, 100, xp, yp, 480, p.ctypes.data, 0.1, 99.0, None,
                         1.0, 0.5) < 0   # reads before the history
    assert lib.ob_wobble(hist.ctypes.data, 100, xp, yp, 480, p.ctypes.data, 0.1, 100.0, None,
                         0.5, None) < 0
    assert lib.ob_wobble(hist.ctypes.data, 100, xp, yp, 480, p.ctypes.data, 0.1, 99.0, None,
                         0.5, None) == 0


@needs_dll
def test_a_bad_call_is_refused_and_changes_nothing():
    lib = nativedsp.HOLD
    x, y, s = np.zeros(8, F32), np.zeros(8, F32), np.zeros(2)
    c = np.array([1.0, 0, 0, 0, 0])
    xp, yp = x.ctypes.data, y.ctypes.data
    for args in ((None, 1, 1, xp, yp, 4, 1, 8, s.ctypes.data),
                 (c.ctypes.data, 0, 1, xp, yp, 4, 1, 8, s.ctypes.data),
                 (c.ctypes.data, 1, 1, xp, yp, 3, 1, 8, s.ctypes.data),
                 (c.ctypes.data, 1, 1, xp, yp, 4, 1, -8, s.ctypes.data)):
        assert lib.ob_sos(*args) < 0
    r = nativedsp.Reverb(48000, 480, dsp.butter(2, 150, btype="high", fs=48000).astype(F32))
    assert lib.ob_reverb_run(r.at, r.bytes - 1, xp, yp, 8, .8, .5, 0, .5, 8, 4) < 0
    assert lib.ob_reverb_run(r.at, r.bytes, xp, yp, 8, .8, .5, 10 ** 7, .5, 8, 4) < 0
    assert lib.ob_reverb_run(r.at, r.bytes, xp, yp, 8, .8, .5, 0, .5, 9, 4) < 0
    assert lib.ob_reverb_run(None, r.bytes, xp, yp, 8, .8, .5, 0, .5, 8, 4) < 0
    r.mem[0] = 0.0   # a state that lost its header
    assert lib.ob_reverb_run(r.at, r.bytes, xp, yp, 8, .8, .5, 0, .5, 8, 4) < 0
    with pytest.raises(ValueError):
        nativedsp.check(-1)


@needs_dll
def test_a_long_call_lets_other_threads_run():
    """Python's lock is free during the reverb: another Python thread gets on with it."""
    x = np.zeros(48000 * 120, F32)
    e = Reverb(48000, {})
    counted, stop = [0], threading.Event()

    def count():
        while not stop.is_set():
            counted[0] += 1

    t = threading.Thread(target=count, daemon=True)
    t.start()
    time.sleep(0.05)
    before = counted[0]
    took = time.perf_counter()
    e.run(x, 48000)
    took = time.perf_counter() - took
    during = counted[0] - before
    stop.set()
    t.join(5)
    assert took > 0.01
    assert during > 1000   # (holding the lock it would be a handful at most)


def test_it_runs_without_the_dll(switch):
    """The Python side of the switch (the effects' own Python, dsp's filters through the
    numpy reference copies): the same calls work."""
    switch(False)
    e = Reverb(48000, {})
    assert e.native is None
    assert len(e.run(signal(480), 48000)) == 480
    assert not e.rung_out(1e-12)
    assert len(dsp.sosfilt(dsp.butter(2, 300, fs=48000), signal(480))) == 480


def test_a_broken_dll_falls_back(monkeypatch, tmp_path):
    bad = tmp_path / nativedsp.NAME
    bad.write_bytes(b"not a library")
    monkeypatch.setattr(nativedsp, "_path", lambda: bad)
    assert nativedsp._load() == (None, None)


def _hermite_read(src, pos0, step, off, n):
    """The numpy cubic read ob_cubic stands in for."""
    pos = pos0 + step * np.arange(n, dtype=np.float64)
    i = pos.astype(np.int64) + off
    f = (pos - pos.astype(np.int64)).astype(F32)
    if src.ndim == 2:
        f = f[:, None]
    from soundboard.audio.reference.filters import hermite
    return hermite(src[i - 1], src[i], src[i + 1], src[i + 2], f)


@needs_dll
@pytest.mark.parametrize("stereo", [False, True])
@pytest.mark.parametrize("pos0,step,off", [(1.25, 1.0594, 0), (0.0, 0.997, 1),
                                           (3.7, 0.5, -2), (1.0, 2.0, 0), (1.5, 0.0, 0)])
def test_cubic_read_matches_python(stereo, pos0, step, off):
    src = signal(4000, stereo=stereo)
    n = 1000
    want = _hermite_read(src, pos0, step, off, n)
    assert np.array_equal(nativedsp.cubic(src, pos0, step, off, n), want)
    dst = np.ones((n,) + src.shape[1:], F32)
    nativedsp.cubic(src, pos0, step, off, n, dst, 0.3)
    assert np.array_equal(dst, F32(1) + want * F32(0.3))


@needs_dll
def test_cubic_read_refuses_reads_outside_the_signal():
    src = signal(100)
    for pos0, step, off, n in ((0.5, 1.0, 0, 10),     # frame -1
                               (1.0, 1.0, 0, 98),     # one past the end
                               (1.0, -1.0, 0, 2), (-1.0, 1.0, 2, 2)):
        with pytest.raises(ValueError):
            nativedsp.cubic(src, pos0, step, off, n)
    with pytest.raises(ValueError):   # a dst that isn't shaped like the source
        nativedsp.cubic(src, 1.0, 1.0, 0, 4, np.zeros((4, 2), F32))
    assert len(nativedsp.cubic(src, 1.0, 1.0, 0, 0)) == 0


@needs_dll
@pytest.mark.parametrize("speed", [1.3, 0.8, 0.5, 2.0, 1.0001])
@pytest.mark.parametrize("loop", [False, True])
@pytest.mark.parametrize("dtype", [np.int16, np.float32])
def test_sound_at_a_speed_matches_python(switch, speed, loop, dtype):
    """A sound played sped up or slowed down, start to end (a loop: round its seam)."""
    from soundboard.audio.engineparts import loop_xf
    from soundboard.audio.reference import ReferenceMix
    data = signal(30000, stereo=True)
    if dtype == np.int16:
        data = (data * 20000).astype(np.int16)
    xf = loop_xf(len(data), 48000) if loop else 0
    g = F32(0.7 / 32768) if dtype == np.int16 else F32(0.7)

    def play(_):
        out, p = [], 0.0
        for k in range(160):
            dst = np.zeros(([480, 64, 1000, 7][k % 4], 2), F32)
            p = ReferenceMix._render_speed(dst, data, float(p), speed, g, loop, xf)
            out.append(dst)
            if p >= len(data):
                break
        return np.concatenate(out), p

    (a, pa), (b, pb) = both(switch, lambda: None, play)
    assert pa == pb
    if speed > 1.0 + 1e-4:   # sped up: the lowpass sums in double in C++, float32 in numpy
        assert diff_db(a, b) < TOLERANCE_DB
    else:
        assert np.array_equal(a, b)


@needs_dll
@pytest.mark.parametrize("speed", [1.06, 1.3, 2.0, 3.7])
@pytest.mark.parametrize("ch", [1, 2])
def test_speed_lowpass_matches_numpy(speed, ch):
    """ob_fir against the np.convolve it stands in for, ends (zeros past them) included."""
    from soundboard.audio.engineparts import _aa_taps
    h = _aa_taps(speed)
    for n in (len(h), len(h) + 1, 2 * len(h), 700):
        x = signal(n + 50, stereo=True)[50:, :ch].copy()
        want = np.stack([np.convolve(x[:, c], h, "same") for c in range(ch)], 1)
        assert diff_db(nativedsp.fir(x, h), want) < TOLERANCE_DB
    assert np.array_equal(nativedsp.fir(np.zeros((0, ch), F32), h), np.zeros((0, ch), F32))
    with pytest.raises(ValueError):
        nativedsp.fir(np.zeros((100, ch), F32), np.ones(4, F32))   # an even length


@needs_dll
@pytest.mark.parametrize("speed", [4.0, 4.3, 10.0, 40.0])
def test_fir_some_matches_fir_bit_for_bit(speed):
    """ob_fir_some (the fast reader's filter, 4x and up) gives ob_fir's exact bits on every
    frame of its main region, and refuses frames near the zero-padded ends."""
    from soundboard.audio.engineparts import _aa_taps
    h = np.ascontiguousarray(_aa_taps(speed))
    half = len(h) // 2
    x = signal(2 * len(h) + 300, stereo=True).copy()
    want = nativedsp.fir(x, h)
    got = np.full_like(x, np.nan)
    lib = nativedsp.HOLD
    for k0 in range(half, len(x) - half, 7):   # in pieces, as the reader asks
        k1 = min(k0 + 7, len(x) - half)
        assert lib.ob_fir_some(x.ctypes.data, len(x), h.ctypes.data, len(h), k0, k1,
                               got.ctypes.data) == 0
    assert np.array_equal(got[half:len(x) - half], want[half:len(x) - half])
    assert lib.ob_fir_some(x.ctypes.data, len(x), h.ctypes.data, len(h), half - 1, half,
                           got.ctypes.data) != 0
    assert lib.ob_fir_some(x.ctypes.data, len(x), h.ctypes.data, len(h), len(x) - half,
                           len(x) - half + 1, got.ctypes.data) != 0


@needs_dll
@pytest.mark.parametrize("rate", [48000, 44100, 16000])
@pytest.mark.parametrize("channels", [0, 1, 2])
def test_splice_search_picks_the_same_point_as_python(rate, channels):
    """ob_splice and PitchShift._splice_point, on voice, music, silence, a steady level,
    noise and a NaN: the same offset every time (both sum in double)."""
    from soundboard.voicefx.builtin import PitchShift
    e = PitchShift(rate, {"semitones": 3}, channels=channels)
    shape = (channels,) if channels else ()
    rng = np.random.default_rng(rate + channels)
    n = 3 * rate

    def shaped(m):
        if not channels:
            return m
        return np.stack([np.roll(m, 13 * c) * (1 - 0.2 * c) for c in range(channels)], 1)

    nan = voice(n).copy()
    nan[n // 2] = np.nan
    sources = [voice(n), signal(n), np.zeros(n, F32), np.full(n, 0.25, F32),
               rng.standard_normal(n).astype(F32), nan]
    work = nativedsp.splice_work(e.seek, e.ovl, channels or 1)
    for src in sources:
        x = np.ascontiguousarray(shaped(src), F32)
        for _ in range(60):
            at = int(rng.integers(0, n - e.seek - 2 * e.ovl))
            back = int(rng.integers(0, e.seek + 1))
            e.inb = x[at:at + e.seek + e.ovl + int(rng.integers(0, 50))].copy()
            e.mid = x[at + back:at + back + e.ovl].copy()
            assert nativedsp.splice(e.inb, e.mid, e.seek, work) == e._splice_point()
    assert e.inb.shape[1:] == shape
    with pytest.raises(ValueError):
        nativedsp.splice(e.inb[:e.seek + e.ovl - 1], e.mid, e.seek, work)
    assert nativedsp.HOLD.ob_splice(e.inb.ctypes.data, channels or 1, e.mid.ctypes.data, e.ovl,
                                    e.seek, work.ctypes.data, len(work) - 1) < 0


@needs_dll
@pytest.mark.parametrize("rows", [1, 2])
@pytest.mark.parametrize("sections", [1, 2, 3, 4, 5])
@pytest.mark.parametrize("dtype", [np.float32, np.float64])
def test_mono_and_stereo_filters_are_bit_identical_to_scipy(rows, sections, dtype):
    """Mono and stereo cascades of up to 4 sections keep their memory in registers: the
    same operations as scipy's sosfilt, so the same bits, block after block."""
    import scipy.signal as ss
    sos = np.vstack([ss.butter(2, 300 + 900 * k, fs=48000, output="sos")
                     for k in range(sections)])
    x = np.stack([signal(3000, seed=r + 1) for r in range(rows)]).astype(dtype)
    p = nativedsp.Iir(sos=sos[None])
    s = np.zeros((1, rows, p.S))
    got = np.concatenate([p.step(np.ascontiguousarray(x[:, a:a + 700]), s, s.ctypes.data)[0]
                          for a in range(0, 3000, 700)], 1)
    want = ss.sosfilt(sos, x.astype(np.float64), axis=1).astype(dtype)
    assert np.array_equal(got, want)


@needs_dll
@pytest.mark.parametrize("st", [3.0, -5.0, 12.0, -12.0, 0.7])
@pytest.mark.parametrize("channels", [0, 2])
def test_pitch_shift_matches_python(switch, st, channels):
    from soundboard.voicefx.builtin import PitchShift
    x = signal(48000, stereo=bool(channels))
    a, b = both(switch, lambda: PitchShift(48000, {"semitones": st}, channels=channels),
                lambda e: blocks(e, x, [480, 64, 1000, 7]))
    # (shifting up also runs the anti-alias filter, native or not: rounding apart)
    assert diff_db(a, b) < TOLERANCE_DB


def song(n, rate=48000, seed=3):
    """Loud stereo with quiet stretches and a few hard peaks: the limiter's slow path,
    its release, and its fast path in between."""
    rng = np.random.default_rng(seed)
    t = np.arange(n) / rate
    m = 0.9 * np.sin(2 * np.pi * 55 * t) + 0.5 * rng.standard_normal(n)
    m *= np.where((t % 1.0) < 0.6, 1.0, 0.02)
    m[rng.integers(0, n, 30)] = 3.0
    return np.stack([m, -0.8 * m], 1).astype(F32)


@needs_dll
@pytest.mark.parametrize("rate", [48000, 44100, 8000, 2000])
@pytest.mark.parametrize("sizes", [[480], [7, 480, 2000, 1], [64], [4096, 33]])
@pytest.mark.parametrize("safety", [False, True])
def test_limiter_matches_python(switch, rate, sizes, safety):
    from soundboard.audio.sendfx import Limiter, SafetyLimiter
    x = song(rate * 3, rate)
    kind = SafetyLimiter if safety else Limiter

    def feed(lim):
        out, cuts, i, k = [], [], 0, 0
        while i < len(x):
            n = sizes[k % len(sizes)]
            out.append(lim.process(x[i:i + n].copy()))
            cuts.append((lim.env_db, lim.reduction_db))
            i, k = i + n, k + 1
        silent = lim.silence(480)
        return np.concatenate(out), np.array(cuts), silent

    (a, ca, sa), (b, cb, sb) = both(switch, lambda: kind(rate), feed)
    assert diff_db(a, b) < TOLERANCE_DB   # (the same to the bit unless numpy uses AVX-512)
    assert np.max(np.abs(ca - cb)) < 1e-6   # dB
    assert (sa is None) == (sb is None)
    assert np.max(np.abs(a)) <= 10 ** (-0.3 / 20)


@needs_dll
@pytest.mark.parametrize("channels", [1, 2])
@pytest.mark.parametrize("sizes", [[480], [7, 960, 64, 1]])
def test_voice_leveler_matches_python(switch, channels, sizes):
    from soundboard.audio.sendfx import VoiceLeveler
    rng = np.random.default_rng(5)
    n = 48000 * 6
    t = np.arange(n) / 48000
    # a quiet talker, a pause, a loud one, a shout, silence
    lvl = np.select([t < 1.5, t < 2.5, t < 4.5, t < 4.6], [0.03, 0.001, 0.4, 1.5], 0.0)
    v = (np.sin(2 * np.pi * 180 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t))
         + 0.05 * rng.standard_normal(n)) * lvl
    x = (v[:, None] * [1.0, 0.9][:channels]).astype(F32)

    def feed(lev):
        out, st, i, k = [], [], 0, 0
        while i < len(x):
            m = sizes[k % len(sizes)]
            out.append(lev.process(x[i:i + m]))
            st.append((lev.floor_db, lev.gain_db, lev.level_db or 0.0, lev.talking))
            i, k = i + m, k + 1
        return np.concatenate(out), st

    (a, sa), (b, sb) = both(switch, lambda: VoiceLeveler(48000), feed)
    # the same gains to the bit; the samples too where numpy's pow is the C library's
    # (its AVX-512 one rounds a little differently)
    assert sa == sb
    assert diff_db(a, b) < TOLERANCE_DB


@needs_dll
@pytest.mark.parametrize("fast", [1.003, 0.997, 1.0004])
def test_ring_drift_stretch_matches_python(switch, fast):
    """A writer whose clock runs off the reader's: every read stretches, across the
    ring's end and with the ring too short for the frame after the read."""
    from soundboard.audio.engineparts import Ring
    x = song(48000 * 4)

    def feed(r):
        out, w, acc = [], 0, 0.0
        for _ in range(300):
            acc += 480 * fast
            take = int(acc) - w
            r.write(x[w:w + take])
            w += take
            got = r.read(480)
            out.append(np.zeros((480, 2), F32) if got is None else got)
        return np.concatenate(out), r.ratio

    (a, ra), (b, rb) = both(switch, lambda: Ring(48000, track_drift=True), feed)
    assert ra == rb and ra != 1.0
# ------------------------------------------------------------------ Robot, Polish, Distortion

def voice(n, seed=3):
    """A talking-ish signal: a gliding buzz in syllables, an S of hiss, a loud shout,
    a near-silent pause (the noise floor) and a stretch of exact silence."""
    rng = np.random.default_rng(seed)
    t = np.arange(n) / 48000
    ph = np.cumsum(2 * np.pi * (120 + 50 * np.sin(2 * np.pi * 0.7 * t)) / 48000)
    v = 0.25 * (2 * ((ph / (2 * np.pi)) % 1) - 1) + 0.05 * np.sin(ph * 17)
    v = v * (np.sin(2 * np.pi * 2.5 * t) > -0.3) + 1e-3 * rng.standard_normal(n)
    v[n // 6:n // 6 + 2400] += 0.2 * rng.standard_normal(2400)     # an S
    v[n // 3:n // 3 + 2000] *= 6                                   # a shout: the limiter
    v[n // 2:n // 2 + 3000] = 0.0
    return v.astype(F32)


def preset_values(etype):
    from soundboard.voicefx.builtin.presets import PRESETS
    return [(name, fx[etype]) for name, fx in PRESETS.items() if etype in fx]


def turned(effect, x, sizes, knobs=None, light_at=None):
    """blocks(), with the knobs set to `knobs` halfway and light mode flipped at a block."""
    out, i, k = [], 0, 0
    while i < len(x):
        if knobs is not None and i >= len(x) // 2:
            effect.set_values(knobs)
            knobs = None
        if light_at is not None and k == light_at:
            effect.set_light(not effect.light)
        n = sizes[k % len(sizes)]
        out.append(effect.run(x[i:i + n].copy(), 48000))
        i += n
        k += 1
    return np.concatenate(out)


SIZES = [[480], [1], [2000, 7, 480, 1, 77]]


@needs_dll
@pytest.mark.parametrize("sizes", SIZES)
@pytest.mark.parametrize("name,values", preset_values("robot"))
def test_robot_is_bit_identical_to_its_numpy_version(switch, name, values, sizes):
    """The one C++ call against _wet_py (whose filters are C++ too): the same bits, follow
    my pitch, a knob moved and light mode flipped on the way."""
    from soundboard.voicefx.builtin import Robot
    x = voice(24000)
    moved = dict(values, freq=70, noise=0.6)

    def make(native):
        e = Robot(48000, values)
        if not native:
            e._wet_native = e._wet_py
        return e
    a = turned(make(True), x, sizes, moved, light_at=7)
    b = turned(make(False), x, sizes, moved, light_at=7)
    assert a.dtype == F32 and np.array_equal(a, b)


@needs_dll
@pytest.mark.parametrize("name,values", preset_values("robot"))
def test_robot_matches_python(switch, name, values):
    from soundboard.voicefx.builtin import Robot
    x = voice(24000)
    a, b = both(switch, lambda: Robot(48000, values), lambda e: turned(e, x, [480, 1, 300],
                                                                        light_at=9))
    # -90: the Python filter bank (float32 block matrices) drifts from the C++ one; the
    # C++ vocoder itself is bit-identical (above). Mecha's 45 Hz buzz sits in the lowest,
    # narrowest bands, where a last-bit difference grows the most, and how numpy rounds
    # there depends on the processor: -99.6 dB on one, -82.7 dB on another. Still far
    # under anything anyone can hear.
    assert diff_db(a, b) < (-70 if name == "Mecha" else -90)


@needs_dll
@pytest.mark.parametrize("sizes", SIZES)
@pytest.mark.parametrize("name,values", preset_values("polish"))
def test_polish_matches_python(switch, name, values, sizes):
    from soundboard.audio.reference.voicelegacy import Polish
    x = voice(24000)
    moved = {"deess": 1 - values["deess"], "warmth": 0.7, "ceiling": -6}
    a, b = both(switch, lambda: Polish(48000, values), lambda e: turned(e, x, sizes, moved))
    assert a.dtype == F32 and diff_db(a, b) < TOLERANCE_DB
    assert np.max(np.abs(a[:len(a) // 2])) <= F32(10 ** (values["ceiling"] / 20))   # it holds


@needs_dll
@pytest.mark.parametrize("sizes", SIZES)
@pytest.mark.parametrize("deess", [0.5, 1.0])
def test_deesser_is_bit_identical_to_its_numpy_version(switch, deess, sizes):
    from soundboard.audio.reference.voicelegacy import Polish
    x = voice(24000)

    def make(native):
        e = Polish(48000, {"deess": deess, "warmth": 0.3, "ceiling": -1})
        if not native:
            e._deess_native = e._deess_py
        return e
    a = turned(make(True), x, sizes, {"deess": 0.2, "warmth": 0, "ceiling": -3})
    b = turned(make(False), x, sizes, {"deess": 0.2, "warmth": 0, "ceiling": -3})
    assert np.array_equal(a, b)


@needs_dll
def test_ring_stretch_refuses_bad_reads():
    buf, last = np.zeros((100, 2), F32), np.zeros((1, 2), F32)
    for r, avail, m, n in ((100, 5, 3, 3), (0, 0, 3, 3), (0, 6, 3, 3), (0, 5, 0, 3),
                           (0, 5, 3, 0), (-1, 5, 3, 3)):
        with pytest.raises(ValueError):
            nativedsp.ring_cubic(buf, r, avail, last, m, n)
    assert nativedsp.ring_cubic(buf, 99, 5, last, 3, 4).shape == (4, 2)
@pytest.mark.parametrize("sizes", SIZES)
def test_limiter_is_its_numpy_version_to_rounding(switch, sizes):
    """Its moving average is summed in double (np.convolve: float32): within 1e-6."""
    from soundboard.audio.reference.voicelegacy import Polish
    x = voice(24000) * F32(3)

    def make(native):
        e = Polish(48000, {"deess": 0, "warmth": 0, "ceiling": -6})
        if not native:
            e._limit_native = e._limit_py
        return e
    a, b = turned(make(True), x, sizes), turned(make(False), x, sizes)
    assert np.max(np.abs(a - b)) < 1e-6
    assert np.max(np.abs(a)) <= F32(10 ** (-6 / 20))


@needs_dll
@pytest.mark.parametrize("sizes", SIZES)
@pytest.mark.parametrize("name,values", preset_values("distortion"))
def test_distortion_matches_python(switch, name, values, sizes):
    from soundboard.voicefx.builtin import Distortion
    x = voice(24000)
    moved = dict(values, drive=30, level=0.3)
    a, b = both(switch, lambda: Distortion(48000, values), lambda e: turned(e, x, sizes, moved))
    assert diff_db(a, b) < TOLERANCE_DB


@needs_dll
def test_fast_tanh_is_close_to_tanh():
    """ob_shaper's tanh (no oversampling filter: a one-tap one at factor 1)."""
    h = np.array([1, 0], F32)
    z = np.linspace(-12, 12, 200001).astype(F32)
    y = nativedsp.shaper(h, 1, np.zeros(1, F32), np.zeros(1, F32), z, 0, 1.0, 1.0, 1.0, 1.0)
    assert np.max(np.abs(y.astype(np.float64) - np.tanh(z.astype(np.float64)))) < 4e-7
    y = nativedsp.shaper(h, 1, np.zeros(1, F32), np.zeros(1, F32), np.array([np.nan], F32), 0,
                         1.0, 1.0, 1.0, 1.0)
    assert np.isnan(y[0])


@needs_dll
def test_the_voice_calls_refuse_bad_args():
    lib = nativedsp.HOLD
    x, y = np.zeros(8, F32), np.zeros(8, F32)
    xp, yp = x.ctypes.data, y.ctypes.data
    d2, f64 = np.zeros(2), np.zeros(64)
    t = np.zeros(17, F32)
    st = np.zeros(4 * 64, F32)
    ph = np.zeros(1)
    assert lib.ob_vocoder(xp, yp, 8, t.ctypes.data, 16, ph.ctypes.data, 0.1, 1.0, 0.2,
                          f64.ctypes.data, f64.ctypes.data, 33, 1, f64.ctypes.data, f64.ctypes.data,
                          st.ctypes.data) < 0          # too many bands
    ph[0] = np.nan
    assert lib.ob_vocoder(xp, yp, 8, t.ctypes.data, 16, ph.ctypes.data, 0.1, 1.0, 0.2,
                          f64.ctypes.data, f64.ctypes.data, 2, 1, f64.ctypes.data, f64.ctypes.data,
                          st.ctypes.data) < 0          # a broken phase
    h = np.ones(48, F32)
    assert lib.ob_shaper(h.ctypes.data, 48, 4, st.ctypes.data, st.ctypes.data, xp, yp, 8, 2,
                         1.0, 1.0, 1.0, 1.0) < 0       # no such bend
    assert lib.ob_deess(xp, xp, yp, 8, 0, 48000, d2.ctypes.data, d2.ctypes.data + 8, 1.0, 0.25,
                        1e-3, 0.005, 0.3, 1e-4, 0.03) < 0
    assert lib.ob_limiter(xp, yp, 8, 1, 0.9, 48000, 1e-5, 0.05, d2.ctypes.data, st.ctypes.data,
                          st.ctypes.data, st.ctypes.data, st.ctypes.data, 1000) < 0   # look 1
    assert lib.ob_limiter(xp, yp, 8, 72, 0.9, 48000, 1e-5, 0.05, d2.ctypes.data, st.ctypes.data,
                          st.ctypes.data, st.ctypes.data, st.ctypes.data, 100) < 0    # work short
    assert np.array_equal(y, np.zeros(8, F32))


# ------------------------------------------------------------------ Singing monk, animals

def _numpy_maths_is_the_c_librarys():
    """ob_buzz copies numpy's float64 sin / exp / log / power step for step: the same bits
    where numpy uses the C library's (its own SIMD versions can differ in the last bit)."""
    import math
    x = np.linspace(-30, 30, 4001)
    return (np.array_equal(np.sin(x), [math.sin(v) for v in x])
            and np.array_equal(np.exp(x), [math.exp(v) for v in x])
            and np.array_equal(np.log(np.abs(x) + 1), [math.log(abs(v) + 1) for v in x])
            and np.array_equal(10 ** (x / 7), [10 ** (v / 7) for v in x]))


def _same_or_rounding(a, b):
    if _numpy_maths_is_the_c_librarys():
        return np.array_equal(a, b)
    return diff_db(a, b) < -200


ANIMALS = ["cat", "dog", "cow", "pig", "duck", "goat", "sheep", "farm"]


def _critter(kind, values):
    from soundboard.voicefx import REGISTRY
    e = REGISTRY[kind](48000, values)
    e._recordings = lambda: None          # the made-up call (no recordings downloaded)
    return e


@needs_dll
@pytest.mark.parametrize("sizes", SIZES)
@pytest.mark.parametrize("name,values", preset_values("monk") + [("low, all words", {
    "note": -12, "follow": 1, "words": 1, "calls": 0.5, "mix": 0.6})])
def test_monk_is_bit_identical_to_its_numpy_version(switch, name, values, sizes):
    """The one C++ call against _sing_py (its harmonics, filter and pitch tracker in C++
    too), a knob moved on the way."""
    from soundboard.voicefx.builtin import Monk
    x = voice(24000) * F32(2)          # loud: the tops get rounded off too
    moved = dict(values, note=7, words=0.0, follow=0.2)
    calls = []

    def make(native):
        e = Monk(48000, values)
        if native:
            real = e._sing_native
            e._sing_native = lambda *a: calls.append(1) or real(*a)
        else:
            e._sing_native = e._sing_py
        return e
    a = turned(make(True), x, sizes, moved)
    b = turned(make(False), x, sizes, moved)
    assert calls and a.dtype == F32 and _same_or_rounding(a, b)


@needs_dll
@pytest.mark.parametrize("name,values", preset_values("monk"))
def test_monk_matches_python(switch, name, values):
    from soundboard.voicefx.builtin import Monk
    x = voice(24000)
    a, b = both(switch, lambda: Monk(48000, values), lambda e: turned(e, x, [480, 1, 300]))
    assert diff_db(a, b) < TOLERANCE_DB


@needs_dll
@pytest.mark.parametrize("sizes", SIZES)
@pytest.mark.parametrize("kind", ANIMALS)
def test_animal_call_is_bit_identical_to_its_numpy_version(switch, kind, sizes):
    x = voice(24000)
    values = dict(preset_values(kind)[0][1]) if preset_values(kind) else {}
    moved = dict(values, note=-9, follow=1.0, calls=0.6)
    calls = []

    def make(native):
        e = _critter(kind, values)
        e.rng = np.random.default_rng(5)      # the same breath noise
        if native:
            real = e._buzz_native
            e._buzz_native = lambda *a: calls.append(1) or real(*a)
        else:
            e._buzz_native = e._buzz_py
        return e
    a = turned(make(True), x, sizes, moved)
    b = turned(make(False), x, sizes, moved)
    assert calls and a.dtype == F32 and _same_or_rounding(a, b)


@needs_dll
@pytest.mark.parametrize("kind", ANIMALS)
def test_animal_call_matches_python(switch, kind):
    x = voice(24000)

    def make():
        e = _critter(kind, {})
        e.rng = np.random.default_rng(5)
        return e
    a, b = both(switch, make, lambda e: turned(e, x, [480, 1, 300]))
    assert diff_db(a, b) < TOLERANCE_DB


@needs_dll
def test_harmonics_side_by_side_are_the_one_at_a_time_sums():
    """ob_harmonics does 8 samples side by side: each the same sum as alone, in any block
    size (the leftover samples one at a time)."""
    rng = np.random.default_rng(8)
    for n in (1, 7, 8, 9, 23, 480):
        ph = np.cumsum(rng.uniform(0, 0.2, n)) + 3.0
        old, amps = rng.standard_normal(30), rng.standard_normal(30)
        whole = nativedsp.harmonics(ph, old, amps)
        ramp = np.arange(n) * (1.0 / n)
        for i in (0, n // 2, n - 1):
            at = old + (amps - old) * ramp[i]
            assert nativedsp.harmonics(ph[i:i + 1], at, at)[0] == whole[i]


@needs_dll
def test_buzz_refuses_bad_args():
    lib = nativedsp.HOLD
    p = np.array([130.0, 140.0, 0.025, 4.7, 0.015, 0.1, 0.2, 3.0])
    st = np.zeros(3)
    amps = np.zeros(8)
    table = np.zeros((3, 9))
    hz = np.log(np.geomspace(60, 9000, 9))
    work = np.zeros((2, 16))
    w, g = work.ctypes.data, work.ctypes.data + 16 * 8

    def call(n=16, kind=1, p=p, count=8, rows=3, cols=9):
        return lib.ob_buzz(n, 48000, kind, p.ctypes.data, st.ctypes.data, count, None,
                           amps.ctypes.data, table.ctypes.data, rows, cols, hz.ctypes.data, w, g,
                           None, 0.0, 2.0, None)
    assert call() == 0
    assert call(count=0) < 0 and call(count=5000) < 0 and call(rows=1) < 0
    assert call(cols=8) < 0                              # not (Hz, width, gain) rows
    assert call(kind=2) < 0 and call(n=0) < 0
    bad = p.copy()
    bad[0] = np.nan
    assert call(p=bad) < 0
    bad = p.copy()
    bad[2] = 0.0
    assert call(kind=0, p=bad) < 0                       # Monk with no glide time


@pytest.mark.parametrize("native", [False, pytest.param(True, marks=needs_dll)])
@pytest.mark.parametrize("tones", [
    ((-0.03103, 5695.31564, 4.7261), (0.14823, 5366.82405, 5.24186),
     (0.45964, 1012.1698, 1.19156)),
    ((0.68349, 1019.01949, 3.62316), (0.19632, 4502.07043, 3.37356),
     (0.01431, 4443.88015, 3.59635)),
    ((0.02552, 4298.41224, 2.00721), (0.12172, 1004.00321, 3.98799),
     (0.03153, 5412.12116, 2.39956)),
])
def test_pitch_tracker_never_gives_a_pitch_below_zero(switch, native, tones):
    """A squeal just over HI_HZ: its first candidate isn't a dip, and the parabola through
    it pointed to a lag below 0. The C++ answer read as a refused call, and Talkbox or
    Autotune went off for the rest of the call."""
    switch(native)
    tr = _PitchTracker(48000)
    t = np.arange(tr.window // tr.dec) / 12000
    x = sum(a * np.sin(2 * np.pi * hz * t + ph) for a, hz, ph in tones)
    f0 = tr.measure(np.repeat(x, tr.dec).astype(F32))
    assert 0 <= f0 <= 1.2 * tr.HI_HZ
