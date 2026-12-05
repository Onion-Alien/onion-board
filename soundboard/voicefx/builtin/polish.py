"""Studio polish: de-ess, warmth and a ceiling. Runs last."""
from __future__ import annotations

from soundboard.voicefx import Effect, Param, register


@register
class Polish(Effect):
    """The last stage of a broadcast chain, after every other effect: a de-esser, a
    touch of warmth and a lookahead limiter.

    De-ess: the voice is split at 5 kHz (a Linkwitz-Riley pair: two matching
    second-order filters each way, so the two halves add back up flat; a plain
    highpass and "the rest" left most of an S in the rest), and whenever the top
    (the hiss of an S, T or SH) gets louder than the voice's recent level allows,
    only the top is turned down; the rest (the vowels) passes untouched, so it never
    dulls the voice. Read every 2 ms, instant on, 30 ms back off. "Recent level" is
    the rest's level with a slow fall (an S has no low end of its own to compare
    against).

    Warmth: a gentle tanh bend at 4x the rate (_Oversampled): soft odd harmonics on
    the loud parts, the way a tube stage adds body, with no aliasing fizz. Made up
    so a normal talking level stays where it was.

    Limiter: nothing passes the ceiling. The gain is worked out LOOK_S ahead on a
    copy of the signal while the signal itself waits that long, so the gain is
    already down when a peak arrives (no overshoot, no clip). Per sample: a running
    minimum over twice the lookahead, then a moving average over the lookahead,
    which is at or under the gain the peak needs at every sample (the window the
    average takes always contains the peak's minimum) and has no corners. A slow
    50 ms release rides under that, so a held loud note doesn't flutter."""

    type = "polish"
    name = "Studio polish"
    description = ("Tames harsh S sounds, adds warmth and keeps every peak under a "
                   "ceiling. Runs last.")
    params = (Param("deess", "De-ess", 0, 1, 0.5, "", 0, ("off", "strong")),
              Param("warmth", "Warmth", 0, 1, 0.3, "", 0, ("clean", "warm")),
              Param("ceiling", "Ceiling", -12, 0, -1, " dB", 0.5))

    SPLIT_HZ = 5000.0
    DEESS_CHUNK_S, DEESS_RELEASE_S = 0.002, 0.03
    DEESS_FLOOR, DEESS_GATE = 0.25, 10 ** (-45 / 20)   # most it cuts; quietest top it reads
    LEVEL_RISE_S, LEVEL_FALL_S = 0.005, 0.3            # the recent-level tracker
    WARM_REF = 0.3                                     # a normal talking peak, kept level
    LOOK_S, RELEASE_S = 0.0015, 0.05

