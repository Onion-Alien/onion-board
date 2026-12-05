"""Robot, Singing monk and Ring modulator: your words through a synthesizer."""
from __future__ import annotations

from soundboard.voicefx import Effect, Param, register

from soundboard.voicefx.builtin.parts import F32


@register
class Robot(Effect):
    """Channel vocoder: the voice's spectral envelope, band by band, imposed on a
    buzzing synthesizer note. The words stay clear, the pitch is the buzz's: the
    classic robot / Daft Punk sound (not the ring-modulated 'dalek' garble)."""

    type = "robot"
    name = "Robot"
    description = "Your words spoken by a buzzing synthesizer (vocoder)."
    params = (Param("freq", "Buzz pitch", 40, 400, 100, " Hz", 1),
              Param("follow", "Follow my pitch", 0, 1, 0, "", 1),
              Param("noise", "Breath", 0, 1, 0.2),
              Param("mix", "Mix", 0, 1, 1))

    BANDS = 16
    LIGHT_BANDS = 8   # Use less CPU: half the bands, each twice as wide (a little coarser)
    LO_HZ, HI_HZ = 120.0, 7500.0
    ENV_HZ = 40.0

    TABLE = 16384  # samples in a cycle of the buzz, read with linear interpolation: its
                   # top harmonic (187 at 40 Hz) gets 88 samples a cycle, ~-95 dB off


@register
class Monk(Effect):
    """A singing monk sings what you say. Your voice is only listened to: its
    loudness starts and stops his notes, every syllable is one sung "y-a" (and an
    "i" as he lets go, the way his covers sing), its pitch picks his note (snapped to
    a five-note scale around his own low note, so talking comes out as a tune), and
    how open your vowel is opens his "a" a little. His voice is a buzz shaped by
    vowel filters measured off the real monk synth, with his vibrato and glide. A bit
    of your own hiss ("Words") keeps the consonants, so you can still be followed."""

    type = "monk"
    name = "Singing monk"
    description = "A monk sings your words: your talking becomes his chant."
    params = (Param("note", "Pitch", -12, 12, 0, " st", 1, ("lower", "higher")),
              Param("follow", "Follow my tune", 0, 1, 0.55, "", 0, ("one note", "my tune")),
              Param("words", "Words", 0, 1, 0.3, "", 0, ("only singing", "clear words")),
              Param("calls", "How many notes", 0, 1, 0, "", 0,
                    ("every syllable", "one a sentence")),
              Param("mix", "Mix", 0, 1, 1))

    BASE_HZ = 130.81            # his note with Pitch at 0 (C3)
    VIB_HZ, VIB_DEPTH = 4.7, 0.015
    GLIDE_S = 0.025             # his slide to a new note (measured: ~60 ms end to end)
    HOLD_S = 0.1                # how long a new note must last before he takes it
    GAP_S = 0.12                # the shortest syllable he sings
    GATE = 0.004                # quieter than this (about -48 dBFS) and he stops
    EE, AA, II = 6.0, 3.0, 5.0  # his vowel rows: a syllable starts "y", sings "a",
    YA_S = 0.05                 # ... slides from "y" to "a" in this long,
                                # and closes to "i" as he lets go
    MOUTH_S = 0.06              # his mouth moves from vowel to vowel this slowly
    # How many notes at "one a sentence": a new one only after a pause this long, or
    # once his note has had this long; a held note moves only after LONG_HOLD_S
    PAUSE_S = 0.4
    PHRASE_S = 4.0
    LONG_HOLD_S = 1.0
    KNEE = F32(0.9)             # his voice is rounded off above this, never past 1


@register
class RingMod(Effect):
    """Ring modulator: the voice multiplied by a sine. Every harmonic of the voice
    turns into a pair, one the sine's pitch above it and one below, so the voice
    loses its own pitch and takes on a metallic, bell-like one: the Dalek at about
    30 Hz, a robot bell higher up. The sine's phase runs on from block to block and
    its pitch glides across a block, so neither a block edge nor a dragged slider
    clicks."""

    type = "ringmod"
    name = "Ring modulator"
    description = "Metallic, bell-like voice: the Dalek."
    params = (Param("freq", "Pitch", 5, 2000, 30, " Hz", 1, ("rumble", "bell")),
              Param("mix", "Mix", 0, 1, 1))

