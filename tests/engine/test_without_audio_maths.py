"""obdsp.dll (the audio maths) missing, or blocked by Windows' Smart App Control, with the
engine's own DLL fine: sounds, the mic and the voices go on. One step of setting up what's
sent asked for it only to read some numbers, so others heard nothing at all, neither your
sounds nor your voice."""
import numpy as np
import pytest
import soundfile
from enginemix import block, fresh_lanes

from engine.dsp import bakenative, eq, nativedsp, sendfx, soundfx, voicefx
from engine.mic import directmic as dm
from engine.playback import nativeengine
from engine.playback.engine import Engine
from engine.playback.enginenative import MicPumpLink
from soundboard import i18n
from soundboard.core.diagnostics import errors
from soundboard.sounds.decode import stream
from soundboard.sounds.library import SoundMeta

SR = 48000
F32 = np.float32


@pytest.fixture
def blocked(monkeypatch):
    if nativeengine.get() is None:
        pytest.skip("obengine isn't built here")
    monkeypatch.setattr(nativedsp, "LIB", None)
    monkeypatch.setattr(nativedsp, "HOLD", None)
    monkeypatch.setattr(nativedsp, "FAULT", "err-4551")
    monkeypatch.setattr(bakenative, "_ready", None)
    monkeypatch.setattr(nativeengine, "_MONO", None)   # (kept from an earlier test)


def tone(n: int, hz: float = 220.0) -> np.ndarray:
    y = (0.2 * np.sin(2 * np.pi * hz * np.arange(n) / SR)).astype(F32)
    return np.stack([y, y], 1)


@pytest.mark.parametrize("out", ["main", "mon"])
def test_sounds_still_play(blocked, out):
    e = Engine()
    setattr(e, f"{out}_stream", object())
    fresh_lanes(e.native)
    assert e.play("pad", tone(SR), 1.0) is not None
    assert max(float(np.abs(block(e, out)).max()) for _ in range(10)) > 0.05
    assert not e._nat_err


def test_the_mic_pump_still_runs(blocked):
    """Straight into my mic: what's sent there is the pump's."""
    e = Engine()
    e.main_direct, e.direct_mode = True, dm.MODE_REPLACE
    e.rates["mic"] = SR
    assert MicPumpLink(e).ok(True) and not e._nat_err


def test_your_voice_still_goes_out(blocked):
    """Keep my voice at one volume is on from the start: it can't, so your voice goes out
    as it is instead of not at all."""
    e = Engine()
    e.main_stream, e.voice_level = object(), True
    e.rates["mic"] = SR
    x = tone(480)
    y = e._mic_direct(x.copy(), SR)
    assert y is not None and np.allclose(y, x)
    assert not e.cb_errors["mic"]


def test_the_downmix_numbers_are_the_same_without_it(monkeypatch):
    monkeypatch.setattr(nativeengine, "_MONO", None)
    want = nativeengine.mono_tune()
    monkeypatch.setattr(nativedsp, "LIB", None)
    monkeypatch.setattr(nativeengine, "_MONO", None)
    got = nativeengine.mono_tune()
    assert np.array_equal(got[0], want[0]) and got[1] == want[1]
    assert np.array_equal(sendfx.SmartMono.bank(SR).shape, (4, 4, 6))


def test_clean_mic_still_cleans(blocked):
    from engine.dsp.voicefx import cleanmic
    if not cleanmic.available():
        pytest.skip("rnnoise isn't built here")
    c = voicefx.VoiceChain()
    c.set_clean({"on": True, "strength": "normal"})
    noise = np.random.default_rng(1).normal(0, 0.02, (SR, 2)).astype(F32)
    out = np.concatenate([c.process(noise[i:i + 480], SR) for i in range(0, SR, 480)])
    assert c.clean_error == "" and c.cleaner is not None
    assert np.abs(out[SR // 2:]).max() < 0.5 * np.abs(noise).max()


@pytest.mark.parametrize("voice", ["Drum kit", "Robot", "Chipmunk"])
def test_the_voices_still_change_it(blocked, voice):
    """The Drum kit was bypassed: your own voice went out instead."""
    c = voicefx.VoiceChain()
    c.configure({"enabled": True, "effects": {
        k: {"on": True, **v} for k, v in voicefx.PRESETS[voice].items()}})
    x = tone(4800)
    for i in range(0, len(x), 480):
        c.process(x[i:i + 480], SR)
    assert not c.errors


def test_what_needs_it_says_windows_blocked_it(blocked):
    for needs in (nativedsp.need, bakenative.lib):
        with pytest.raises(nativedsp.Missing) as e:
            needs()
        assert errors.plain(e.value) == "Windows blocked a part of Onion Board"
        assert "blockiert" in i18n.in_language("de", lambda e=e: errors.plain(e.value))


@pytest.mark.parametrize("why, blocked_", [
    ("err-4551", True), ("err-3236495362", True), ("err-1260", True), ("err-225", True),
    ("missing", False), ("err-193", False), ("err-126", False), ("abi-7", False), ("", False)])
def test_blocked_isnt_missing_or_damaged(why, blocked_):
    assert nativedsp.blocked(why) is blocked_


@pytest.mark.parametrize("fx", [
    {"start": 0.2, "end": 0.7}, {"gain_db": -6.0}, {"reverse": True}, {"start": 0.1, "gain_db": 9},
    {"splices": [[0.0, 0.3], [0.5, 0.9]], "joined": True}])
@pytest.mark.parametrize("kind", ["int16", "float32"])
def test_a_cut_or_louder_sound_is_made_the_same_without_it(monkeypatch, fx, kind):
    x = tone(SR)
    if kind == "int16":
        x = (x * 32767).astype(np.int16)
    want = soundfx.render(x, fx)
    monkeypatch.setattr(nativedsp, "LIB", None)
    monkeypatch.setattr(bakenative, "_ready", None)
    got = soundfx.render(x, fx)
    assert got.shape == want.shape and got.dtype == want.dtype
    assert np.abs(got - want).max() < 2e-6


def test_the_steps_with_a_numpy_version_match_the_native_ones(monkeypatch):
    rng = np.random.default_rng(2)
    x = rng.normal(0, 1.0, (4801, 2)).astype(F32)
    big = (x * 30000).astype(F32)
    big[7] = np.nan

    def all_of():
        up, down = x.copy(), x[:500].copy()
        bakenative.ramp(up[:480], 960, 100)
        bakenative.ramp(down, 960, 460, down=True)
        i16 = bakenative.to_i16(big)
        return [up, down, i16, bakenative.to_float(i16), bakenative.to_float(i16, scale=False),
                bakenative.scale(x.copy(), mul=1.7, clip=True), bakenative.scale(x.copy(), div=3)]
    want = all_of()
    monkeypatch.setattr(nativedsp, "LIB", None)
    monkeypatch.setattr(bakenative, "_ready", None)
    for a, b in zip(all_of(), want, strict=True):
        assert a.dtype == b.dtype and np.allclose(a, b, atol=1e-6, rtol=1e-6)


@pytest.mark.parametrize("fx", [
    {"start": 1.0, "end": 20.0}, {"gain_db": 6.0}, {"start": 1.0, "eq": [3.0] * len(eq.BANDS)},
    {"splices": [[0.0, 4.0], [9.0, 18.0]], "joined": True}])
def test_a_long_edited_sound_still_plays(tmp_path, monkeypatch, fx):
    """Played from its file with its changes made as it plays. Its EQ is left out."""
    p = tmp_path / "s.wav"
    soundfile.write(p, tone(25 * SR), SR, subtype="FLOAT")
    meta = SoundMeta(id="s1", name="Song", file=str(p), fx=fx, duration=25.0)
    want = np.asarray(stream.open_stream(
        SoundMeta(id="s2", name="Song", file=str(p), duration=25.0,
                  fx={k: v for k, v in fx.items() if k != "eq"})))
    monkeypatch.setattr(nativedsp, "LIB", None)
    monkeypatch.setattr(bakenative, "_ready", None)
    got = np.asarray(stream.open_stream(meta))
    assert got.shape == want.shape and np.allclose(got, want, atol=1e-4)
    assert np.abs(got).max() > 0.1
