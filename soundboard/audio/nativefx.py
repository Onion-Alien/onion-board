"""The engine's C++ live effects and ducker (native/engine/obengine.cpp) on Python's own
thread: livefx.LiveFx over a whole sound (a Save's bake, the start-up warm-up) and
sendfx.Ducker (a recording of your voice over what's playing). The same code the sounds bus
runs live, so a baked sound and the live one are made by the same maths.

Both need the native playback engine (nativeengine.get()); without it nothing plays anyway,
and these raise NativeMissing. The Python they replace is the tests' reference
(soundboard.audio.reference.mixlegacy)."""
from __future__ import annotations

import ctypes
from ctypes import c_double, c_int, c_int64, c_void_p
from typing import Any

import numpy as np

from soundboard.audio import nativeengine

F32 = np.float32
RATE = nativeengine.RATE


class NativeMissing(RuntimeError):
    """The native playback engine (or this part of it) isn't there."""


_lib: Any = None


def lib() -> Any:
    """The engine DLL holding Python's lock, with these calls declared. Raises NativeMissing."""
    global _lib
    if _lib is None:
        eng = nativeengine.get()
        if eng is None:
            raise NativeMissing("the native playback engine isn't loaded")
        hold, vp, i64 = eng.hold, c_void_p, c_int64
        try:
            for name, args, res in (
                ("ob_fx_new", [vp, vp, vp, c_double], vp),
                ("ob_fx_free", [vp], None),
                ("ob_fx_run", [vp, vp, vp, vp, i64, c_int], c_int),
                ("ob_fx_flush", [vp], None),
                ("ob_fx_state", [vp, vp], c_int),
                ("ob_duck", [vp, vp, i64, i64, c_int, c_double, c_int, vp], c_int),
            ):
                fn = getattr(hold, name)
                fn.argtypes, fn.restype = args, res
        except AttributeError as ex:   # an engine built before these calls
            raise NativeMissing(f"the native playback engine is too old: {ex}") from ex
        _lib = hold
    return _lib


_FIXED: tuple | None = None


def _fixed() -> tuple:
    """The live effects' filters that never move: Echo's 7 kHz tone, Reverb's 150 Hz
    highpass and _Oversampled's lowpass taps (as the sounds bus gets them)."""
    global _FIXED
    if _FIXED is None:
        from soundboard.audio.dsp import butter
        from soundboard.voicefx.builtin.parts import _Oversampled, _one_pole_lowpass
        taps = np.ascontiguousarray(_Oversampled(RATE).h, F32)
        _FIXED = (nativeengine.sos(_one_pole_lowpass(7000, RATE)),
                  nativeengine.sos(butter(2, 150, btype="high", fs=RATE).astype(F32)), taps)
    return _FIXED


class LiveFx:
    """livefx.LiveFx in C++: the Effects knobs (bass, treble, muffle, distortion, echo,
    reverb, volume) on stereo float32 blocks at RATE. `fx`: a sound's own knobs it starts
    with (its volume from the first sample, not glided to)."""

    REST = True    # may rest on silence (False: every block runs, to compare against)

    def __init__(self, rate: int = RATE, fx: dict | None = None):
        from soundboard.audio import livefx
        if int(rate) != RATE:
            raise ValueError(f"the live effects run at {RATE} Hz, not {rate}")
        self.rate = RATE
        self._lib = lib()
        echo_lp, rev_hp, taps = _fixed()
        vol = float((fx or {}).get(livefx.VOLUME.key, livefx.VOLUME.default)) / 100.0
        h = self._lib.ob_fx_new(ctypes.byref(echo_lp), ctypes.byref(rev_hp), taps.ctypes.data,
                                vol)
        if not h:
            raise MemoryError("no memory for the live effects")
        self._h = h
        self._set = nativeengine.FxSet()
        self._set_of: dict | None = None
        self._shelf: tuple | None = None   # the shelf knobs its design is for
        self._shelf_key = 0
        self._crunch: float | None = None

    def __del__(self):
        h, self._h = getattr(self, "_h", None), None
        if h:
            self._lib.ob_fx_free(h)

    def _fill(self, fx: dict) -> Any:
        """fx (a livefx.clean dict) into the FxSet, its filters designed as LiveFx does."""
        if fx == self._set_of:
            return self._set
        from soundboard.audio import livefx
        from soundboard.voicefx.builtin.parts import _one_pole_lowpass
        f = self._set
        knobs = tuple(float(fx.get(q.key, 0.0)) for q in livefx.PARAMS)
        f.k[:] = knobs
        f.volume = float(fx.get(livefx.VOLUME.key, livefx.VOLUME.default)) / 100.0
        f.on = int(bool(fx))
        if knobs[:3] != self._shelf:   # a new design: crossfaded to
            self._shelf = knobs[:3]
            self._shelf_key += 1
            f.shelf_key = self._shelf_key
            f.shelf = nativeengine.sos(livefx._Shelf(RATE).design(*knobs[:3]))
        a = knobs[5]
        if a and a != self._crunch:
            self._crunch = a
            f.crunch_lp = nativeengine.sos(_one_pole_lowpass(9000 - 3000 * a, RATE))
        self._set_of = dict(fx)
        return f

    def process(self, x: np.ndarray, fx: dict) -> np.ndarray:
        """x ((n, 2) float32) through the effects at knobs `fx`; x itself when resting."""
        s = self._fill(fx)
        x = np.ascontiguousarray(x, F32)
        if x.ndim != 2 or x.shape[1] != 2:
            raise ValueError("the live effects take stereo blocks")
        y = np.empty_like(x)
        r = self._lib.ob_fx_run(self._h, ctypes.byref(s), x.ctypes.data, y.ctypes.data, len(x),
                                1 if self.REST else 0)
        if r < 0:
            raise ValueError("the live effects refused the block")
        return y if r else x

    def flush(self):
        """Stop all: the echo and reverb tails fade out, then every effect starts over."""
        self._lib.ob_fx_flush(self._h)

    @property
    def idle(self) -> bool:
        """Nothing on, nothing fading: audio passes straight through."""
        return bool(self._lib.ob_fx_state(self._h, None) & 1)

    def resting(self, fx: dict) -> bool:
        """Zeros in would give zeros out and change nothing, with these knobs."""
        return bool(self._lib.ob_fx_state(self._h, ctypes.byref(self._fill(fx))) & 2)


class Ducker:
    """sendfx.Ducker in C++: lowers the sounds while the mic hears you talk."""

    def __init__(self, rate: int):
        self.rate = int(rate)
        self._lib = lib()
        self._st = np.array([-60.0, 0.0, 0.0, 0.0, 0.0])   # floor, gain, held, heard, talking
        self._g = np.empty(0, F32)

    floor_db = property(lambda self: float(self._st[0]))
    gain_db = property(lambda self: float(self._st[1]))
    held = property(lambda self: float(self._st[2]))
    heard = property(lambda self: bool(self._st[3]))
    talking = property(lambda self: bool(self._st[4]))

    def process(self, mic: np.ndarray | None, n: int, depth_db: float,
                ramp: bool = True) -> np.ndarray | float:
        """The gain for the sounds bus this block: a float 1.0 when there's nothing to
        do, else an (n, 1) ramp, or (1, 1) when the gain holds still. `mic` is this
        block of the mic as sent, or None. Not `ramp`: only kept moving, 1.0."""
        m = 0
        at = None
        if mic is not None and len(mic):
            mic = np.ascontiguousarray(mic, F32)
            m, at = mic.size, mic.ctypes.data
        if len(self._g) < max(n, 1):
            self._g = np.empty(max(n, 1), F32)
        r = self._lib.ob_duck(self._st.ctypes.data, at, m, int(n), self.rate, float(depth_db),
                              1 if ramp else 0, self._g.ctypes.data)
        if r < 0:
            raise ValueError("the ducker refused the block")
        if r == 0:
            return 1.0
        if r == 1:
            return self._g[:1].reshape(1, 1).copy()
        return self._g[:n].copy()[:, None]


__all__ = ["Ducker", "LiveFx", "NativeMissing", "RATE", "lib"]
