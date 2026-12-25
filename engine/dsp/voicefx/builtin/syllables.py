"""Critter chatter, Fart and Drum kit: every syllable you say comes out as a cute
blip, a fart or a drum hit. They listen the way the animals do (animals._Critter)."""
from __future__ import annotations

import numpy as np
from engine.dsp import nativedsp
from engine.dsp.dsp import butter, sosfilt
from engine.dsp.voicefx import Param, critters, register

from engine.dsp.voicefx.builtin.animals import _Critter
from engine.dsp.voicefx.builtin.parts import F32


def _filtered(sos, x) -> np.ndarray:
    """x through a filter, from scratch (a drum made whole). As it is without the audio
    maths: these drums only stand in for the recordings, and the kit plays those."""
    if nativedsp.LIB is None:
        return x
    y = sosfilt(sos, x)
    assert isinstance(y, np.ndarray)
    return y


@register
class Chatter(_Critter):
    """Cute gibberish talk, like the little villagers of a cosy game. Every syllable
    is a short pitched blip (a long one gets a few in a row), each on a random
    little vowel and a note of a five-note scale high above your voice: your tune
    moves it (a question still goes up), a random step either way makes it babble.
    Made in code: nothing to download."""

    type = "chatter"
    name = "Critter chatter"
    description = "Every syllable you say comes out as cute gibberish blips."
    needs_download = False  # (made in code)
    params = (Param("note", "Pitch", -12, 12, 0, " st", 1, ("lower", "higher")),
              Param("follow", "Follow my tune", 0, 1, 0.7, "", 0, ("one note", "my tune")),
              Param("mix", "Mix", 0, 1, 1))

    BASE_HZ = 600.0
    BLIP_S = (0.05, 0.1)   # one blip's length (random in between)
    GAP_S_BLIPS = 0.012     # quiet between blips in a row
    NEXT_S = 0.05           # a new syllable starts a new blip at most this often
    JITTER_ST = 2.0         # the random step either way, semitones
    FOLLOW_SCALE = 1.5      # your tune, a bit bigger (they're expressive)
    LEVEL = 1.6             # the blips' loudness against yours (they fill less time)
    WAIT_S = 0.05           # a syllable's first blip waits for its pitch to be read
    # little mouths: (centre Hz, width Hz, gain), a small throat's "a e i o u"
    VOWELS = np.array([[[1100, 400, 1.0], [1900, 500, 0.7], [3600, 700, 0.3]],
                       [[650, 300, 1.0], [2600, 500, 0.8], [3900, 700, 0.3]],
                       [[450, 250, 0.8], [3200, 500, 1.0], [4300, 700, 0.4]],
                       [[700, 300, 1.0], [1200, 400, 0.6], [3300, 700, 0.2]],
                       [[450, 250, 1.0], [1000, 400, 0.5], [3100, 700, 0.15]]], F32)

    @classmethod
    def prepare(cls, cfg):
        pass                # nothing to download


@register
class Fart(_Critter):
    """Every syllable a fart, picked at random. The farts are real public-domain
    recordings (voicefx.critters, downloaded the first time the voice is used), with
    the animals' sliders (how many, how long).
    Until they're in (or offline) it makes one up: a low, rough, flapping buzz."""

    type = "fart"
    name = "Fart"
    description = "Every syllable you say comes out as a fart."

    BASE_HZ = 75.0
    HOLD_S = 0.14
    GAP_S = 0.12
    MOUTHS = np.array([[[220, 200, 1.0], [550, 300, 0.6], [1400, 500, 0.25]],
                       [[300, 250, 1.0], [800, 400, 0.5], [1800, 600, 0.2]]], F32)
    BREATH = 0.35
    BREATH_BAND = (150, 1500)
    TOP_HZ = 3000.0
    VIB_DEPTH = 0.0
    FART_S = 0.3           # a made-up one lasts this long if you don't hold it


@register
class Drums(_Critter):
    """Your syllables become drums, picked by how each one starts: a low, voiced
    start ("b", "d", "m", a vowel) is a kick, a sharp bright one ("t", "k", "p", "ch")
    a snare, a hiss ("s", "sh", "f") a hi-hat. Each hit is as loud as you, and a
    syllable held on gets another hit; when you stop after a few, a crash cymbal
    tops it off. The drums are a real kit's, recorded (voicefx.critters, downloaded
    the first time the voice is used); until they're in (or offline) it plays drums
    made in code."""

    type = "drums"
    name = "Drum kit"
    description = "Every syllable you say comes out as a drum hit."
    params = (Param("tone", "Tone", -12, 12, 0, " st", 1, ("lower", "higher")),
              Param("mix", "Mix", 0, 1, 1))

    KINDS = ("kick", "snare", "hat", "crash")   # critters.SOURCES["drum-" + each]
    REPEAT_S = 0.3         # a syllable held this long gets another hit
    LEVEL = 1.5            # the hits' loudness against yours
    SPEC = 1024
    END_S = 0.2            # quiet this long after a few hits: the crash
    END_HITS = 3           # (after at least this many)
    # a recording's loudness against a made-up drum's (they're levelled over their
    # whole length; a hit's loudness is all at its start)
    REC_LEVEL = {"kick": 0.6, "snare": 0.6, "hat": 0.6, "crash": 0.35}

    def __init__(self, rate, values=None):
        super().__init__(rate, values)
        self.kits: dict = {}   # the made-up drums for (rate, Tone): _kit

    @classmethod
    def downloads(cls, cfg):
        return tuple("drum-" + d for d in cls.KINDS)

    @classmethod
    def prepare(cls, cfg):
        for drum in cls.KINDS:
            critters.fetch("drum-" + drum)

    def _kit(self, rate: int) -> dict:
        """Two takes of each drum at this Tone (rms of their first 50 ms: 1)."""
        key = (rate, self.p["tone"])
        kit = self.kits.get(key)
        if kit is None:
            rng = np.random.default_rng(7)
            up = 2 ** (self.p["tone"] / 12)
            kit = {"kick": [self._kick(rate, up * k) for k in (1.0, 0.94)],
                   "snare": [self._snare(rate, up * k, rng) for k in (1.0, 1.06)],
                   "hat": [self._hat(rate, up * k, rng) for k in (1.0, 0.9)],
                   "crash": [self._crash(rate, up, rng)]}
            self.kits = {key: kit}
            kit = self.kits[key]
        return kit

    @staticmethod
    def _norm(x: np.ndarray, rate: int) -> np.ndarray:
        head = x[:max(1, int(0.05 * rate))]
        x = x / max(float(np.sqrt(np.mean(head * head))), 1e-9)
        fade = min(len(x), int(0.01 * rate))
        x[-fade:] *= np.linspace(1, 0, fade)
        return x.astype(F32)

    def _kick(self, rate, up):
        t = np.arange(int(0.32 * rate)) / rate
        f = (50 + 110 * np.exp(-t / 0.035)) * up
        body = np.sin(np.cumsum(2 * np.pi * f / rate)) * np.exp(-t / 0.12)
        click = np.exp(-t / 0.002) * 0.6
        return self._norm(np.tanh(1.5 * (body + click)), rate)

    def _snare(self, rate, up, rng):
        t = np.arange(int(0.22 * rate)) / rate
        noise = rng.standard_normal(len(t))
        hi = min(9000.0 * up, 0.45 * rate)
        lo = min(1200.0 * up, 0.5 * hi)
        noise = _filtered(butter(2, [lo, hi], btype="band", fs=rate), noise)
        noise = noise / max(float(np.std(noise)), 1e-9) * np.exp(-t / 0.06)
        tone = np.sin(2 * np.pi * 190 * up * t) * np.exp(-t / 0.03) * 0.8
        return self._norm(noise + tone, rate)

    def _hat(self, rate, up, rng):
        t = np.arange(int(0.08 * rate)) / rate
        lo = min(7000.0 * up, 0.38 * rate)
        noise = _filtered(butter(2, lo, btype="high", fs=rate), rng.standard_normal(len(t)))
        return self._norm(noise * np.exp(-t / 0.018), rate)

    def _crash(self, rate, up, rng):
        # a cymbal: six detuned square waves (its metal) and noise, kept to the highs,
        # ringing out for a second and a half
        t = np.arange(int(1.6 * rate)) / rate
        metal = sum(np.sign(np.sin(2 * np.pi * f * up * t + rng.uniform(0, 6.3)))
                    for f in (410.6, 608.8, 739.2, 1045.4, 1080.0, 1600.0))
        hi = min(12000.0, 0.45 * rate)
        lo = min(3500.0, 0.4 * hi)
        metal = _filtered(butter(2, [lo, hi], btype="band", fs=rate), metal)
        noise = _filtered(butter(2, min(5000.0, 0.4 * rate), btype="high", fs=rate),
                        rng.standard_normal(len(t)))
        x = (metal / max(float(np.std(metal)), 1e-9) * 0.6
             + noise / max(float(np.std(noise)), 1e-9))
        env = np.minimum(t / 0.002, 1) * (0.35 * np.exp(-t / 0.08) + 0.65 * np.exp(-t / 0.5))
        return self._norm(x * env, rate)

