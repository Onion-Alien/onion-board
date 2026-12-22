"""The animal voices: every syllable you say comes out as a meow, a bark, a bleat,
a quack, an oink, a baa or a moo."""
from __future__ import annotations

import numpy as np
from engine.dsp.voicefx import Effect, Param, critters, register

from engine.dsp.voicefx.builtin.parts import F32


class _Critter(Effect):
    """An animal that says your syllables. Your voice is only listened to, like the
    Singing monk's: a new syllable (sound after quiet, or loudness rising out of a
    dip) starts a call, its loudness sets the call's, and how far your pitch is
    above or below your usual one moves the call's pitch the same way, so a
    question still goes up.

    The calls are real recordings (voicefx.critters, downloaded the first time the
    voice is used): each one plays to its end unless a new syllable comes after
    HOLD_S, and while you keep talking the next follows straight on. Until they're
    in (or offline) the call is made up: a buzz (harmonics summed, like the monk's)
    shaped by a moving mouth (`MOUTHS`), plus a little breath noise; a subclass says
    what that one does in `_call(since, loud, rel, dt)`: its pitch in semitones from
    the animal's own note, its loudness (0..1 of yours), and where its mouth is (a
    row of `MOUTHS`, blended between rows)."""

    params = (Param("note", "Pitch", -12, 12, 0, " st", 1, ("lower", "higher")),
              Param("follow", "Follow my tune", 0, 1, 0.7, "", 0, ("one note", "my tune")),
              Param("calls", "How many calls", 0, 1, 0, "", 0,
                    ("every syllable", "one a sentence")),
              Param("length", "Call length", 0.5, 4, 1, "×", 0.1, ("short", "long")),
              Param("mix", "Mix", 0, 1, 1))

    needs_download = True   # the recordings (offline: only the made-up call)
    BASE_HZ = 500.0
    MOUTHS: np.ndarray = np.zeros((1, 1, 3), F32)   # [row][peak] = (Hz, width Hz, gain)
    BREATH = 0.05          # breath noise, of the call's loudness
    BREATH_BAND = (2000, 7000)
    TOP_HZ = 9000.0        # no harmonics above
    VIB_HZ, VIB_DEPTH = 6.0, 0.012
    GATE = 0.004           # quieter than this (about -48 dBFS) is not talking
    MOST = 0.2             # the loudest it follows you (shouting, about -14 dBFS)
    GAP_S = 0.12           # the shortest syllable
    MOUTH_S = 0.015        # the mouth moves from row to row this slowly
    HOLD_S = 0.3           # a recorded call plays at least this long before the next
    SETTLE_S = 0.04        # your pitch isn't read this soon into a syllable
    TUNE_S = 0.15          # a recorded call's pitch follows your tune this long, then holds
    SWAP_S = 0.015         # a call cut short fades out this fast
    FOLLOW_ST = 7.0        # the most your tune moves a recorded call (semitones)
    # How many calls at "one a sentence": a new call only after a pause this long, or
    # once one has had this long (in between, both scale from every syllable)
    PAUSE_S = 0.4
    PHRASE_S = 4.0

    def __init__(self, rate, values=None):
        super().__init__(rate, values)
        critters.use(self)   # (its calls stay in memory while it's alive)

    @classmethod
    def prepare(cls, cfg):
        critters.fetch(cls.type)
        critters.stretch_later(cls.type, cfg.get("length", 1.0))

    @classmethod
    def downloads(cls, cfg):
        return (cls.type,) if cls.needs_download else ()

    def _recordings(self):
        """The recorded calls, once they're in (None until then)."""
        return critters.calls(self.type, self.p["length"])


@register
class Cat(_Critter):
    """Meows. Each syllable is "mi-aaa" (the mouth opening from a nasal "i" to a
    wide "a" while the pitch rises a little), held as long as you hold it, and an
    "ow" as you stop (the mouth closing and the pitch falling). A cat's mouth is
    small: its resonances sit well above a person's."""

    type = "cat"
    name = "Cat"
    description = "Every syllable you say comes out as a meow."

    BASE_HZ = 560.0
    HOLD_S = 0.6           # a meow is held: a new syllable within this doesn't cut it
    GAP_S = 0.35
    #                  first          second         third
    MOUTHS = np.array([[[450, 250, 0.6], [2700, 500, 1.0], [4200, 700, 0.5]],    # "m(i)"
                       [[1200, 400, 1.0], [2100, 500, 0.8], [4300, 700, 0.5]],   # "a"
                       [[600, 300, 1.0], [1300, 400, 0.6], [3800, 700, 0.3]]],   # "ow"
                      F32)
    OPEN_S = 0.14          # "mi" to "a"
    CLOSE_S = 0.22         # the "ow" as you stop
    RISE, FALL = 3.0, -6.0  # semitones up while opening, down while closing


@register
class Dog(_Critter):
    """Barks. Each syllable is one short "woof": a hard start, the mouth going from
    a rounded "w" to an open "uh", the pitch dropping, gone in under a fifth of a
    second; a syllable held longer barks again. The buzz is rough (its pitch
    jitters, with a growl an octave down) and pushed hard, with plenty of breath."""

    type = "dog"
    name = "Dog"
    description = "Every syllable you say comes out as a bark."

    BASE_HZ = 330.0
    HOLD_S = 0.18
    MOUTHS = np.array([[[350, 200, 1.0], [800, 300, 0.6], [2400, 600, 0.2]],    # "w"
                       [[750, 300, 1.0], [1350, 400, 0.9], [2700, 600, 0.4]]],  # "uh"
                      F32)
    BREATH = 0.3
    BREATH_BAND = (500, 3500)
    TOP_HZ = 6000.0
    VIB_DEPTH = 0.0
    BARK_S = 0.18          # one bark, start to end
    AGAIN_S = 0.32         # held this long, it barks again
    DROP = -5.0            # semitones its pitch falls across a bark

# The farm: each plays its own recorded calls; until they're in (or offline) the
# long callers (goat, sheep, cow) borrow the Cat's made-up call and the short ones
# (duck, pig) the Dog's, retuned to their own note.


class _LongCall(Cat):
    """The Cat's made-up call for a lower animal: a low buzz has sharp peaks, so its
    tops are rounded off (a shout into it stays under full scale)."""


@register
class Goat(_LongCall):
    """Bleats: a quavering "meh-eh-eh", higher and shakier than a sheep's."""

    type = "goat"
    name = "Goat"
    description = "Every syllable you say comes out as a bleat."

    BASE_HZ = 420.0
    HOLD_S = 0.6
    VIB_HZ, VIB_DEPTH = 9.0, 0.05


@register
class Sheep(_LongCall):
    """Baas: a long "baa", lower and steadier than a goat's."""

    type = "sheep"
    name = "Sheep"
    description = "Every syllable you say comes out as a baa."

    BASE_HZ = 300.0
    HOLD_S = 0.65
    VIB_HZ, VIB_DEPTH = 7.0, 0.03


@register
class Cow(_LongCall):
    """Moos: a low, long "mooo"."""

    type = "cow"
    name = "Cow"
    description = "Every syllable you say comes out as a moo."

    BASE_HZ = 140.0
    HOLD_S = 0.8
    GAP_S = 0.45
    OPEN_S = 0.3
    CLOSE_S = 0.35
    RISE, FALL = 2.0, -4.0


@register
class Duck(Dog):
    """Quacks: short and nasal, a quick one for every syllable."""

    type = "duck"
    name = "Duck"
    description = "Every syllable you say comes out as a quack."

    BASE_HZ = 500.0
    HOLD_S = 0.18
    BARK_S = 0.14
    AGAIN_S = 0.26


@register
class Pig(Dog):
    """Oinks: low grunts, a snort for every syllable."""

    type = "pig"
    name = "Pig"
    description = "Every syllable you say comes out as an oink."

    BASE_HZ = 200.0
    HOLD_S = 0.22
    BARK_S = 0.2
    AGAIN_S = 0.34


@register
class Farm(_LongCall):
    """The whole farm: each syllable is a different animal from the five (never the
    same one twice in a row), and now and then a cowbell or a braying donkey instead.
    Each call holds as long as its own animal's does. Until the recordings are in, or
    offline, it's the Sheep's made-up call."""

    type = "farm"
    name = "Farm"
    description = ("Every syllable you say is a different farm animal, with the odd cowbell "
                   "and donkey.")

    ANIMALS = (Goat, Duck, Pig, Sheep, Cow)
    # the surprises: how often a syllable is one instead of an animal, and its hold
    # (a donkey's whole hee-haw is a few seconds: most of it plays)
    EXTRAS = {"cowbell": (0.12, 0.2), "donkey": (0.08, 2.5)}
    BASE_HZ = Sheep.BASE_HZ
    HOLD_S = 0.2
    VIB_HZ, VIB_DEPTH = Sheep.VIB_HZ, Sheep.VIB_DEPTH

    def __init__(self, rate, values=None):
        super().__init__(rate, values)
        self._got: tuple = ()          # which calls lists were in last time, and from them:
        self._recs: list = []          # every call, one list
        self._kinds: list[str] = []    # whose each one is
        self._kind = ""                # who called last

    @classmethod
    def downloads(cls, cfg):
        return (*(a.type for a in cls.ANIMALS), *cls.EXTRAS)

    @classmethod
    def prepare(cls, cfg):
        for k in (*(a.type for a in cls.ANIMALS), *cls.EXTRAS):
            critters.fetch(k)
            critters.stretch_later(k, cfg.get("length", 1.0))

    def _recordings(self):
        kinds = [*(a.type for a in self.ANIMALS), *self.EXTRAS]
        calls = [critters.calls(k, self.p["length"]) for k in kinds]
        got = tuple(map(id, calls))
        if got != self._got:           # (a download came in: rebuilt once)
            self._got = got
            self._recs, self._kinds = [], []
            for k, cs in zip(kinds, calls):
                for c in cs or ():
                    self._recs.append(c)
                    self._kinds.append(k)
        return self._recs if any(k not in self.EXTRAS for k in self._kinds) else None

