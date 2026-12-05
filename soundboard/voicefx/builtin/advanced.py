"""Optional finishing controls for custom voices. Existing voices leave these off."""
from __future__ import annotations

from soundboard.voicefx import Effect, Param, native, register


@register
class VoiceEqualizer(Effect):
    type = "voice_eq"
    name = "Parametric equalizer"
    description = "Shape three bands of your voice, with a frequency, gain and width for each."
    params = tuple(q for i, hz in enumerate((180, 1200, 4500), 1) for q in (
        Param(f"freq{i}", f"Band {i} frequency", 40, 16000, hz, " Hz", 10),
        Param(f"gain{i}", f"Band {i} gain", -12, 12, 0, " dB", 0.5),
        Param(f"q{i}", f"Band {i} width", 0.2, 8, 1, " Q", 0.1,
              ("wide", "narrow"))))


@register
class VoiceOutput(Effect):
    type = "voice_output"
    name = "Voice blend & output"
    description = "Blend your original voice with the effects and set the final volume."
    params = (Param("mix", "Effect amount", 0, 1, 1, "", 0,
                    ("original", "fully effected")),
              Param("level", "Output level", -24, 6, 0, " dB", 0.5))

    def run(self, x, rate):
        return x   # (it works at the chain's end: finish)

    def finish(self, dry, wet, rate, latency):
        """The effects' `wet` blended with your `dry` voice (held back `latency` seconds
        to line up with it), at the output level: in C++."""
        return native.twin_of(self).finish(self, dry, wet, latency)

