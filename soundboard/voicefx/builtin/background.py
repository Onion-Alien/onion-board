"""Background: rain, wind, an engine, a crowd behind your voice (loops from voicefx.backdrop)."""
from __future__ import annotations

from soundboard.voicefx import Effect, Param, register


@register
class Background(Effect):
    """Bundled CC0 backgrounds behind your voice, read from worker-prepared loops.

    The audio callback only mixes samples. Missing or still-loading loops stay
    silent until Maker hands them over; there is no synthetic fallback.
    """

    type = "backdrop"
    name = "Background"
    description = "Rain, wind, an engine, a crowd, a spaceship or a fire behind your voice."
    params = (Param("rain", "Rain", 0, 1, 0, "", 0, ("off", "pouring")),
              Param("wind", "Wind", 0, 1, 0, "", 0, ("off", "gale")),
              Param("engine", "Engine hum", 0, 1, 0, "", 0, ("off", "loud")),
              Param("crowd", "Crowd", 0, 1, 0, "", 0, ("off", "packed")),
              Param("space", "Spaceship hum", 0, 1, 0, "", 0, ("off", "loud")),
              Param("fire", "Crackling fire", 0, 1, 0, "", 0, ("off", "roaring")),
              Param("window", "Rain on a window", 0, 1, 0, "", 0, ("off", "pouring")),
              Param("talk", "Only while I talk", 0, 1, 1, "", 1))

    LAYERS = ("rain", "wind", "engine", "crowd", "space", "fire", "window")
    OPEN_DB = -45
    HOLD_S = 0.4
    LEVEL = 0.08
    BED_RATE = 48000

    @classmethod
    def clean_extra(cls, cfg: dict) -> dict:
        from soundboard.voicefx import backdrop
        return backdrop.clean_extra(cfg)

