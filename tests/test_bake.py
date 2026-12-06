"""Baking a sound's effects in C++ (bakenative, native/dsp/obdsp.cpp): the keep-pitch stretch,
every effect kind, splices with their own settings, volume lines and fades, the effects'
tail, the gain and the clip, int16 in and out, each held to what it must give (finite,
in range, the right length and pitch, the same twice). And the steps of a long sound's
stream and a copied splice that moved to C++ with it."""
import random

import numpy as np
import pytest

from soundboard import voicefx
from soundboard.audio import bakenative, soundfx
from soundboard.audio.engine import SR

F32 = np.float32
ONE_STEP = 1.5 / 32767   # an int16 step (the stretch's last float bit can round across one)


def song(seconds=1.5, seed=0):
    """Two channels, different notes, a bit of noise and a fade in: not one clean sine."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * SR)) / SR
    x = np.stack([0.5 * np.sin(2 * np.pi * 220 * t) + 0.05 * rng.standard_normal(len(t)),
                  0.4 * np.sin(2 * np.pi * 330 * t * (1 + 0.05 * t))], 1)
    return (x * np.minimum(1.0, t[:, None] * 4)).astype(F32)


def as_i16(x):
    return np.round(x * 32767).astype(np.int16)


def same(a, b, tol=ONE_STEP):
    assert a.shape == b.shape
    if len(a):
        assert float(np.abs(a.astype(np.float64) - b).max()) <= tol


def peak_hz(x):
    """The loudest frequency of x's left channel."""
    m = np.abs(np.fft.rfft(x[:, 0].astype(np.float64) * np.hanning(len(x))))
    return float(np.argmax(m)) * SR / len(x)


def tone(seconds=2.0, hz=440.0):
    t = np.arange(int(seconds * SR)) / SR
    return np.stack([0.5 * np.sin(2 * np.pi * hz * t)] * 2, 1).astype(F32)


@pytest.mark.parametrize("factor", [0.25, 0.5, 0.8, 1.25, 2.0, 4.0])
def test_stretch_keeps_the_pitch_and_changes_the_length(factor):
    x = tone()
    a = soundfx.stretch(x, factor)
    assert np.all(np.isfinite(a))
    assert abs(len(a) - len(x) * factor) <= 0.02 * len(x) * factor + 2048
    mid = a[len(a) // 4: 3 * len(a) // 4]
    assert peak_hz(mid) == pytest.approx(440.0, abs=8.0)
    # the level of a steady tone stays about where it was
    assert np.sqrt(np.mean(mid ** 2)) == pytest.approx(np.sqrt(np.mean(x ** 2)), rel=0.25)
    # small chunks carry the same state from one to the next
    y = song(2.2)
    same(soundfx.stretch(y, factor, chunk=3), soundfx.stretch(y, factor), 1e-6)


def test_stretch_of_a_short_and_a_silent_sound():
    a = soundfx.stretch(song(0.01), 1.7)
    assert np.all(np.isfinite(a)) and np.abs(a).max() <= 1.0
    z = soundfx.stretch(np.zeros((30_000, 2), F32), 1.7)
    assert abs(len(z) - 30_000 * 1.7) <= 4096 and not z.any()


SETTINGS = {
    "speed": dict(speed=1.5),
    "slow": dict(speed=0.6),
    "pitch": dict(pitch=5),
    "pitch and speed": dict(pitch=-7, speed=1.2),
    "tape": dict(speed=0.7, tape=True),
    "tape and pitch": dict(speed=1.3, tape=True, pitch=2),
    "eq": dict(eq=[6, -3, 0, 2, 4, -6, 3]),
    "boost past full": dict(gain_db=18),
    "quieter": dict(gain_db=-9),
    "backwards": dict(reverse=True, speed=0.8),
    "trim": dict(start=0.2, end=1.1),
    "joined": dict(splices=[[0.1, 0.6], [0.8, 1.4]], joined=True,
                   parts=[{"volume": 0.7, "fade_in": 0.1, "speed": 1.3},
                          {"line": [[0, 0.2, 0.5], [0.2, 1, -0.7], [0, 0.4, 0]],
                           "gain_db": 6}]),
    "joined plain": dict(splices=[[0.3, 0.5], [0.0, 0.2], [0.9, 0.95]], joined=True),
    "in place": dict(splices=[[0.2, 0.7]], parts=[{"pitch": 3, "fade_out": 0.2,
                                                  "fade_out_to": 0.3}]),
    "live controls": dict(live=[{"bass": 8.0}]),
    "voice blend": dict(effects={"voice_output": {"on": True, "level": -6}}),
}


def sane(y, x, kind):
    """A render: finite, in range, stereo, and not empty."""
    assert y.ndim == 2 and y.shape[1] == 2 and len(y)
    f = y.astype(np.float64) / (32767 if y.dtype == np.int16 else 1)
    assert np.all(np.isfinite(f)) and np.abs(f).max() <= 1.0 + 1e-6


# how long each setting makes song() (1.5 s), as a share of it
LENGTH = {"speed": 1 / 1.5, "slow": 1 / 0.6, "pitch and speed": 1 / 1.2, "tape": 1 / 0.7,
          "tape and pitch": 1 / 1.3, "backwards": 1 / 0.8, "trim": 0.9 / 1.5}


@pytest.mark.parametrize("name", sorted(SETTINGS))
@pytest.mark.parametrize("kind", ["float", "int16"])
def test_a_render_is_sane_and_the_same_twice(name, kind):
    x = song()
    data = as_i16(x) if kind == "int16" else x
    a = soundfx.render(data, SETTINGS[name])
    sane(a, data, kind)
    assert np.array_equal(a, soundfx.render(data, SETTINGS[name]))
    if name in LENGTH:
        assert abs(len(a) - len(x) * LENGTH[name]) <= 0.03 * len(x) + 2048


def test_a_render_does_what_its_setting_says():
    x = song()
    loud = soundfx.render(x, SETTINGS["quieter"])
    assert np.abs(loud).max() == pytest.approx(np.abs(x).max() * 10 ** (-9 / 20), rel=0.02)
    assert np.abs(soundfx.render(x, SETTINGS["boost past full"])).max() <= 1.0
    back = soundfx.render(x, dict(reverse=True))
    np.testing.assert_allclose(back, x[::-1], atol=ONE_STEP)
    t = tone(1.5)
    assert peak_hz(soundfx.render(t, dict(pitch=12))[SR // 4:SR]) == pytest.approx(880, abs=12)
    slow = soundfx.render(t, dict(speed=0.5, tape=True))
    assert peak_hz(slow[SR // 4:SR]) == pytest.approx(220, abs=8)


def _seeded(monkeypatch):
    real = np.random.default_rng
    monkeypatch.setattr(np.random, "default_rng",
                        lambda seed=None, *a: real(7 if seed is None else seed))


@pytest.mark.parametrize("etype", [t for t in voicefx.REGISTRY if t != "voice_output"])
def test_every_effect_kind_renders_a_sane_sound(etype, monkeypatch):
    """Each effect on a sound, its tail trimmed back: finite, clipped, about the sound's
    length (plus at most its tail)."""
    _seeded(monkeypatch)
    x, fx = song(1.2), dict(effects={etype: {"on": True}})
    random.seed(1)
    a = soundfx.render(x, fx)
    sane(a, x, "float")
    assert len(x) - 0.05 * SR <= len(a) <= len(x) + soundfx.TAIL_S * SR


def test_a_voice_on_a_sound_renders():
    fx = dict(voice={"name": "v", "effects": {"pitch": {"on": True, "semitones": 4},
                                              "echo": {"on": True}}})
    a = soundfx.render(song(), fx)
    sane(a, song(), "float")
    assert len(a) >= len(song()) - 0.05 * SR
    assert not np.allclose(a[:len(song())], song(), atol=0.01)


def test_the_tail_of_a_noise_bed_is_cut_and_faded_as_before():
    """A tail that never falls silent: cut at twice its last level and faded, not kept."""
    rng = np.random.default_rng(4)
    for floor in (0.0, 0.0004, 0.01, 0.2):
        x = np.zeros((SR, 2), F32)
        x[:SR // 3] = 0.6
        x += (floor * rng.uniform(-1, 1, (SR, 2))).astype(F32)
        a, b = x.copy(), x.copy()
        end = bakenative.tail(a, SR)
        # the numpy it replaced
        lvl = np.max(np.abs(b), axis=1)
        thr = max(1e-3, 2.0 * float(lvl[-int(0.25 * SR):].max()))
        loud = np.flatnonzero(lvl > thr)
        want = int(loud[-1]) + 1 if len(loud) else 0
        if thr > 1e-3 and want < len(b):
            k = min(int(0.02 * SR), len(b) - want)
            b[want:want + k] *= np.linspace(1, 0, k, dtype=F32)[:, None]
            want += k
        assert end == want
        assert np.array_equal(a[:end], b[:want])


def test_int16_both_ways_and_gain_and_clip_match_numpy():
    rng = np.random.default_rng(5)
    y = (rng.standard_normal(50_000) * 30_000).astype(F32)
    y[:6] = [0.5, 1.5, 2.5, -0.5, 40_000, -40_000]
    assert np.array_equal(bakenative.to_i16(y), np.round(np.clip(y, -32768, 32767))
                          .astype(np.int16))
    i = rng.integers(-32768, 32768, (1000, 2)).astype(np.int16)
    assert np.array_equal(bakenative.to_float(i), i.astype(F32) * F32(1 / 32767.0))
    assert np.array_equal(bakenative.to_float(i, scale=False), i.astype(F32))
    x = (rng.standard_normal((1000, 2)) * 0.8).astype(F32)
    g = F32(10 ** (7 / 20))
    assert np.array_equal(bakenative.scale(x.copy(), mul=g, clip=True),
                          np.clip(x * g, -1.0, 1.0))
    assert np.array_equal(bakenative.scale(x.copy(), div=32767.0), x / F32(32767.0))
    assert np.array_equal(bakenative.mono(x), x.mean(axis=1))
    assert bakenative.finite(x) and not bakenative.finite(np.array([0, np.nan], F32))


def test_ramps_match_the_linspace_they_replaced():
    n = int(soundfx.JOIN_S * SR)
    ramp = np.linspace(0.0, 1.0, n, endpoint=False, dtype=F32)
    x = np.ones((n, 2), F32)
    for pos, k in ((0, n), (5, 40), (n - 7, 7)):
        a = x[:k].copy()
        bakenative.ramp(a, n, pos)
        assert np.array_equal(a, x[:k] * ramp[pos:pos + k, None])
        a = x[:k].copy()
        bakenative.ramp(a, n, pos, down=True)
        assert np.array_equal(a, x[:k] * ramp[::-1][pos:pos + k, None])
    with pytest.raises(ValueError):
        bakenative.ramp(x[:, :1], n)          # not in place-able: refused, not wrong


def test_a_copied_splices_fades_match_numpy():
    x = song(0.5)
    for gain, fi, fo in ((0.8, 4800, 9600), (1.7, 0, 0), (1.0, 20_000, 20_000), (0.5, 1, 1)):
        ends = np.ones(len(x), F32)
        for k, rising in ((fi, True), (fo, False)):
            if k > 0:
                ramp = np.linspace(0, 1, k, dtype=F32)
                if rising:
                    ends[:k] = ramp
                else:
                    ends[len(x) - k:] = np.minimum(ends[len(x) - k:], ramp[::-1])
        want = np.clip(x * gain * ends[:, None], -1.0, 1.0)
        assert np.array_equal(bakenative.fades(x.copy(), gain, fi, fo), want)


def test_the_render_helper_process_bakes_with_the_cpp_steps(app_dir, monkeypatch):
    """The helper process the app bakes slow sounds in loads the C++ maths and the effects'
    twins too: its cache file is the one rendering here makes."""
    import soundfile as sf
    from soundboard.audio import renderworker
    from soundboard.sounds import library
    from soundboard.sounds.library import SoundMeta
    monkeypatch.setenv("APPDATA", str(app_dir))   # the helper never sees the real one
    f = app_dir / "song.wav"
    sf.write(f, song(2.0), SR, subtype="FLOAT")
    fx = {"pitch": 3.0, "speed": 1.2, "gain_db": 8.0,
          "effects": {"echo": {"on": True}, "chorus": {"on": True}}}
    m = SoundMeta(id="bk1", name="Song", file=str(f), duration=2.0, fx=fx)
    renderworker.render(m, lambda: False, lambda _p: None)
    out = library.load_cached(m.id, soundfx.key(fx))
    assert out is not None and len(out) > SR
    want = library.render_cached("bk2", library.load_original(m), fx)
    assert np.array_equal(np.asarray(out), np.asarray(want))
