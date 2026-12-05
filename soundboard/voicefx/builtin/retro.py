"""Bit crusher: your voice through an old game console's sound chip."""
from __future__ import annotations

from soundboard.voicefx import Effect, Param, register


@register
class BitCrush(Effect):
    """Fewer bits (each sample rounded to one of 2^bits steps) and a lower sample rate
    (each sample held until the next one at the new rate is due): the gritty, buzzy
    sound of 8-bit consoles. Works sample by sample, so it adds no delay.

    The hold's phase is a fraction carried from block to block, on a grid of
    1/2^20 so the sums are exact and the result doesn't depend on the block size.
    Bits, rate and mix glide across a block when a slider moves."""

    type = "bitcrush"
    name = "Bit crusher"
    description = "Fewer bits and a lower sample rate: an old game console."
    params = (Param("bits", "Bits", 2, 16, 8, "", 1),
              Param("rate", "Sample rate", 1000, 24000, 8000, " Hz", 100),
              Param("mix", "Mix", 0, 1, 1))

    GRID = float(1 << 20)    # the hold's phase steps are multiples of 1/GRID

