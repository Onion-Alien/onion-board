import math

import numpy as np
import pytest

from soundboard.audio import dsp
from soundboard.audio.reference import filters as ref


def _direct_sos(sos, x):
    """Textbook per-sample DF2T, float64: the reference the block engine must equal."""
    y = np.asarray(x, np.float64).copy()
    for b0, b1, b2, a0, a1, a2 in np.asarray(sos, np.float64):
        b0, b1, b2, a1, a2 = b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0
        z1 = z2 = 0.0
        out = np.empty_like(y)
        for n, v in enumerate(y):
            o = b0 * v + z1
            z1 = b1 * v - a1 * o + z2
            z2 = b2 * v - a2 * o
            out[n] = o
        y = out
    return y


def _gain_db(sos, hz, rate):
    return 20 * np.log10(np.abs(dsp.sos_response(sos, np.atleast_1d(hz), rate)))


@pytest.mark.parametrize("n", [0, 1, 7, 60, 64, 65, 480, 1000])
def test_sosfilt_equals_the_per_sample_recursion(n):
    rng = np.random.default_rng(n)
    sos = np.vstack([dsp.butter(4, 0.02), dsp.matched_biquad("peak", 3000, 6, 48000, 1.1)])
    x = rng.standard_normal(n)
    assert np.allclose(dsp.sosfilt(sos, x), _direct_sos(sos, x), atol=1e-10)


def test_blocks_of_any_size_join_without_a_seam():
    rng = np.random.default_rng(3)
    sos = dsp.butter(8, 0.01)
    x = rng.standard_normal((3000, 2))
    whole = dsp.sosfilt(sos, x, axis=0)
    zi = np.zeros((len(sos), 2, 2))
    parts, i = [], 0
    for size in (1, 5, 64, 479, 480, 481, 1490):
        y, zi = dsp.sosfilt(sos, x[i:i + size], axis=0, zi=zi)
        parts.append(y)
        i += size
    assert i == len(x)
    assert np.allclose(np.concatenate(parts), whole, atol=1e-10)


def test_zi_layout_and_dtypes_follow_scipy():
    sos = dsp.butter(2, 0.1).astype(np.float32)          # 1 section
    x = np.ones((50, 3), np.float32)
    y, zf = dsp.sosfilt(sos, x, axis=0, zi=np.zeros((1, 2, 3), np.float32))
    assert y.dtype == np.float32 and zf.dtype == np.float32 and zf.shape == (1, 2, 3)
    y, zf = dsp.sosfilt(sos, x.T, zi=np.zeros((1, 3, 2), np.float32))   # time last
    assert zf.shape == (1, 3, 2)
    assert dsp.sosfilt(sos.astype(np.float64), x, axis=0).dtype == np.float64
    with pytest.raises(ValueError):
        dsp.sosfilt(sos, x, axis=0, zi=np.zeros((1, 3, 2)))
    y, zf = dsp.lfilter([0.5], [1, -0.5], np.ones(10), zi=np.zeros(1))
    assert zf.shape == (1,)
    y, zf = dsp.lfilter([1, 2, 1], [1, -0.5, 0.1], np.ones((10, 4)), axis=0,
                        zi=np.zeros((2, 4)))
    assert zf.shape == (2, 4)


def test_lfilter_one_pole_matches_its_closed_form():
    a = 0.9
    y = dsp.lfilter([1 - a], [1, -a], np.ones(200))
    assert np.allclose(y, 1 - a ** np.arange(1, 201))


def test_float32_is_more_accurate_than_it_needs_to_be():
    """The state stays float64 inside: a 60 Hz shelf in float32 over a second of
    audio, block by block, stays within 1e-5 of the float64 result."""
    rng = np.random.default_rng(1)
    x = (rng.standard_normal((48000, 2)) * 0.3).astype(np.float32)
    sos = np.array([dsp.matched_biquad("lowshelf", 60, 6, 48000),
                    dsp.matched_biquad("peak", 150, 4, 48000, 1.1)], np.float32)
    ref = dsp.sosfilt(sos.astype(np.float64), x.astype(np.float64), axis=0)
    zi = np.zeros((2, 2, 2), np.float32)
    out = []
    for i in range(0, len(x), 480):
        y, zi = dsp.sosfilt(sos, x[i:i + 480], axis=0, zi=zi)
        out.append(y)
    assert np.max(np.abs(np.concatenate(out) - ref)) < 1e-5


@pytest.mark.parametrize("btype,wn", [("low", 1000), ("high", 100), ("band", (300, 3000))])
@pytest.mark.parametrize("order", [1, 2, 3, 4, 8, 13])
def test_butter_is_butterworth(btype, wn, order):
    rate = 48000
    sos = dsp.butter(order, wn, btype, fs=rate)
    for row in sos:
        assert np.all(np.abs(np.roots(row[3:])) < 1)
    edges = np.atleast_1d(wn)
    assert np.allclose(_gain_db(sos, edges, rate), -3.0103, atol=0.01)   # -3 dB edges
    if btype == "low":
        assert abs(_gain_db(sos, 0.0, rate)[0]) < 1e-6
        assert _gain_db(sos, 8000, rate)[0] < -15 * order
    elif btype == "high":
        assert abs(_gain_db(sos, 24000, rate)[0]) < 1e-6
        assert _gain_db(sos, 25, rate)[0] < -11 * order
    else:
        assert abs(_gain_db(sos, math.sqrt(300 * 3000), rate)[0]) < 0.5


def test_butter_matches_scipy_when_it_is_installed():
    signal = pytest.importorskip("scipy.signal")
    f = np.linspace(1, 23999, 300)
    for args in [(4, 0.05, "low"), (13, 0.004, "high"), (2, (0.01, 0.03), "band"),
                 (3, (0.2, 0.6), "band"), (8, 0.5, "low")]:
        ours = dsp.sos_response(dsp.butter(*args), f, 48000)
        theirs = dsp.sos_response(signal.butter(*args, output="sos"), f, 48000)
        assert np.allclose(np.abs(ours), np.abs(theirs), atol=1e-9)


def test_sosfilt_matches_scipy_when_it_is_installed():
    signal = pytest.importorskip("scipy.signal")
    rng = np.random.default_rng(0)
    sos = signal.butter(6, (0.01, 0.2), "band", output="sos")
    x = rng.standard_normal((2, 5000))
    zi = rng.standard_normal((len(sos), 2, 2))
    y1, z1 = signal.sosfilt(sos, x, zi=zi)
    y2, z2 = dsp.sosfilt(sos, x, zi=zi)
    assert np.allclose(y1, y2, atol=1e-10) and np.allclose(z1, z2, atol=1e-10)


@pytest.mark.parametrize("kind", ["peak", "lowshelf", "highshelf"])
def test_matched_bands_are_stable_and_minimum_phase_everywhere(kind):
    for rate in (22050, 44100, 48000, 96000):
        for f0 in (20, 60, 160, 1000, 2500, 6000, 12000, 20000):
            for g in (-24, -12, -0.5, 0, 0.5, 12, 24):
                for q in (0.5, 0.707, 1.1, 3):
                    row = dsp.matched_biquad(kind, f0, g, rate, q)
                    assert np.all(np.isfinite(row))
                    assert np.all(np.abs(np.roots(row[3:])) < 1), (f0, g, rate, q)
                    assert np.all(np.abs(np.roots(row[:3])) <= 1 + 1e-9), (f0, g, rate, q)


def test_a_matched_band_at_zero_gain_is_a_wire():
    row = dsp.matched_biquad("peak", 1000, 0, 48000, 1.1)
    f = np.geomspace(20, 23000, 50)
    assert np.max(np.abs(_gain_db(row[None], f, 48000))) < 1e-6


def test_running_min_matches_brute_force():
    rng = np.random.default_rng(5)
    x = rng.standard_normal(1000)
    for w in (1, 2, 3, 10, 64, 999, 1000):
        brute = np.lib.stride_tricks.sliding_window_view(x, w).min(axis=1)
        assert np.array_equal(dsp.running_min(x, w), brute)
    assert np.array_equal(dsp.running_min(np.array([3, 1, 2], np.int16), 2), [1, 1])


def test_smooth_sos_starts_directly_then_crossfades_changes():
    x = np.ones((2000, 1), np.float32)
    f = dsp.SmoothSos(fade=500)
    half = np.array([[0.5, 0, 0, 1, 0, 0]], np.float32)       # a plain gain of 0.5
    y = f.run(x, half)
    assert np.allclose(y, 0.5)                                 # first block: no fade
    y = f.run(x, None)                                         # off: fade to dry
    assert y[0, 0] < 0.51 and np.allclose(y[500:], 1.0)
    assert np.all(np.diff(y[:500, 0]) >= 0)
    assert f.idle and f.run(x, None) is x                      # then straight through


def test_smooth_sos_fades_across_blocks_and_queues_a_change_made_mid_fade():
    f = dsp.SmoothSos(fade=500)
    gain = [np.array([[g, 0, 0, 1, 0, 0]], np.float32) for g in (0.5, 0.25)]
    one = np.ones((50, 1), np.float32)
    f.run(one, gain[0])
    ys = [f.run(one, None) for _ in range(5)]                  # fading to dry...
    assert f.fading
    ys += [f.run(one, gain[1]) for _ in range(5)]              # ...a new design waits
    y = np.concatenate(ys)[:, 0]
    assert np.all(np.diff(y[:500]) >= 0) and np.isclose(y[499], 1.0)   # one smooth fade
    assert not f.fading or f.sos is gain[1]
    y = np.concatenate([f.run(one, gain[1]) for _ in range(11)])[:, 0]
    assert np.all(np.diff(y) <= 1e-7) and np.isclose(y[-1], 0.25)     # then the next


def test_a_filter_bank_equals_one_sosfilt_per_filter_block_by_block():
    rng = np.random.default_rng(9)
    edges = np.geomspace(120, 7500, 9)
    bank = np.stack([dsp.butter(2, (edges[i], edges[i + 1]), "band", fs=48000)
                     for i in range(8)])
    x = rng.standard_normal((2, 2000))
    want = np.stack([dsp.sosfilt(sos, x) for sos in bank])
    state, got = None, []
    for i in range(0, 2000, 480):
        y, state = dsp.sosfilt_bank(bank, x[:, i:i + 480], state)
        got.append(y)
    assert np.allclose(np.concatenate(got, axis=-1), want, atol=1e-10)


def test_a_plan_shared_by_two_audio_threads_stays_right():
    """(The numpy reference plan.) Two audio threads running the same plan: both
    building a square at once used to leave [P, P², P², …] for good. The block
    matrices (scan) are built on first use the same way: whoever builds them, every
    thread gets the same ones."""
    import sys
    import threading
    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)   # switch threads as often as possible
    try:
        for k in range(100):
            p = ref._Plan([ref._sections_ss(dsp.butter(8, 0.01 + k * 1e-6))],
                          np.dtype(np.float64))
            go = threading.Barrier(4)
            got = []
            threads = [threading.Thread(target=lambda go=go, p=p, got=got: (
                go.wait(), p.square(64, 5), got.append(p.scan(60, 8))))
                for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            sq = p._squares[64]
            assert len(sq) == 6
            assert np.allclose(sq[2], sq[1] @ sq[1])
            fresh = ref._Plan([ref._sections_ss(dsp.butter(8, 0.01 + k * 1e-6))],
                              np.dtype(np.float64)).scan(60, 8)
            assert len(got) == 4
            for mats in got:
                assert all(np.array_equal(a, b) for a, b in zip(mats, fresh))
    finally:
        sys.setswitchinterval(old)


def test_long_signals_take_the_prefix_scan_and_blocks_the_one_product_path():
    """Both paths must agree exactly: a song baked in one go, then played back in
    10 ms blocks, is the same filter."""
    rng = np.random.default_rng(5)
    sos = np.vstack([dsp.butter(4, (0.01, 0.2), "band"), dsp.butter(2, 0.4)])
    x = rng.standard_normal((2, 64 * 40 + 17))   # past SCAN_MAX chunks: the scan path
    whole = dsp.sosfilt(sos, x)
    zi = np.zeros((len(sos), 2, 2))
    parts = []
    for i in range(0, x.shape[1], 480):          # under it: the one-product path
        y, zi = dsp.sosfilt(sos, x[:, i:i + 480], zi=zi)
        parts.append(y)
    assert np.allclose(np.concatenate(parts, axis=1), whole, atol=1e-10)


def test_blocks_with_a_remainder_chunk_match_the_recursion():
    """500 samples at L = 64 is 7 chunks of 63 and 59 left over: the remainder path."""
    rng = np.random.default_rng(3)
    sos = dsp.butter(4, (0.02, 0.3), "band")
    x = rng.standard_normal((3, 500))
    zi = np.zeros((len(sos), 3, 2))
    y, zf = dsp.sosfilt(sos, x, zi=zi)
    assert np.allclose(y, np.stack([_direct_sos(sos, row) for row in x]), atol=1e-10)
    y2, zf2 = dsp.sosfilt(sos, x[:, :250], zi=zi)
    y3, zf3 = dsp.sosfilt(sos, x[:, 250:], zi=zf2)
    assert np.allclose(np.concatenate([y2, y3], axis=1), y, atol=1e-10)
    assert np.allclose(zf3, zf, atol=1e-10)


def test_smooth_sos_without_memory_starts_again():
    """Two streams' blocks overlapping left it with no memory: every later block raised
    "too many values to unpack", and Clean mic went off for the rest of the call."""
    from soundboard.audio.dsp import SmoothSos, butter
    f, sos = SmoothSos(), butter(2, 80, btype="high", fs=48000)
    x = np.random.default_rng(1).standard_normal(480).astype(np.float32)
    f.run(x, sos)
    f.zi = None
    y = f.run(x, sos)
    assert y.shape == x.shape and np.isfinite(y).all()
    assert f.run(x, sos).shape == x.shape


@pytest.fixture
def numpy_plans(monkeypatch):
    """A callable: run what follows through the numpy reference plans (the filters as they
    ran before the C++ took them over), or back through the C++ ones."""
    real = dsp._plan

    def use(numpy: bool):
        monkeypatch.setattr(dsp, "_plan", ref.plan if numpy else real)
        dsp._plans.clear()
    yield use
    dsp._plans.clear()


@pytest.mark.parametrize("dt", [np.float32, np.float64])
def test_the_cpp_filters_match_the_numpy_ones_they_replaced(numpy_plans, dt):
    """sosfilt, lfilter, sosfilt_bank, SosRun and SmoothSos (fades included) in C++ against
    the numpy plans they replaced, block by block and in one go: the same output (and the
    same state handed back) to far under hearing. Where they differ, the C++ is the one
    that's right: it runs the textbook recursion in double, while numpy's block matrices
    round (up to ~1e-4 in float32 with a 60 Hz shelf in the cascade, about -80 dB)."""
    rng = np.random.default_rng(11)
    x = (0.3 * rng.standard_normal((2, 6000))).astype(dt)
    sos = np.vstack([dsp.butter(4, (90, 6000), "band", fs=48000),
                     dsp.matched_biquad("lowshelf", 60, 9.0, 48000)[None]]).astype(dt)
    b, a = np.array([0.2, 0.3, 0.1], dt), np.array([1.0, -0.6, 0.15], dt)
    edges = np.geomspace(120, 7500, 5)
    bank = np.stack([dsp.butter(2, (edges[i], edges[i + 1]), "band", fs=48000)
                     for i in range(4)]).astype(dt)
    designs = {0: sos, 3: sos[:2], 5: None, 7: sos}

    def run_all():
        out = [dsp.sosfilt(sos, x), dsp.lfilter(b, a, x, axis=1)]
        zi, state, parts, bparts = np.zeros((len(sos), 2, 2), dt), None, [], []
        for i in range(0, x.shape[1], 480):
            y, zi = dsp.sosfilt(sos, x[:, i:i + 480], zi=zi)
            parts.append(y)
            yb, state = dsp.sosfilt_bank(bank, x[:, i:i + 480], state)
            bparts.append(yb)
        out += [np.concatenate(parts, axis=1), zi, np.concatenate(bparts, axis=-1), state]
        r = dsp.SosRun(sos)
        out.append(np.concatenate([r.run(x[:, i:i + 999].T) for i in range(0, 6000, 999)]))
        f, smooth, d = dsp.SmoothSos(fade=700), [], None
        for k, i in enumerate(range(0, 6000, 400)):
            d = designs.get(k, d)
            smooth.append(f.run(x[:, i:i + 400].T, d))
        out += [np.concatenate(smooth), f.zi]
        return out

    numpy_plans(False)
    got = run_all()
    numpy_plans(True)
    want = run_all()
    truth = np.stack([_direct_sos(sos.astype(np.float64), row) for row in x.astype(np.float64)])
    assert np.max(np.abs(got[0] - truth)) < (1e-7 if dt == np.float32 else 1e-12)
    assert np.max(np.abs(got[0] - truth)) <= np.max(np.abs(want[0] - truth))
    tol = 3e-4 if dt == np.float32 else 1e-8
    for g, w in zip(got, want):
        assert g.dtype == w.dtype and g.shape == w.shape
        assert np.max(np.abs(np.asarray(g, np.float64) - w)) < tol


def test_running_min_and_hermite_match_the_numpy_ones_to_the_bit():
    """The C++ running_min and hermite against the numpy they replaced: the same bits,
    NaN and -0 included, in every dtype mix and broadcast the callers use."""
    rng = np.random.default_rng(3)
    for dt in (np.float32, np.float64, np.int16):
        for n in (1, 2, 7, 64, 1001):
            for w in sorted(v for v in {1, 2, 3, n // 2 or 1, n} if v <= n):
                x = (rng.standard_normal(n) * 1000).astype(dt)
                if dt != np.int16 and n > 5:
                    x[3], x[4] = np.nan, -0.0
                got, want = dsp.running_min(x, w), ref.running_min(x, w)
                assert got.dtype == want.dtype and got.tobytes() == want.tobytes()
    for pt in (np.float32, np.float64):
        for ft in (np.float32, np.float64):
            for shp, fs in (((500,), (500,)), ((500, 2), (500, 1)), ((), ())):
                ps = [rng.standard_normal(shp).astype(pt) if shp else pt(rng.standard_normal())
                      for _ in range(4)]
                f = rng.random(fs).astype(ft) if fs else ft(rng.random())
                got, want = np.asarray(dsp.hermite(*ps, f)), np.asarray(ref.hermite(*ps, f))
                assert got.dtype == want.dtype and got.tobytes() == want.tobytes()


def test_without_the_dll_the_filters_say_so(monkeypatch):
    """No numpy stand-in any more: a missing DLL is an error that says what to do."""
    from soundboard.audio import nativedsp
    monkeypatch.setattr(nativedsp, "LIB", None)
    monkeypatch.setattr(nativedsp, "HOLD", None)
    dsp._plans.clear()
    with pytest.raises(nativedsp.Missing, match="build_dsp.py"):
        dsp.sosfilt(dsp.butter(2, 0.1), np.ones(10))
    with pytest.raises(nativedsp.Missing):
        dsp.running_min(np.ones(10), 3)
    dsp._plans.clear()
