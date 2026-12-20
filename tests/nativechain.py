"""Running audio through the native engine's chain in a test (native/engine/obengine.cpp):
a pulled lane, no device, fed block by block. The audio maths lives only in C++, so a
test of the EQ, a voice chat mode or the ducker runs it here and checks what comes out.
Needs the DLL built (scripts/buildtools/build_engine.py); `needs_dll` skips elsewhere."""
from __future__ import annotations

import numpy as np
import pytest

from soundboard.audio import eq as eqdesign
from soundboard.audio import nativeengine
from soundboard.mic import destination

RATE = nativeengine.RATE
LIBS = nativeengine.load() if nativeengine._path().is_file() else None
needs_dll = pytest.mark.skipif(LIBS is None, reason="obengine isn't built here")


class Lane:
    """One pulled, heard lane of a fresh engine: run(x, params) plays x through it."""

    def __init__(self, lane: int = nativeengine.LANE_HEAR):
        # (the test's own engine, tests/conftest.py, or a script's only one: the DLL's lanes
        # are shared, so a second engine would close the first one's)
        self.n = nativeengine.get()
        self.n.close(lane)
        self.lane = lane
        self.n.pull(lane)
        self.n.active(lane, True)
        self.n.render(lane, 480)   # (its 10 ms fade in, on silence)

    def run(self, x: np.ndarray, params: nativeengine.Params) -> np.ndarray:
        self.n.params(self.lane, params)
        if not len(x):
            return np.zeros((0, 2), np.float32)
        self.n.play(self.lane, np.ascontiguousarray(x, np.float32), 1.0)
        return self.n.render(self.lane, len(x))


def mono_params(**kw) -> nativeengine.Params:
    p = nativeengine.Params(**kw)
    coef, tune = nativeengine.mono_tune()
    p.mono_coef[:] = [float(c) for c in coef]
    p.mono_tune[:] = [float(t) for t in tune]
    return p


class EQ:
    """The engine's EQ on the sounds (Params.eq_sounds): process(x, gains), gains None or
    flat = off. Switched on, it fades in, as the engine's does."""

    def __init__(self, rate: int = RATE):
        assert rate == RATE, "the lanes run at nativeengine.RATE"
        self.lane = Lane()
        self.key, self._last = 0, None

    def process(self, x: np.ndarray, gains) -> np.ndarray:
        sos = eqdesign.design(gains, RATE) if gains is not None else None
        g = None if sos is None else tuple(gains)
        if g != self._last:
            self.key, self._last = self.key + 1, g
        p = nativeengine.Params(eq_sounds=int(sos is not None), eq_key=self.key,
                                eq=nativeengine.sos(sos))
        return self.lane.run(x, p)


class Processor:
    """A voice chat mode (destination.Dest) on what others hear: process(x, dest)."""

    def __init__(self, rate: int = RATE):
        assert rate == RATE, "the lanes run at nativeengine.RATE"
        self.lane = Lane(nativeengine.LANE_SEND)
        self.key, self._last = 0, None

    def process(self, x: np.ndarray, dest: destination.Dest) -> np.ndarray:
        on = dest is not None and dest.active
        if on and dest is not self._last:
            self.key, self._last = self.key + 1, dest
        if not on:
            return self.lane.run(x, mono_params(send_shape=1))
        lp, bp, cut, ceil = destination._designs(dest.bass > 0, dest.lowcut, dest.ceiling, RATE)
        p = mono_params(send_shape=1, dest_on=1, dest_key=self.key, bass=dest.bass,
                        comp=dest.comp, dest_mono=int(dest.mono), lp=nativeengine.sos(lp),
                        bp=nativeengine.sos(bp), cut=nativeengine.sos(cut),
                        ceil=nativeengine.sos(ceil))
        return self.lane.run(x, p)


def live_pitch(x: np.ndarray, semitones, block: int = 480) -> np.ndarray:
    """x through the sounds bus's live pitch (Params.pitch_st) on a lane, block by block;
    `semitones` is one value or one per block."""
    lane = Lane()
    n = len(x) // block
    sts = [semitones] * n if np.isscalar(semitones) else list(semitones)[:n]
    return np.concatenate([lane.run(x[i * block:(i + 1) * block],
                                    nativeengine.Params(pitch_st=float(st)))
                           for i, st in enumerate(sts)])
