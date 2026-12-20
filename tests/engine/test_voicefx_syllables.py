"""Critter chatter, Fart, Drum kit, Whistle and Kazoo: your syllables (or your tune)
turned into something else."""
import numpy as np
import pytest

from engine.dsp import voicefx
from engine.dsp.voicefx import REGISTRY, VoiceChain, critters, defaults
from tests.engine.test_voicefx import _f0, _speech_like, dominant_hz, run_blocks, sine, spec_for

RATE = 48000
NEW = {"chatter": "Critter chatter", "fart": "Fart", "drums": "Drum kit",
       "whistle": "Whistle", "kazoo": "Kazoo"}


def _syllables(k=3, secs=0.2, gap=0.6, f0=140.0, amp=0.3):
    """k separate syllables (a buzzy vowel each) with quiet between them."""
    x = np.zeros(int(RATE * (0.2 + gap * k)), np.float32)
    t = np.arange(int(RATE * secs)) / RATE
    tone = sum(np.sin(2 * np.pi * f0 * j * t) / j for j in range(1, 12))
    tone = (amp * tone / np.max(np.abs(tone))).astype(np.float32)
    for i in range(k):
        a = int(RATE * (0.1 + gap * i))
        x[a:a + len(tone)] = tone
    return x


def _onsets(y, thresh=0.1):
    env = np.sqrt((y[:len(y) // 480 * 480].reshape(-1, 480) ** 2).mean(1))
    on = env > thresh * env.max()
    return int(np.sum(on[1:] & ~on[:-1])) + int(on[0])


@pytest.mark.parametrize("kind", sorted(NEW))
def test_silence_in_silence_out(kind):
    y = run_blocks(REGISTRY[kind](RATE, defaults(kind)), np.zeros(RATE * 2, np.float32), 480)
    assert np.max(np.abs(y)) == 0.0


@pytest.mark.parametrize("kind", sorted(NEW))
def test_speech_comes_out_about_as_loud_and_under_full_scale(kind):
    x = _speech_like(3.0)
    y = run_blocks(REGISTRY[kind](RATE, defaults(kind)), x, 480)
    assert np.all(np.isfinite(y))
    db = 20 * np.log10(np.sqrt(np.mean(y ** 2)) / np.sqrt(np.mean(x ** 2)))
    assert -7 < db < 7, f"{kind}: {db:+.1f} dB"
    assert np.max(np.abs(y)) < 1.0


@pytest.mark.parametrize("kind", sorted(NEW))
def test_never_blasts_on_a_loud_steady_input(kind):
    x = np.full(RATE, 0.7, np.float32) * np.sign(sine(200, 1.0))
    y = run_blocks(REGISTRY[kind](RATE, defaults(kind)), x, 480)
    assert np.max(np.abs(y)) < 1.0


@pytest.mark.parametrize("kind", sorted(NEW))
@pytest.mark.parametrize("rate, block", [(16000, 160), (44100, 441), (48000, 1024)])
def test_any_rate_and_block_size(kind, rate, block):
    t = np.arange(rate * 2) / rate
    x = (0.3 * np.sin(2 * np.pi * 150 * t) * (np.sin(2 * np.pi * 2 * t) > 0)).astype(np.float32)
    e = REGISTRY[kind](rate, defaults(kind))
    y = np.concatenate([e.run(x[i:i + block], rate) for i in range(0, len(x) - block + 1, block)])
    assert np.all(np.isfinite(y)) and np.max(np.abs(y)) < 1.0
    assert np.sqrt(np.mean(y ** 2)) > 0.005


def test_chatter_blips_once_per_short_syllable_and_more_for_a_long_one():
    e = REGISTRY["chatter"](RATE, defaults("chatter"))
    e.rng = np.random.default_rng(0)
    y = run_blocks(e, _syllables(3, secs=0.07), 480)
    assert _onsets(y) == 3
    e = REGISTRY["chatter"](RATE, defaults("chatter"))
    e.rng = np.random.default_rng(0)
    y = run_blocks(e, _syllables(1, secs=0.6, gap=1.0), 480)
    assert _onsets(y, 0.05) >= 4                       # a long one babbles on


def test_fart_has_a_made_up_one_until_the_recordings_are_in():
    e = REGISTRY["fart"](RATE, defaults("fart"))
    e.rng = np.random.default_rng(0)
    y = run_blocks(e, _syllables(2), 480)
    assert np.sqrt(np.mean(y ** 2)) > 0.01 and np.max(np.abs(y)) < 1.0
    assert dominant_hz(y) < 400                       # low and rumbly


def test_picking_fart_or_drums_fetches_their_recordings(monkeypatch):
    asked = []
    monkeypatch.setattr(critters, "fetch", asked.append)
    VoiceChain().configure(spec_for(**voicefx.PRESETS["Fart"]))
    VoiceChain().configure(spec_for(**voicefx.PRESETS["Drum kit"]))
    assert asked == ["fart", "drum-kick", "drum-snare", "drum-hat", "drum-crash"]
    for kind in asked:
        assert critters.SOURCES[kind]
        assert all(s.url.startswith("https://onionalien.com/voice-sounds/")
                   for s in critters.SOURCES[kind])


def test_whistle_is_high_and_kazoo_buzzes_at_your_pitch():
    x = sine(160, 1.5, amp=0.3)
    y = run_blocks(REGISTRY["whistle"](RATE, defaults("whistle")), x, 480)
    assert 900 < dominant_hz(y[RATE // 2:]) < 1700           # whistling range
    y = run_blocks(REGISTRY["kazoo"](RATE, defaults("kazoo")), x, 480)
    assert 140 < _f0(y[RATE // 2:RATE // 2 + 4096]) < 180     # your own 160 Hz
    low = run_blocks(REGISTRY["kazoo"](RATE, defaults("kazoo")), sine(90, 1.5, amp=0.3), 480)
    assert _f0(low[RATE // 2:RATE // 2 + 4096]) > 130         # a deep voice lifted


def test_new_voices_are_grouped_and_have_icons_and_texts():
    from soundboard.ui.kit.visuals.iconshapes import SHAPES
    from soundboard.features.effects.effectrow import FX_ICONS, GROUPS
    from soundboard.features.voice.presets.voicetiles import VOICE_GROUPS
    from engine.dsp.voicefx.builtin.texts import shown_texts
    funny = dict((k, n) for k, _t, n in VOICE_GROUPS)["funny"]
    in_groups = {t for _g, types in GROUPS for t in types}
    texts = shown_texts()
    for kind, preset in NEW.items():
        assert preset in funny and preset in voicefx.PRESETS
        assert kind in in_groups and FX_ICONS[kind] in SHAPES
        assert REGISTRY[kind].name in texts and REGISTRY[kind].description in texts


def test_only_the_recorded_ones_need_a_download():
    # offline, a voice that needs a download isn't offered: the made-in-code ones are
    assert {k for k in NEW if REGISTRY[k].needs_download} == {"fart", "drums"}
