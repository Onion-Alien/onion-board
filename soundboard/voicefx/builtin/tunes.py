"""Whistle and Kazoo: your tune, whistled or buzzed through a kazoo. Your voice is
only listened to (the way the animals do, animals._Critter): its loudness and its
tune drive a sound made in code."""
from __future__ import annotations

import numpy as np
from soundboard.voicefx import Param, register

from soundboard.voicefx.builtin.animals import _Critter
from soundboard.voicefx.builtin.parts import F32


class _Tune(_Critter):
    """A held tone that follows you: as loud as you (gone when you stop), its pitch
    gliding after your tune (how far you are above or below your usual pitch, times
    Follow my tune), a little vibrato. Quieter on sounds with no pitch ("s", "f"). A
    subclass makes the sound from the phase it's given (`_sound`)."""

    needs_download = False  # (made in code)
    GLIDE_S = 0.03         # the pitch slides to a new note this fast
    UNVOICED = 0.3         # how loud it stays on a sound with no pitch
    LEVEL = 1.4            # its loudness against yours
    ATTACK_S, RELEASE_S = 0.012, 0.04

    @classmethod
    def prepare(cls, cfg):
        pass                # nothing to download


@register
class Whistle(_Tune):
    """Your tune whistled: a near-pure tone high up in whistling range (well above
    any voice), with a breath of air around it and a small vibrato."""

    type = "whistle"
    name = "Whistle"
    description = "Your words come out whistled, following your tune."
    params = (Param("note", "Pitch", -12, 12, 0, " st", 1, ("lower", "higher")),
              Param("follow", "Follow my tune", 0, 1.5, 1.2, "", 0, ("one note", "my tune")),
              Param("mix", "Mix", 0, 1, 1))

    BASE_HZ = 1250.0
    VIB_HZ, VIB_DEPTH = 5.2, 0.006
    AIR = 0.12             # breath noise, of the tone's loudness


class _WordsTune(_Tune):
    pass


@register
class Kazoo(_WordsTune):
    """Your tune buzzed through a kazoo: a bright buzz at your own pitch (a deep voice
    lifted a little), through the kazoo's nasal, paper-thin resonance, with a little
    rattle. A bit of your own hiss ("Words") keeps the consonants, so you can still
    just about be followed."""

    type = "kazoo"
    name = "Kazoo"
    description = "Your words come out buzzed through a kazoo, following your tune."
    params = (Param("note", "Pitch", -12, 12, 0, " st", 1, ("lower", "higher")),
              Param("follow", "Follow my tune", 0, 1.5, 1.0, "", 0, ("one note", "my tune")),
              Param("words", "Words", 0, 1, 0.35, "", 0, ("only singing", "clear words")),
              Param("mix", "Mix", 0, 1, 1))

    BASE_HZ = 1.0          # (the tune's middle is your own pitch: _base_st)
    VIB_HZ, VIB_DEPTH = 5.0, 0.004
    UNVOICED = 0.15
    LOWEST_HZ = 150.0
    PEAKS = np.array([[550, 300, 0.5], [1250, 450, 1.0], [2600, 700, 0.8],
                      [4200, 1200, 0.35]], F32)


@register
class NasalHum(_WordsTune):
    """Your tune as a grumpy nasal hum: a low-mid buzzy glottal wave shaped through a
    pinched nasal formant bank, following your tune with a small vibrato. A touch of
    your own hiss ("Words") keeps consonants clear enough to follow."""

    type = "nasal_hum"
    name = "Nasal hum"
    description = "A nasal hum that follows your pitch."
    params = (Param("note", "Pitch", -12, 12, 0, " st", 1, ("lower", "higher")),
              Param("follow", "Follow my tune", 0, 1, 0.4, "", 0, ("one note", "my tune")),
              Param("words", "Words", 0, 1, 0.2, "", 0, ("only humming", "clear words")),
              Param("mix", "Mix", 0, 1, 1))

    BASE_HZ = 125.0
    VIB_HZ, VIB_DEPTH = 4.2, 0.007
    GLIDE_S = 0.035
    UNVOICED = 0.25
    PEAKS = np.array([[300, 130, 1.2], [1050, 260, 1.0], [2350, 450, 0.45]], F32)


@register
class ArcadeMelody(_WordsTune):
    """Each syllable you say steps to the next note of an upbeat minor-key 8-bit arcade
    melody, played on a band-limited square wave with a snappy chip envelope."""

    type = "arcade_melody"
    name = "Arcade melody"
    description = "Play a chip melody with each syllable."
    params = (Param("note", "Pitch", -12, 12, 0, " st", 1, ("lower", "higher")),
              Param("words", "Words", 0, 1, 0.15, "", 0, ("only synth", "clear words")),
              Param("mix", "Mix", 0, 1, 1))

    BASE_HZ = 440.0        # A4: bright 8-bit arcade lead register
    VIB_HZ, VIB_DEPTH = 6.0, 0.004
    GLIDE_S = 0.003        # crisp chiptune step without clicking
    ATTACK_S, RELEASE_S = 0.006, 0.035
    HOLD_STEP_S = 0.28     # a long held vowel steps to the next note on the beat
    LEVEL = 1.4
    # original upbeat 16-note A-minor arcade arpeggio phrase (semitones from A4)
    MELODY = (0, 7, 12, 10, 7, 5, 7, 3, 0, 3, 7, 10, 12, 10, 7, 5)

