"""What an Engine plays, read in a test.

Every Engine in the tests plays on the real native engine (tests/conftest.py). An output's
stream's callback sets its lane up; the lane mixes the sound and keeps each sound's place.
mix() runs one block of an output as its device would (the callback, then the lane, pulled
so no device is needed, makes that block), then what the UI's tick reads (native_tick).
Straight into the mic (main_direct), the send lane's block is the mic pump's instead.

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
    if out == "main" and e.main_direct:   # (no output callback: the pump plays it)
        return _pump(e, outdata, frames)
    if nat.device[lane] != "pulled":
        nat.pull(lane)
    e._cb_out(out, outdata, frames, None if status is _DIRECT else status)
    outdata[:frames] = nat.render(lane, frames)
    e.native_tick()   # (the UI's tick: where the lane left the sounds, its meters, a take)
    return outdata


def _pump(e, outdata: np.ndarray, frames: int) -> np.ndarray:
    """Straight into the mic, what's sent is played by the mic effect's feed thread (the
    native mic pump, through MicPumpLink), not by an output's callback: as it does."""
    from soundboard.audio.enginenative import MicPumpLink
    link = e.__dict__.get("_test_pump")
    starting = link is None
    if starting:
        link = e._test_pump = MicPumpLink(e)
    if not link.ok(starting):
        outdata[:frames] = 0
        return outdata
    if starting:   # (the pump, once it runs, has the lane heard)
        e.native.active(link.lane, True)
    outdata[:frames] = e.native.render(link.lane, frames)
    link.track(frames)
    e.native_tick()
    return outdata


def block(e, out: str, frames: int = 480) -> np.ndarray:
    """Output `out`'s next block, in a fresh array."""
    return mix(e, out, np.zeros((frames, 2), np.float32), frames)


def fresh_lanes(nat) -> None:
    """Every lane cleared (what any Engine played on them gone), each output's pulled and
    heard, its own 10 ms fade in played out on silence: as a device open a while, whose
    lane was on before the first sound. (All Engines share the DLL's lanes: a test making
    a second one calls this between them.)"""
    nat.close()
    for lane in LANES.values():
        nat.pull(lane)
        nat.active(lane, True)
        nat.render(lane, 480)
