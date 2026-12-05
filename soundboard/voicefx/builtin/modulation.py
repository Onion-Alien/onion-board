"""Chorus, Flanger and Wobble: effects that sway the voice."""
from __future__ import annotations

from soundboard.voicefx import Effect, Param, register


@register
class Chorus(Effect):
    """Two to eight copies on slowly wandering delays, mixed with the original."""

    type = "chorus"
    name = "Chorus"
    description = "Doubled, wobbling voice: subtle shimmer to full alien warble."
    params = (Param("rate", "Speed", 0.1, 8, 1.0, " Hz", 0.1),
              Param("depth", "Depth", 0.5, 15, 4, " ms", 0.5),
              Param("mix", "Mix", 0, 1, 0.5),
              Param("voices", "Voices", 2, 8, 2, "", 1))

    MAX_MS = 20.0


@register
class Flanger(Effect):
    """The voice mixed with a copy on a short delay (1 to 7 ms) that sweeps up and
    down, with some of the output fed back in: the comb notches sweep through the
    voice (a jet, a pipe, under water). The feedback needs the output's own past, so
    the block runs in pieces no longer than the shortest delay; every piece's
    feedback is then already in the history."""

    type = "flanger"
    name = "Flanger"
    description = "Sweeping, jet-plane swirl, from gentle to under water."
    params = (Param("rate", "Speed", 0.05, 5, 0.3, " Hz", 0.05),
              Param("depth", "Depth", 0.2, 6, 3, " ms", 0.1),
              Param("feedback", "Feedback", 0, 0.9, 0.5, "", 0, ("none", "resonant")),
              Param("mix", "Mix", 0, 1, 0.5))

    MIN_MS, MAX_MS = 1.0, 8.0


@register
class Wobble(Effect):
    """Vibrato and tremolo: the pitch wobbles (the voice read off a delay that
    sways back and forth) and the volume wobbles, at one speed. Slow and deep is
    drunk or seasick; fast and shallow is an old film or a nervous voice."""

    type = "wobble"
    name = "Wobble"
    description = "Pitch and volume wobble: drunk, seasick, an old film."
    params = (Param("rate", "Speed", 0.3, 12, 5, " Hz", 0.1),
              Param("vibrato", "Vibrato", 0, 40, 2, " ms", 0.1, ("steady", "seasick")),
              Param("tremolo", "Tremolo", 0, 1, 0.3, "", 0, ("steady", "flutter")))

    MAX_MS = 42.0


@register
class Wah(Effect):
    """Sweeping resonant bandpass filter (Cytomic linear trapezoidal SVF) stepped on a
    fixed sample grid so the sweep stays smooth, unconditionally stable and identical
    regardless of the audio block size."""

    type = "wah"
    name = "Wah-wah"
    description = "Sweep a resonant filter across your voice."
    params = (Param("rate", "Speed", 0.3, 8, 2.2, " Hz", 0.1),
              Param("depth", "Depth", 0, 1, 0.85),
              Param("resonance", "Resonance", 1.5, 8, 4.0, "", 0.5, ("smooth", "sharp")),
              Param("mix", "Mix", 0, 1, 0.85))

    LO_HZ, HI_HZ = 350.0, 2400.0
    STEP = 32   # fixed sample grid between LFO filter updates (~0.67 ms at 48 kHz)

