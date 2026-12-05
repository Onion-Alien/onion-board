"""What an Engine plays, read in a test.

Every Engine in the tests plays on the real native engine (tests/conftest.py). An output's
stream only keeps time; its lane mixes the sound. mix() runs one block of an output as its
device would (the stream's callback: the lane set up as the output is now, every sound's
place moved on) and has the lane, pulled so no device is needed, make that block.

A test that takes the `reference_mixers` fixture has Python's block mixers instead
(soundboard/audio/reference) and no native engine: mix() then has them make the block."""
from __future__ import annotations

import numpy as np

from soundboard.audio.nativeengine import LANES

_DIRECT = object()   # (no status: the mixer itself, not the stream's callback around it)


def mix(e, out: str, outdata: np.ndarray, frames: int | None = None,
        status=_DIRECT) -> np.ndarray:
    """Output `out`'s next block into `outdata` (and returned). `status` (the device's
    flags, None for none) runs it through the stream's callback, which counts xruns and
    contains an error, as a device would."""
    frames = len(outdata) if frames is None else frames
    if e.native is None and hasattr(e, "_main"):   # (reference_mixers)
        if status is _DIRECT:
            {"main": e._main, "mon": e._mon, "obs": e._obs}[out](outdata, frames)
        else:
            e._cb_out(out, outdata, frames, status)
        return outdata
    nat = e.native
    lane = LANES[out]
    if nat.device[lane] != "pulled":
        nat.pull(lane)
    e._cb_out(out, outdata, frames, None if status is _DIRECT else status)
    outdata[:frames] = nat.render(lane, frames)
    return outdata
