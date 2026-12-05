"""Compressor, Tone, Radio, Distortion, Shout blowout and Helmet: volume and colour."""
from __future__ import annotations

from soundboard.voicefx import Effect, Param, register


@register
class Compressor(Effect):
    """Peak compressor: the level is read every millisecond (not once per block, which
    reacted late at big blocks and pumped at their edges), a 6 dB soft knee eases it
    in, and the gain chases the target at the attack and release speeds, then runs
    as straight lines between those points: no per-sample loop."""

    type = "compressor"
    name = "Compressor"
    description = "Evens out your volume: quiet words louder, shouting tamed."
    params = (Param("threshold", "Kicks in at", -40, 0, -20, " dB", 1),
              Param("ratio", "Squash", 1, 20, 4, ":1", 0.5),
              Param("boost", "Boost", 0, 24, 6, " dB", 1),
              Param("attack", "Attack", 0.5, 50, 4, " ms", 0.5, ("snappy", "soft")),
              Param("release", "Release", 20, 1000, 150, " ms", 10, ("quick", "slow")))

    KNEE_DB = 6.0
    CHUNK_S = 0.001


@register
class Tone(Effect):
    type = "tone"
    name = "Tone"
    description = "Bass, mid, presence and treble, like the EQ on a mixer."
    params = (Param("bass", "Bass", -12, 12, 0, " dB", 1),
              Param("mid", "Mid", -12, 12, 0, " dB", 1),
              Param("presence", "Presence", -12, 12, 0, " dB", 1),
              Param("treble", "Treble", -12, 12, 0, " dB", 1))

# --------------------------------------------------------------------------- tone


@register
class Radio(Effect):
    """Band-limited, overdriven voice with a bed of static in the same band."""

    type = "radio"
    name = "Radio"
    description = "Walkie-talkie, telephone or megaphone band-limiting."
    params = (Param("low", "Low cut", 150, 1200, 400, " Hz", 10),
              Param("high", "High cut", 1500, 7000, 3000, " Hz", 50),
              Param("drive", "Crunch", 0, 24, 6, " dB", 1),
              Param("noise", "Static", 0, 0.05, 0.004),
              Param("squelch", "Click when I talk", 0, 1, 0, "", 1))

    HOLD_S = 0.3         # quiet this long = you let go of the talk button


@register
class Distortion(Effect):
    """tanh overdrive, bent at 4x the rate (_Oversampled) so the crunch is harmonics
    of the voice and not aliasing fizz, then a tone lowpass.

    Driven hard, the mic's own hiss between words comes out as loud as the words.
    "Only while I talk" mutes it: it learns the mic's quietest level (a floor that
    drops at once and creeps back up FLOOR_RISE dB a second) and lets the crunch
    through only while the voice is OPEN_DB over it, holding on HOLD_S so the ends
    of words aren't cut."""

    type = "distortion"
    name = "Distortion"
    description = "Overdriven, crunchy voice."
    params = (Param("drive", "Drive", 0, 36, 12, " dB", 1),
              Param("tone", "Tone", 1000, 12000, 6000, " Hz", 100),
              Param("level", "Volume", 0.05, 1, 0.5),
              Param("talk", "Only while I talk", 0, 1, 0, "", 1))

    OPEN_DB, FLOOR_RISE, HOLD_S, CLOSE_S = 12.0, 3.0, 0.12, 0.06


@register
class Shout(Effect):
    """Reacts to how loud you are: talk normally and nothing happens, shout and the
    voice blows out like a megaphone (band-limited and overdriven), fading back as
    you calm down. It learns how loud you normally talk, so it works on a quiet mic
    too: a fixed level alone never went off on most mics."""

    type = "shout"
    name = "Shout blowout"
    description = "Shout and your voice blows out like a megaphone."
    params = (Param("threshold", "Kicks in at", -40, -3, -16, " dB", 1, ("whisper", "yell")),
              Param("drive", "Crunch", 0, 30, 14, " dB", 1))

    SPEECH_DB = -55     # louder than this counts as talking
    OVER_DB = 5         # this far over your normal talking level = shouting


@register
class Helmet(Effect):
    """A very short echo fed back on itself (a comb filter): the boxy, metallic ring
    of talking inside a helmet, a mask or a tin can."""

    type = "helmet"
    name = "Helmet"
    description = "Talking inside a helmet, mask or metal box."
    params = (Param("size", "Helmet size", 0.5, 8, 2.5, " ms", 0.1, ("tin can", "big helmet")),
              Param("ring", "Metal ring", 0, 0.9, 0.55),
              Param("mix", "Mix", 0, 1, 0.5))

