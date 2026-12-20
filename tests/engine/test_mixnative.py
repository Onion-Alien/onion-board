"""The send stages and the live effects the app runs in C++ (sendfx: obdsp.cpp's limiter,
mono and voice leveller; nativefx: obengine.cpp's BusFx and ducker), held to what they
must do: the same sound whatever the block sizes, finite, under the ceiling, resting on
silence, lowering the sounds while you talk."""
import numpy as np
import pytest

from engine.dsp import nativedsp, nativefx, sendfx
from engine.playback import nativeengine
from engine.capture import recorder

F32 = np.float32
TOLERANCE_DB = -100.0   # float rounding, far under anything anyone can hear
BLOCKS_DB = -90.0      # other block sizes: the same sound to float rounding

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

def bend(x):
    """The largest bend in a waveform (second difference): where a click shows."""
    return float(np.max(np.abs(np.diff(np.asarray(x, np.float64), 2, axis=0)), initial=0))


@needs_engine
@pytest.mark.parametrize("fx", [{"reverb": 0.55},
                                {"bass": 6, "reverb": 0.5, "echo": 0.4, "crunch": 0.3},
                                {"muffle": 0.8, "reverb": 0.3, "bass": 4},
                                {"treble": -6, "crunch": 1.0, "volume": 250.0},
                                {"echo": 1.0, "volume": 40.0}])
@pytest.mark.parametrize("sizes", [[64], [512, 7, 2000, 1], [4096]])
def test_live_effects_sound_the_same_in_any_block_size(fx, sizes):
    """Stereo, with silence (the resting path), a Stop all (the flush), the knobs moved
    and going back to 0 (the fade-out): any block sizes give the 480-frame sound, finite,
    and dry again once the knobs are back at 0."""
    x = signal(96000)
    x[60000:] = 0.0

    def feed(sizes, knobs):
        f = nativefx.BusFx(48000, knobs)   # (at its volume from the start: no glide)
        return in_blocks(lambda b, k: f.process(b, knobs), x, sizes)

    a, b = feed([480], fx), feed(sizes, fx)
    assert a.shape == x.shape and a.dtype == F32 and np.all(np.isfinite(a))
    assert diff_db(a, b) < BLOCKS_DB
    assert not np.array_equal(a[:28800], x[:28800])      # the effects did something
    # moved, then back to 0 (the fade-out), with a Stop all (flush) on the way: dry again
    f = nativefx.BusFx(48000)
    moved = {k: v * 0.5 for k, v in fx.items()}
    y = in_blocks(lambda b, k: (f.flush() if k == 40 else None,
                                f.process(b, fx if k < 60 else (moved if k < 120 else {})))[1],
                  x, [480])
    assert np.all(np.isfinite(y))
    assert np.allclose(y[-4800:], x[-4800:], atol=1e-6)


@needs_engine
def test_live_effects_flush_and_fade_without_a_click():
    x = signal(48000)
    f = nativefx.BusFx(48000)
    fx = {"bass": 6, "echo": 0.5, "crunch": 0.3}
    y = np.concatenate([f.process(x[i:i + 480], fx if i < 24000 else {})
                        for i in range(0, len(x), 480)])
    steady = bend(x[2000:15000])
    assert bend(y[23900:26500]) < 3 * steady + 0.05     # the fade back to dry
    assert np.all(np.isfinite(y))


@needs_engine
def test_live_effects_start_at_a_sounds_own_volume():
    x = signal(9600)
    fx = {"volume": 180.0}
    f = nativefx.BusFx(48000, fx)   # (made at that volume: no fade up from 100 %)
    a = in_blocks(lambda b, k: f.process(b, fx), x, [480])
    np.testing.assert_allclose(a[:480], np.clip(x[:480] * 1.8, -1, 1), atol=0.02)


@needs_engine
def test_live_effects_rest_and_go_idle():
    fx = {"reverb": 0.6, "echo": 0.3}
    x = np.concatenate([signal(9600), np.zeros((48000 * 12, 2), F32)])
    nat = nativefx.BusFx(48000)
    rested = None
    for i in range(0, len(x), 480):
        y = nat.process(x[i:i + 480], fx)
        assert np.all(np.isfinite(y))
        if rested is None and nat.resting(fx):
            rested = i
    assert rested is not None and rested > 9600          # the tail rang out first
    assert nat.resting(fx) and not nat.resting({"reverb": 0.7})
    zeros = np.zeros((480, 2), F32)
    for _ in range(10):
        assert np.all(np.isfinite(nat.process(zeros, {})))
    assert nat.idle


@needs_engine
def test_live_effects_refuse_another_rate_and_mono():
    with pytest.raises(ValueError):
        nativefx.BusFx(44100)
    with pytest.raises(ValueError):
        nativefx.BusFx(48000).process(np.zeros((10, 1), F32), {})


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
@pytest.mark.parametrize("sizes", [[7, 480, 2000, 1], [64], [4096, 33], [48000]])
@pytest.mark.parametrize("kind", ["send", "safety", "import"])
def test_limiter_keeps_under_its_ceiling_in_any_block_size(rate, sizes, kind):
    x = song(rate * 3, rate)

    def make():
        if kind == "send":
            return sendfx.Limiter(rate)
        if kind == "safety":
            return sendfx.SafetyLimiter(rate)
        return sendfx.Limiter(rate, ceiling_db=-0.05)   # what decoding and levels use

    def feed(sizes, cuts):
        lim = make()

        def run(b, k):
            y = lim.process(b)
            cuts.append(lim.reduction_db)
            return y
        return in_blocks(run, x, sizes), lim

    ca, cb = [], []
    (a, lim), (b, _) = feed([480], ca), feed(sizes, cb)
    assert a.dtype == F32 and a.shape == x.shape and np.all(np.isfinite(a))
    assert np.max(np.abs(a)) <= lim.ceiling and np.max(np.abs(b)) <= lim.ceiling
    assert diff_db(a, b) < BLOCKS_DB
    assert min(ca) < -3.0                    # the peaks were cut


@needs_dsp
def test_limiter_silence_is_free_once_rested():
    lim = sendfx.Limiter(48000)
    x = song(48000)
    assert np.max(np.abs(lim.process(x))) <= lim.ceiling
    outs = []
    for _ in range(400):
        a = lim.silence(480)
        if a is None:
            break
        outs.append(a)
    assert lim.silence(480) is None and outs       # rested: nothing to run
    assert not np.concatenate(outs)[-lim.la:].any()
    y = lim.process(x[:480])                        # sound again: straight back
    assert y.shape == (480, 2) and np.max(np.abs(y)) <= lim.ceiling


@needs_dsp
@pytest.mark.parametrize("sizes", [[64], [2000, 1], [4096]])
def test_smart_mono_is_one_channel_that_keeps_its_level(sizes):
    m = signal(48000)[:, 0]
    side = np.roll(signal(48000, seed=2)[:, 0], 11)
    # in phase, then a band out of phase (it flips), then back
    x = np.stack([m, m], 1).astype(F32)
    x[16000:32000, 1] = -m[16000:32000]
    x[32000:, 1] = side[32000:]
    a = in_blocks(lambda b, k, s=sendfx.SmartMono(48000): s.process(b), x, sizes)
    assert a.dtype == F32 and a.shape == x.shape and np.all(np.isfinite(a))
    np.testing.assert_allclose(a[:, 0], a[:, 1], atol=1e-6)            # one channel
    # in phase and a wide stereo stretch keep their level as one channel
    for lo, hi in ((2000, 14000), (34000, 46000)):
        assert np.sqrt(np.mean(a[lo:hi, 0] ** 2)) > 0.5 * np.sqrt(np.mean(m[lo:hi] ** 2))


@needs_dsp
@pytest.mark.parametrize("channels", [1, 2])
def test_voice_leveler_lifts_the_quiet_and_tames_the_loud(channels):
    rng = np.random.default_rng(5)
    n = 48000 * 6
    t = np.arange(n) / 48000
    # a quiet talker, a pause, a loud one, a shout, silence
    lvl = np.select([t < 1.5, t < 2.5, t < 4.5, t < 4.6], [0.03, 0.001, 0.4, 1.5], 0.0)
    v = (np.sin(2 * np.pi * 180 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t))
         + 0.05 * rng.standard_normal(n)) * lvl
    x = (v[:, None] * [1.0, 0.9][:channels]).astype(F32)
    a = in_blocks(lambda b, k, s=sendfx.VoiceLeveler(48000): s.process(b), x, [7, 960, 64, 1])
    assert a.shape == x.shape and np.all(np.isfinite(a))

    def rms(y, lo, hi):
        return float(np.sqrt(np.mean(y[int(lo * 48000):int(hi * 48000), 0] ** 2)))
    # the quiet talker comes up, the loud one doesn't go up more than the quiet one
    assert rms(a, 1.0, 1.5) > 1.5 * rms(x, 1.0, 1.5)
    assert rms(a, 1.0, 1.5) / rms(x, 1.0, 1.5) > rms(a, 3.5, 4.5) / rms(x, 3.5, 4.5)
    assert np.abs(a).max() <= 1.0


def talk(n, rate=48000, seed=4):
    """Room hiss, then talking on and off, then a long quiet stretch."""
    rng = np.random.default_rng(seed)
    t = np.arange(n) / rate
    on = ((t > 1.0) & (t % 1.5 < 0.8) & (t < n / rate - 2.0)).astype(float)
    v = 0.002 * rng.standard_normal(n) + on * 0.3 * np.sin(2 * np.pi * 160 * t)
    return np.stack([v, v * 0.9], 1).astype(F32)


@needs_engine
@pytest.mark.parametrize("rate", [48000, 44100])
@pytest.mark.parametrize("depth", [-6.0, -20.0])
def test_ducker_lowers_while_talking_and_comes_back(rate, depth):
    mic = talk(rate * 7, rate)
    d = sendfx.Ducker(rate)
    gains = []
    for i in range(0, len(mic), 480):
        g = d.process(mic[i:i + 480], 480, depth)
        g = np.asarray(g, np.float64)
        assert np.all(np.isfinite(g)) and np.all(g <= 1.0 + 1e-9) and np.all(g > 0)
        gains.append(float(np.min(g)))
    gains = np.array(gains)
    per_s = rate // 480
    assert gains[:per_s // 2].min() > 0.99                     # room hiss alone: no duck
    assert gains.min() < 10 ** ((depth + 3) / 20)              # talking: down near depth
    assert gains.min() >= 10 ** ((depth - 1) / 20)             # ...and no further


@needs_engine
def test_the_ducker_at_0_db_does_nothing():
    mic = talk(48000 * 4)
    d = sendfx.Ducker(48000)
    for i in range(0, len(mic), 480):
        assert np.all(np.asarray(d.process(mic[i:i + 480], 480, 0.0)) == 1.0)


@needs_engine
def test_a_recording_of_your_voice_over_a_sound_mixes():
    """BothTake's mix: the sound lowered by the C++ ducker while you talk."""
    voice = talk(48000 * 6)
    sound = song(48000 * 7) * F32(0.2)
    got = recorder.mix_voice(voice, sound, -12.0)
    assert got.shape == (len(sound), 2) and np.all(np.isfinite(got))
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
        nativefx.BusFx(48000)
    with pytest.raises(nativefx.NativeMissing):
        sendfx.Ducker(48000)
