"""Glitch: your voice stutters, skips and cuts out like a broken stream."""
from __future__ import annotations

from soundboard.voicefx import Effect, Param, register


@register
class Glitch(Effect):
    """Now and then, while you talk, the last moment of your voice is caught and
    played instead of you: repeated a few times (a stutter: "I-I-I-I"), backwards,
    sped up into a chirp, or not at all (a drop-out). Then your live voice comes
    back. Nothing waits for what's next, so it adds no delay.

    Each glitch fades in and out over EDGE_S, and so does every repeat of its
    slice, so it skips without clicking."""

    type = "glitch"
    name = "Glitch"
    description = "Your voice stutters, skips and cuts out like a broken stream."
    params = (Param("amount", "How often", 0, 1, 0.5, "", 0, ("rarely", "all the time")),
              Param("length", "Repeat length", 20, 250, 80, " ms", 5, ("short", "long")))

    MOST_PER_S = 4.0       # glitches a second at How often 100%, while you talk
    GATE = 0.004           # quieter than this is not talking
    EDGE_S = 0.002
    KEEP_S = 0.5           # the slice comes from the last this-long of your voice
    # what a glitch does: stutter, backwards, chirp, drop-out
    KINDS = ("stutter", "reverse", "chirp", "drop")
    ODDS = (0.55, 0.15, 0.15, 0.15)

