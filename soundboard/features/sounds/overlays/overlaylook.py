"""The in-game overlay's colours: the theme's, or the ones picked for it (a preset's own
first, then the ones for every preset), with words that stay readable on any of them.
The overlay's window and the Presets card in Settings paint with the same ones."""
from __future__ import annotations

from typing import TYPE_CHECKING

from soundboard.ui.kit.appearance import theme

if TYPE_CHECKING:
    from soundboard.features.sounds.overlays.overlay import Overlay

INKS = ("#ffffff", "#000000")   # words on a picked colour: whichever reads better


def _on(base: str) -> tuple[str, str]:
    """(words, quieter words) that read on `base`, 4.5:1 or better."""
    ink = max(INKS, key=lambda c: theme._contrast(c, base))
    quiet = theme.mix(base, ink, 0.78)
    return ink, quiet if theme._contrast(quiet, base) >= 4.5 else ink


def look(ov: Overlay) -> dict[str, str]:
    """panel (behind the tiles) and tile, each with its _hi (tile), _text, _muted, _edge."""
    T, (bg, tile) = theme.T, ov.colours()
    out = {"panel": T["bg"], "panel_text": T["text_hi"], "panel_muted": T["muted"],
           "panel_edge": T["border"], "tile": T["card"], "tile_hi": T["card_hi"],
           "tile_text": T["text_hi"], "tile_muted": T["muted"], "tile_edge": T["border"]}
    if bg:
        ink, quiet = _on(bg)
        out.update(panel=bg, panel_text=ink, panel_muted=quiet,
                   panel_edge=theme.mix(bg, ink, 0.25))
    if tile:
        ink, quiet = _on(tile)
        out.update(tile=tile, tile_hi=theme.mix(tile, ink, 0.12), tile_text=ink,
                   tile_muted=quiet, tile_edge=theme.mix(tile, ink, 0.25))
    return out
