"""Echo and Reverb, and the Effects pop-up's own copies of Robot, Radio, Echo and Reverb."""
from __future__ import annotations

from dataclasses import replace

from soundboard.voicefx import Effect, Param, register

from soundboard.voicefx.builtin.pitch import PitchShift
from soundboard.voicefx.builtin.retro import BitCrush
from soundboard.voicefx.builtin.synth import Robot
from soundboard.voicefx.builtin.tone import Radio


@register
class Echo(Effect):
    type = "echo"
    name = "Echo"
    description = "Repeating echo, from slapback to canyon."
    params = (Param("delay", "Delay", 40, 1000, 250, " ms", 10),
              Param("feedback", "Repeats", 0, 0.9, 0.35),
              Param("mix", "Mix", 0, 1, 0.4),
              Param("tone", "Tone", 1000, 12000, 12000, " Hz", 100))


@register
class Reverb(Effect):
    """A room in three parts, the way real ones reach the ear.

    Pre-delay holds the room back a little, so the voice stays clear in front of
    it. Early reflections: a dozen taps off the dry voice at 4 to 60 ms (the first
    bounces off the nearest walls), spaced unevenly with alternating signs so they
    don't ring at one pitch. Late tail: Freeverb, eight parallel damped combs into
    four allpasses. The damping (a lowpass inside each comb's feedback) is what
    keeps it from ringing like a metal pipe: real rooms swallow highs faster than
    lows. (A feedback delay network was tried in its place and measured less
    smooth: tail flatness 0.28 against these combs' 0.34, worst echo repeat 0.21
    against 0.15.)

    A moved Pre-delay crossfades from the old taps to the new ones across the
    block, so dragging it doesn't click."""

    type = "reverb"
    name = "Reverb"
    description = "Room, hall or cave."
    params = (Param("size", "Size", 0, 1, 0.5),
              Param("tone", "Brightness", 1500, 12000, 5000, " Hz", 100),
              Param("mix", "Mix", 0, 1, 0.3),
              Param("predelay", "Pre-delay", 0, 100, 10, " ms", 1))

    COMBS = (1116, 1188, 1277, 1356, 1422, 1491, 1557, 1617)     # samples at 44.1 kHz
    ALLPASSES = (556, 441, 341, 225)
    EARLY = ((0.0043, 0.84), (0.0215, 0.5), (0.0225, -0.4), (0.0268, 0.38),
             (0.0270, -0.33), (0.0298, 0.32), (0.0458, 0.28), (0.0485, -0.25),
             (0.0572, 0.22), (0.0587, -0.2), (0.0595, 0.18), (0.0612, 0.17))
    EARLY_LEVEL = 0.35
    PRE_MAX_S = 0.1
    LIGHT_COMBS, LIGHT_ALLPASSES = 4, 2   # Use less CPU: half the reverb's delay lines


# ---- the Effects pop-up's own copies (features/voice/effectspopup.py): on top of whatever voice
# is on, kept when you change voice. A voice's Robot or Echo is its own card in Edit
# voice; these never show there, and run after the voice's effects
@register
class ExtraRobot(Robot):
    type = "extra_robot"
    extra = True


@register
class ExtraRadio(Radio):
    type = "extra_radio"
    extra = True


@register
class ExtraEcho(Echo):
    type = "extra_echo"
    extra = True


@register
class ExtraReverb(Reverb):
    type = "extra_reverb"
    extra = True


@register
class ExtraAutotune(PitchShift):
    """Autotune on top of any voice: the pitch effect with only its snap to notes,
    full on when it's added."""
    type = "extra_autotune"
    name = "Autotune"
    extra = True
    params = tuple(replace(q, default=1.0) if q.key == "tune" else q
                   for q in PitchShift.params)


@register
class ExtraBitCrush(BitCrush):
    type = "extra_bitcrush"
    extra = True
