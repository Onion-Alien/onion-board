"""The C++ steps of baking a sound's effects (engine/native/dsp/obdsp.cpp: ob_stretch_run and
the ob_bake_* calls): the keep-pitch stretch and the per-sample steps around a render
(int16 <-> float, gain and clip, the ramps where splices meet, a splice's volume line,
the effects' tail, a copied splice's fades). soundfx, sounds.stream and the splice panel
call these. Only the steps a trim, a cut or a volume needs (to_float, to_i16, scale, ramp)
have a numpy version, for a PC where Windows blocks the DLL: a sound cut to length plays
there too. The rest raises Missing.

Every call takes C-contiguous float32 (or int16) arrays and works on the array it's
given where it says "in place"."""
from __future__ import annotations

from ctypes import c_double, c_float, c_int, c_int64, c_void_p
from typing import Any

import numpy as np

from engine.dsp import nativedsp, volumeline

F32 = np.float32
_ready: Any = None


class Missing(nativedsp.Missing):
    """The audio maths library isn't there, or is older than this app."""


def _declare(lib) -> None:
    i64, vp, ci = c_int64, c_void_p, c_int
    for name, args, res in (
        ("ob_stretch_work", [ci], i64),
        ("ob_stretch_run", [vp, i64, vp, ci, i64, i64, ci, ci, vp, vp, vp, i64, vp, vp, i64,
                            i64, i64, vp, vp], ci),
        ("ob_bake_i16", [vp, vp, i64, c_float, ci], ci),
        ("ob_bake_to_i16", [vp, vp, i64], ci),
        ("ob_bake_scale", [vp, i64, c_float, ci], ci),
        ("ob_bake_ramp", [vp, i64, ci, i64, i64, ci], ci),
        ("ob_bake_line", [vp, i64, ci, vp, vp, vp, vp, ci, ci, c_double], ci),
        ("ob_bake_tail", [vp, i64, ci], i64),
        ("ob_bake_finite", [vp, i64], ci),
        ("ob_bake_mono", [vp, vp, i64], ci),
        ("ob_bake_fades", [vp, i64, ci, c_float, i64, i64], ci),
    ):
        f = getattr(lib, name)
        f.argtypes, f.restype = args, res


def lib():
    """The library with the baking calls declared (Missing when it can't bake)."""
    global _ready
    if _ready is not None:
        return _ready
    got = nativedsp.LIB
    if got is None:
        raise Missing(nativedsp.missing_words())
    try:
        _declare(got)
    except AttributeError as e:
        raise Missing(f"the audio maths library is out of date ({e}): reinstall Onion Board") \
            from None
    _ready = got
    return got


def _check(code: int) -> int:
    if code < 0:
        raise ValueError(f"native audio maths refused a call ({code})")
    return code


def _own(x: np.ndarray) -> np.ndarray:
    """x as a C-contiguous, writable float32 array (itself when it already is one)."""
    if x.dtype == F32 and x.flags.c_contiguous and x.flags.writeable:
        return x
    return np.array(x, F32, order="C")


def _ch(x: np.ndarray) -> int:
    return 1 if x.ndim == 1 else int(x.shape[1])


def to_float(x: np.ndarray, scale: bool = True) -> np.ndarray:
    """int16 audio as float32: scaled to [-1, 1] (x / 32767, as float32 maths), or the
    same numbers (scale=False). Float audio comes back as float32 (a new array)."""
    if x.dtype != np.int16:
        return np.array(x, F32)
    if nativedsp.LIB is None:
        return x.astype(F32) * F32(1 / 32767.0) if scale else x.astype(F32)
    src = np.ascontiguousarray(x)
    y = np.empty(src.shape, F32)
    _check(lib().ob_bake_i16(src.ctypes.data, y.ctypes.data, src.size, F32(1 / 32767.0),
                             int(scale)))
    return y


def to_i16(x: np.ndarray) -> np.ndarray:
    """float32 audio at int16's scale as int16: clipped to its range, rounded."""
    if nativedsp.LIB is None:
        return np.rint(np.clip(np.nan_to_num(x), -32768.0, 32767.0)).astype(np.int16)
    src = np.ascontiguousarray(x, F32)
    y = np.empty(src.shape, np.int16)
    _check(lib().ob_bake_to_i16(src.ctypes.data, y.ctypes.data, src.size))
    return y


def scale(x: np.ndarray, mul: float | np.floating | None = None,
          div: float | np.floating | None = None,
          clip: bool = False) -> np.ndarray:
    """x * mul, or x / div, then clipped to [-1, 1] when `clip`: in place on x when it's
    a writable float32 array, the result returned either way."""
    y = _own(x)
    mode = (1 if mul is not None else 0) | (2 if div is not None else 0) | (4 if clip else 0)
    if mode and y.size:
        g = mul if mul is not None else div
        if nativedsp.LIB is None:
            if mul is not None:
                y *= F32(mul)
            elif div is not None:
                y /= F32(div)
            return np.clip(y, -1.0, 1.0, out=y) if clip else y
        _check(lib().ob_bake_scale(y.ctypes.data, y.size, F32(1.0 if g is None else g), mode))
    return y


def _in_place(x: np.ndarray) -> None:
    if not (x.dtype == F32 and x.flags.c_contiguous and x.flags.writeable):
        raise ValueError("works in place: needs a writable, C-contiguous float32 array")


def ramp(x: np.ndarray, length: int, pos: int = 0, down: bool = False) -> None:
    """In place: the frames of x times np.linspace(0, 1, length, endpoint=False)[pos:]
    (rising from silence), or that ramp reversed (down: falling to it)."""
    _in_place(x)
    if len(x) and nativedsp.LIB is None:
        r = np.linspace(0, 1, int(length), endpoint=False)
        r = (r[::-1] if down else r)[int(pos):int(pos) + len(x)].astype(F32)
        x[:len(r)] *= r if x.ndim == 1 else r[:, None]
    elif len(x):
        _check(lib().ob_bake_ramp(x.ctypes.data, len(x), _ch(x), int(length), int(pos),
                                  int(down)))


def line(x: np.ndarray, pts, rate: int) -> None:
    """In place: the frames of x times a volume line's level (points already placed,
    volumeline.points) at each frame's time from x's start."""
    _in_place(x)
    if not len(x):
        return
    ts = np.array([p[0] for p in pts], np.float64)
    lv = np.array([p[1] for p in pts], np.float64)
    curved = np.array([1 if p[2] else 0 for p in pts[:-1]] + [0], np.int32)
    tab = volumeline.TAB
    tabs = np.zeros((len(pts), tab + 1), np.float64)
    for k, p in enumerate(pts[:-1]):
        if p[2]:   # (the table volumeline.shape reads: settings, made once)
            tabs[k] = (np.arange(tab + 1, dtype=np.float64) / tab) ** (
                2.0 ** (p[2] * volumeline.BEND))
    _check(lib().ob_bake_line(x.ctypes.data, len(x), _ch(x), ts.ctypes.data, lv.ctypes.data,
                              tabs.ctypes.data, curved.ctypes.data, len(pts), tab,
                              float(rate)))


def tail(x: np.ndarray, rate: int) -> int:
    """How much of an effects tail (stereo float32) to keep: where it falls silent; a
    noise bed cut there is faded out in place."""
    _in_place(x)
    return _check(lib().ob_bake_tail(x.ctypes.data, len(x), int(rate)))


def finite(x: np.ndarray) -> bool:
    """True when every sample of x is a finite number."""
    src = np.ascontiguousarray(x, F32)
    return bool(_check(lib().ob_bake_finite(src.ctypes.data, src.size)))


def mono(x: np.ndarray) -> np.ndarray:
    """Stereo float32 as mono: (L + R) / 2."""
    src = np.ascontiguousarray(x, F32)
    y = np.empty(len(src), F32)
    _check(lib().ob_bake_mono(src.ctypes.data, y.ctypes.data, len(src)))
    return y


def fades(x: np.ndarray, gain: float, k_in: int, k_out: int) -> np.ndarray:
    """A copied splice as it plays: times gain, faded in over k_in frames and out over
    k_out, clipped to [-1, 1] (in place when x is a writable float32 array)."""
    y = _own(x)
    if len(y):
        _check(lib().ob_bake_fades(y.ctypes.data, len(y), _ch(y), F32(gain), int(k_in),
                                   int(k_out)))
    return y


class Stretch:
    """One phase vocoder run (soundfx._stretch): its overlap-add, its state from one
    chunk of frames to the next and the memory the C++ works in."""

    def __init__(self, n_fft: int, hop: int, chunk: int):
        self.lib = lib()
        work = self.lib.ob_stretch_work(n_fft)
        if work < 0:
            raise ValueError(f"no stretch with frames of {n_fft}")
        self.n_fft, self.hop = n_fft, hop
        size = chunk * hop + n_fft
        self.acc = np.zeros((size, 2), np.float64)
        self.wacc = np.zeros(size, np.float64)
        self.state = np.zeros(2 + 2 * (n_fft // 2 + 1), np.float64)
        self.work = np.zeros(work, np.float64)
        self.out = np.empty((size, 2), F32)
        self.wrote = np.zeros(1, np.int64)
        # the Hann window (settings: made once)
        self.win = np.ascontiguousarray(np.hanning(n_fft + 1)[:-1].astype(F32))

    def run(self, span: np.ndarray, st: np.ndarray, c0: int, n_frames: int, lead: int,
            out_len: int) -> np.ndarray:
        """Frames starting at st (padded positions; span holds the input from st[0] on)
        into the overlap-add: the output that's final now (a view, valid until the next
        call)."""
        span = np.ascontiguousarray(span, F32)
        st = np.ascontiguousarray(st, np.int64)
        _check(self.lib.ob_stretch_run(
            span.ctypes.data, len(span), st.ctypes.data, len(st), c0, n_frames, self.n_fft,
            self.hop, self.win.ctypes.data, self.acc.ctypes.data, self.wacc.ctypes.data,
            len(self.wacc), self.state.ctypes.data, self.work.ctypes.data, len(self.work),
            lead, out_len, self.out.ctypes.data, self.wrote.ctypes.data))
        return self.out[:int(self.wrote[0])]
