"""The send stages and the live effects the app runs in C++ (sendfx: obdsp.cpp's limiter,
mono and voice leveller; nativefx: obengine.cpp's LiveFx and ducker) against the Python
they replaced (soundboard.audio.reference.mixlegacy): the same sound, block by block,
whatever the knobs and block sizes."""
import numpy as np
import pytest

from soundboard.audio import livefx, nativedsp, nativeengine, nativefx, recorder, sendfx
from soundboard.audio.reference import mixlegacy

F32 = np.float32
TOLERANCE_DB = -100.0   # float rounding, far under anything anyone can hear

needs_dsp = pytest.mark.skipif(nativedsp.LIB is None, reason="obdsp isn't built here")
needs_engine = pytest.mark.skipif(nativeengine.get() is None,
                                  reason="the native engine isn't built here")


def diff_db(a, b):
    worst = float(np.max(np.abs(np.asarray(a, np.float64) - np.asarray(b, np.float64)), initial=0))
    return 20 * np.log10(max(worst, 1e-30))


def signal(n, seed=1):
    rng = np.random.default_rng(seed)
    t = np.arange(n) / 48000
    m = 0.3 * np.sin(2 * np.pi * 220 * t) + 0.1 * rng.standard_normal(n)
    m[n // 3:n // 2] = 0.0   # silence in the middle: tails ring out
    return np.stack([m, np.roll(m, 37) * 0.7], 1).astype(F32)


def song(n, rate=48000, seed=3):
    """Loud stereo with quiet stretches and a few hard peaks: the limiter's cuts, its
    release, and gain 1 in between."""
    rng = np.random.default_rng(seed)
    t = np.arange(n) / rate
    m = 0.9 * np.sin(2 * np.pi * 55 * t) + 0.5 * rng.standard_normal(n)
    m *= np.where((t % 1.0) < 0.6, 1.0, 0.02)
    m[rng.integers(0, n, 30)] = 3.0
    return np.stack([m, -0.8 * m], 1).astype(F32)


def in_blocks(run, x, sizes):
    out, i, k = [], 0, 0
    while i < len(x):
        n = sizes[k % len(sizes)]
        out.append(np.array(run(x[i:i + n].copy(), k)))
        i, k = i + n, k + 1
    return np.concatenate(out)


# ---------------------------------------------------------------- the live effects

@needs_engine
@pytest.mark.parametrize("fx", [{"reverb": 0.55},
                                {"bass": 6, "reverb": 0.5, "echo": 0.4, "crunch": 0.3},
                                {"muffle": 0.8, "reverb": 0.3, "bass": 4},
                                {"treble": -6, "crunch": 1.0, "volume": 250.0},
                                {"echo": 1.0, "volume": 40.0}])
@pytest.mark.parametrize("sizes", [[480], [64], [512, 7, 2000, 1], [4096]])
def test_live_effects_match_python(fx, sizes):
    """Stereo, with silence (the resting path), a Stop all (the flush), the knobs moved
    and going back to 0 (the fade-out)."""
    x = signal(96000)
    x[60000:] = 0.0
    moved = {k: v * 0.5 for k, v in fx.items()}

    def feed(f):
        def run(b, k):
            if k == 40:
                f.flush()
            knobs = fx if k < 60 else (moved if k < 120 else {})
            return f.process(b, knobs)
        return in_blocks(run, x, sizes)

    a = feed(nativefx.LiveFx(48000))
    b = feed(mixlegacy.LiveFx(48000))
    assert a.shape == x.shape and a.dtype == F32
    assert diff_db(a, b) < TOLERANCE_DB


@needs_engine
def test_live_effects_start_at_a_sounds_own_volume_like_python():
    x = signal(9600)
    fx = {"volume": 180.0, "bass": 3.0}
    nat = livefx.LiveFx(48000, fx)   # (the app's name for nativefx.LiveFx)
    a = in_blocks(lambda b, k: nat.process(b, fx), x, [480])
    py = mixlegacy.LiveFx(48000, fx)
    b = in_blocks(lambda b, k: py.process(b, fx), x, [480])
    assert diff_db(a, b) < TOLERANCE_DB


@needs_engine
def test_live_effects_rest_and_go_idle_like_python():
    fx = {"reverb": 0.6, "echo": 0.3}
    x = np.concatenate([signal(9600), np.zeros((48000 * 12, 2), F32)])
    nat, py = nativefx.LiveFx(48000), mixlegacy.LiveFx(48000)
    for i in range(0, len(x), 480):
        a, b = nat.process(x[i:i + 480], fx), py.process(x[i:i + 480], fx)
        assert nat.resting(fx) == py.resting(fx)
        assert diff_db(a, b) < TOLERANCE_DB
    assert nat.resting(fx) and not nat.resting({"reverb": 0.7})
    zeros = np.zeros((480, 2), F32)
    for _ in range(10):
        nat.process(zeros, {})
        py.process(zeros, {})
        assert nat.idle == py.idle
    assert nat.idle


@needs_engine
def test_live_effects_refuse_another_rate_and_mono():
    with pytest.raises(ValueError):
        nativefx.LiveFx(44100)
    with pytest.raises(ValueError):
        nativefx.LiveFx(48000).process(np.zeros((10, 1), F32), {})


@needs_engine
def test_the_native_calls_refuse_bad_arguments():
    lib = nativefx.lib()
    assert lib.ob_fx_new(None, None, None, 1.0) is None
    s = nativeengine.FxSet()
    x = np.zeros((4, 2), F32)
    assert lib.ob_fx_run(None, None, x.ctypes.data, x.ctypes.data, 4, 1) == -1
    st = np.zeros(5)
    assert lib.ob_duck(st.ctypes.data, None, 5, 4, 48000, -6.0, 1, None) == -1   # (m, no mic)
    assert lib.ob_duck(st.ctypes.data, None, 0, 4, 0, -6.0, 1, x.ctypes.data) == -1   # rate 0
    assert s.on == 0


# ---------------------------------------------------------------- the send stages

@needs_dsp
@pytest.mark.parametrize("rate", [48000, 44100, 8000])
@pytest.mark.parametrize("sizes", [[480], [7, 480, 2000, 1], [64], [4096, 33], [48000]])
@pytest.mark.parametrize("kind", ["send", "safety", "import"])
def test_limiter_matches_python(rate, sizes, kind):
    x = song(rate * 3, rate)
    if kind == "send":
        nat, py = sendfx.Limiter(rate), mixlegacy.Limiter(rate)
    elif kind == "safety":
        nat, py = sendfx.SafetyLimiter(rate), mixlegacy.SafetyLimiter(rate)
    else:   # what decoding and levels keep a sound under full scale with
        nat, py = sendfx.Limiter(rate, ceiling_db=-0.05), mixlegacy.Limiter(rate, ceiling_db=-0.05)

    def feed(lim, cuts):
        def run(b, k):
            y = lim.process(b)
            cuts.append((lim.env_db, lim.reduction_db))
            return y
        return in_blocks(run, x, sizes)

    ca, cb = [], []
    a, b = feed(nat, ca), feed(py, cb)
    assert a.dtype == F32 and a.shape == x.shape
    assert diff_db(a, b) < TOLERANCE_DB   # (the same to the bit unless numpy uses AVX-512)
    assert np.max(np.abs(np.array(ca) - np.array(cb))) < 1e-6   # dB
    assert np.max(np.abs(a)) <= nat.ceiling


@needs_dsp
def test_limiter_silence_is_free_once_rested_and_the_same_as_python():
    lim, py = sendfx.Limiter(48000), mixlegacy.Limiter(48000)
    x = song(48000)
    assert diff_db(lim.process(x), py.process(x)) < TOLERANCE_DB
    outs = []
    for _ in range(400):
        a, b = lim.silence(480), py.silence(480)
        if a is None:
            break
        assert b is not None and diff_db(a, b) < TOLERANCE_DB
        outs.append(a)
    assert lim.silence(480) is None and outs       # rested: nothing to run
    assert not np.concatenate(outs)[-lim.la:].any()
    y = lim.process(x[:480])                        # sound again: straight back
    assert diff_db(y, py.process(x[:480])) < TOLERANCE_DB


@needs_dsp
@pytest.mark.parametrize("sizes", [[480], [64], [2000, 1], [4096]])
def test_smart_mono_matches_python(sizes):
    m = signal(48000)[:, 0]
    side = np.roll(signal(48000, seed=2)[:, 0], 11)
    # in phase, then a band out of phase (it flips), then back
    x = np.stack([m, m], 1).astype(F32)
    x[16000:32000, 1] = -m[16000:32000]
    x[32000:, 1] = side[32000:]
    nat, py = sendfx.SmartMono(48000), mixlegacy.SmartMono(48000)
    a = in_blocks(lambda b, k: nat.process(b), x, sizes)
    b = in_blocks(lambda b, k: py.process(b), x, sizes)
    assert a.dtype == F32 and a.shape == x.shape
    assert diff_db(a, b) < TOLERANCE_DB


@needs_dsp
@pytest.mark.parametrize("channels", [1, 2])
@pytest.mark.parametrize("sizes", [[480], [7, 960, 64, 1]])
def test_voice_leveler_matches_python(channels, sizes):
    rng = np.random.default_rng(5)
    n = 48000 * 6
    t = np.arange(n) / 48000
    # a quiet talker, a pause, a loud one, a shout, silence
    lvl = np.select([t < 1.5, t < 2.5, t < 4.5, t < 4.6], [0.03, 0.001, 0.4, 1.5], 0.0)
    v = (np.sin(2 * np.pi * 180 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t))
         + 0.05 * rng.standard_normal(n)) * lvl
    x = (v[:, None] * [1.0, 0.9][:channels]).astype(F32)

    def feed(lev, st):
        def run(b, k):
            y = lev.process(b)
            st.append((lev.floor_db, lev.gain_db, lev.level_db or 0.0, lev.talking))
            return y
        return in_blocks(run, x, sizes)

    sa, sb = [], []
    a = feed(sendfx.VoiceLeveler(48000), sa)
    b = feed(mixlegacy.VoiceLeveler(48000), sb)
    # the same gains (to rounding); the samples too
    assert np.max(np.abs(np.array(sa, float) - np.array(sb, float))) < 1e-9
    assert diff_db(a, b) < TOLERANCE_DB


def talk(n, rate=48000, seed=4):
    """Room hiss, then talking on and off, then a long quiet stretch."""
    rng = np.random.default_rng(seed)
    t = np.arange(n) / rate
    on = ((t > 1.0) & (t % 1.5 < 0.8) & (t < n / rate - 2.0)).astype(float)
    v = 0.002 * rng.standard_normal(n) + on * 0.3 * np.sin(2 * np.pi * 160 * t)
    return np.stack([v, v * 0.9], 1).astype(F32)


@needs_engine
@pytest.mark.parametrize("rate", [48000, 44100])
@pytest.mark.parametrize("depth", [-6.0, -20.0, 0.0])
@pytest.mark.parametrize("sizes", [[480], [1024], [7, 960, 64]])
def test_ducker_matches_python(rate, depth, sizes):
    mic = talk(rate * 7, rate)
    nat, py = sendfx.Ducker(rate), mixlegacy.Ducker(rate)
    i, k = 0, 0
    while i < len(mic):
        n = sizes[k % len(sizes)]
        m = None if k % 11 == 5 else mic[i:i + n]   # (now and then no mic block)
        ramp = k % 13 != 7
        a = nat.process(m, n, depth, ramp=ramp)
        b = py.process(m, n, depth, ramp=ramp)
        assert type(a) is type(b)
        if isinstance(a, np.ndarray):
            assert a.shape == b.shape and a.dtype == F32
            assert diff_db(a, b) < TOLERANCE_DB
        else:
            assert a == b == 1.0
        assert nat.talking == py.talking
        assert abs(nat.gain_db - py.gain_db) < 1e-9 and abs(nat.floor_db - py.floor_db) < 1e-9
        i, k = i + n, k + 1


@needs_engine
def test_a_recording_of_your_voice_over_a_sound_mixes_like_python(monkeypatch):
    """BothTake's mix: the sound lowered by the C++ ducker while you talk."""
    voice = talk(48000 * 6)
    sound = song(48000 * 7) * F32(0.2)
    got = recorder.mix_voice(voice, sound, -12.0)
    monkeypatch.setattr(recorder, "Ducker", mixlegacy.Ducker)
    want = recorder.mix_voice(voice, sound, -12.0)
    assert got.shape == (len(sound), 2)
    assert diff_db(got, want) < TOLERANCE_DB
    # lowered while talking (-12 dB: a quarter), not before
    assert np.array_equal(got[:48000], sound[:48000] + voice[:48000])
    talking = slice(int(1.6 * 48000), int(1.7 * 48000))
    assert np.abs(got[talking] - voice[talking]).max() < 0.3 * np.abs(sound[talking]).max()


@needs_engine
def test_without_the_native_parts_they_say_so(monkeypatch):
    monkeypatch.setattr(nativedsp, "LIB", None)
    with pytest.raises(nativefx.NativeMissing):
        sendfx.Limiter(48000)
    with pytest.raises(nativefx.NativeMissing):
        sendfx.SmartMono(48000)
    with pytest.raises(nativefx.NativeMissing):
        sendfx.VoiceLeveler(48000)
    monkeypatch.setattr(nativefx, "_lib", None)
    monkeypatch.setattr(nativeengine, "get", lambda: None)
    with pytest.raises(nativefx.NativeMissing):
        nativefx.LiveFx(48000)
    with pytest.raises(nativefx.NativeMissing):
        sendfx.Ducker(48000)
