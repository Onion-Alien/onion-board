"""The C++ audio maths (engine/native/dsp/obdsp.cpp): `LIB` and `HOLD`, None when it isn't there.

`LIB` releases Python's lock for the call, `HOLD` keeps it. Waiting to get the lock back
can cost more than a short filter does (another thread may hold it for a whole switch
interval), so calls that take a few microseconds hold it, and only a long one lets go.

There's no Python version of its filters to fall back on: without it dsp's filters raise
(need()), so effects can't be added to a sound. Sounds, the mic and the voices still
play: they run in the engine's own DLL (nativeengine). It's missing on a damaged install,
which the app offers to repair, and where Windows blocks it (`blocked`). From source,
tools/buildtools/build_dsp.py builds it (the tests do that themselves, tests/conftest.py)."""
from __future__ import annotations

import ctypes
import logging
import re
import sys
from ctypes import c_double, c_float, c_int, c_int64, c_void_p
from pathlib import Path
from typing import Any

import numpy as np

log = logging.getLogger(__name__)

ABI = 8
NAME = "obdsp.dll" if sys.platform == "win32" else "libobdsp.so"

# a filter over fewer samples times sections than this holds the lock (see above)
RELEASE_FROM = 16384


def _path() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "dsp" / NAME
    return Path(__file__).resolve().parents[2] / "build" / "dsp" / NAME


def fault(path: Path, ex: Exception) -> str:
    """Why a DLL of ours at `path` didn't load, as one safe word for the usage count:
    `missing` (no file: an antivirus took it, a half-done update), `err-126` (something it
    needs isn't there), another Windows error (`err-5` refused, `err-4551` blocked by a
    policy), or, when it loaded but wasn't usable: `abi-6` (it's another release's),
    `settings-size` (the engine's settings block differs), `no-ob-fir` (a function is
    missing), `crash-access-violation` (a call into it crashed), else `other`. Only words
    we made: never the message itself."""
    # the built app's ctypes (PyInstaller's) raises an error of its own with no number:
    # Windows' is the one it came from
    if isinstance(ex.__cause__, OSError):
        ex = ex.__cause__
    num = getattr(ex, "winerror", None)
    if num:   # (a policy's, 0xC0E90002, comes as a negative number)
        return f"err-{num & 0xFFFFFFFF}"
    if not path.exists():
        return "missing"
    if isinstance(ex, FileNotFoundError):
        return "err-126"
    text = str(ex)
    if m := re.match(r"it's version (-?\d{1,9}),", text):   # _load / nativeengine.load
        return f"abi-{m.group(1)}"
    if "settings block" in text:
        return "settings-size"
    if isinstance(ex, AttributeError):   # ctypes: "function 'ob_fir' not found"
        m = re.search(r"function '(\w{1,50})' not found", text)
        return "no-" + m.group(1).replace("_", "-") if m else "no-function"
    if m := re.match(r"exception(?::| code) (.{1,80})", text):   # ctypes: the call crashed
        words = re.split(r" (?:reading|writing|executing|at) ", m.group(1))[0]
        return "crash-" + "-".join(re.findall(r"[a-z0-9]+", words.lower())[:4])
    return "other"


# Windows' own words for "not allowed to run here": Smart App Control or a policy (4551,
# 0xC0E90002), the PC's rules (1260), its antivirus (225). A new copy is blocked the same.
BLOCKED_SAYS = "Windows blocked a part of Onion Board"
BLOCKED = frozenset(("err-4551", "err-3236495362", "err-1260", "err-225"))


def blocked(why: str) -> bool:
    """`why` (a fault()) is Windows refusing the file, not a missing or damaged one."""
    return why in BLOCKED


def _declare(lib):
    i64, vp, ci = c_int64, c_void_p, c_int
    for name, args, res in (
        ("ob_abi", [], ci),
        ("ob_sos", [vp, ci, ci, vp, vp, ci, i64, i64, vp], ci),
        ("ob_tf", [vp, vp, ci, vp, vp, ci, i64, i64, vp], ci),
        ("ob_echo", [vp, i64, vp, vp, vp, i64, c_float, c_float, vp, ci, vp], ci),
        ("ob_smartmono", [vp, vp, vp, c_double, c_double, c_double, c_double, vp, vp, i64, vp],
         ci),
        ("ob_harmonics", [vp, i64, ci, vp, vp, vp], ci),
        ("ob_cubic", [vp, i64, ci, c_double, c_double, i64, i64, c_float, ci, vp], ci),
        ("ob_ring_cubic", [vp, i64, ci, i64, i64, vp, i64, i64, vp], ci),
        ("ob_send_limiter_work", [ci, ci, i64], i64),
        ("ob_send_limiter", [vp, vp, i64, ci, ci, c_float, c_double, vp, vp, vp, vp, vp, vp], ci),
        ("ob_leveler", [vp, vp, i64, ci, ci, vp, vp], ci),
        ("ob_reverb_bytes", [ci], i64),
        ("ob_reverb_init", [vp, i64, ci, ci, vp], ci),
        ("ob_reverb_run", [vp, i64, vp, vp, i64, c_double, c_double, ci, c_float, ci, ci], ci),
        ("ob_reverb_rung_out", [vp, i64, c_float], ci),
        ("ob_tidy_levels", [vp, i64, vp, i64, vp], ci),
        ("ob_tidy_gate", [vp, vp, i64, vp, i64, vp, vp, vp, i64, vp, vp, c_double, ci], ci),
        ("ob_bitcrush", [vp, vp, i64, vp, vp, c_double, vp, c_float, vp, c_float, vp], ci),
        ("ob_chorus", [vp, i64, vp, vp, i64, vp, c_double, c_double, vp, c_double, c_float], ci),
        ("ob_wobble", [vp, i64, vp, vp, i64, vp, c_double, c_double, vp, c_double, vp], ci),
        ("ob_vocoder", [vp, vp, i64, vp, i64, vp, c_double, c_double, c_double, vp, vp, ci, ci,
                        vp, vp, vp], ci),
        ("ob_shaper", [vp, ci, ci, vp, vp, vp, vp, i64, ci, c_double, c_double, c_double,
                       c_double], ci),
        ("ob_deess", [vp, vp, vp, i64, ci, ci, vp, vp] + [c_double] * 7, ci),
        ("ob_limiter", [vp, vp, i64, ci, c_double, ci, c_double, c_double, vp, vp, vp, vp, vp,
                        i64], ci),
        ("ob_buzz", [i64, ci, ci, vp, vp, ci, vp, vp, vp, ci, ci, vp, vp, vp, vp, c_float,
                     c_float, vp], ci),
        ("ob_fir", [vp, i64, ci, vp, ci, vp], ci),
        ("ob_fir_some", [vp, i64, vp, ci, i64, i64, vp], ci),
        ("ob_running_min", [vp, ci, i64, i64, vp], ci),
        ("ob_hermite", [vp, vp, vp, vp, ci, vp, ci, i64, vp], ci),
    ):
        f = getattr(lib, name)
        f.argtypes, f.restype = args, res


FAULT = ""   # fault(), when it didn't load


def _load():
    global FAULT
    path = _path()
    try:
        lib, hold = ctypes.CDLL(str(path)), ctypes.PyDLL(str(path))
        _declare(lib)
        _declare(hold)
        if lib.ob_abi() != ABI:
            raise OSError(f"it's version {lib.ob_abi()}, this app needs {ABI}")
    except (OSError, AttributeError) as ex:
        FAULT = fault(path, ex)
        # (counted with its reason by usage.audio_dlls, not as a log line too)
        log.error("native audio maths not loaded (%s): no effects added to sounds until "
                  "it's there (from source: tools/buildtools/build_dsp.py)", ex,
                  extra={"counted": True})
        return None, None
    return lib, hold


LIB: Any
HOLD: Any
LIB, HOLD = _load()


class Missing(RuntimeError):
    """The DLL isn't loaded, so there's nothing to run the samples."""


def missing_words() -> str:
    """Why there's no audio maths, for what needed it to raise (errors.describe says a
    blocked one in the app's language)."""
    if blocked(FAULT):
        return BLOCKED_SAYS
    return (f"the audio maths ({NAME}) isn't loaded: reinstall Onion Board, or "
            "from source run tools/buildtools/build_dsp.py")


def need() -> None:
    """Raise Missing unless the DLL is loaded."""
    if LIB is None:
        raise Missing(missing_words())


def check(code: int) -> None:
    """A bad call changed nothing, but its block has no output: never carry on with it."""
    if code < 0:
        raise ValueError(f"native audio maths refused a call ({code})")


class Iir:
    """Drop-in for dsp._Plan: filters rows of samples, with the same state layout."""

    __slots__ = ("c", "b", "a", "F", "sections", "S", "D", "at")
    c: Any
    b: Any
    a: Any

    def __init__(self, sos: np.ndarray | None = None, tf: tuple[Any, Any] = (None, None)):
        if sos is not None:         # (filters, sections, 6)
            self.F, self.sections = sos.shape[:2]
            self.c = np.ascontiguousarray(
                (sos / sos[:, :, 3:4])[:, :, [0, 1, 2, 4, 5]], np.float64)
            self.S = 2 * self.sections
            self.b = self.a = None
        else:                       # (b, a), the same length, divided by a[0]
            b, a = tf
            self.F, self.sections, self.c = 1, 0, None
            self.b = np.ascontiguousarray(b, np.float64)
            self.a = np.ascontiguousarray(a[1:], np.float64)
            self.S = len(a) - 1
        self.D = range(self.F)      # (only its length is read)
        self.at = self.c.ctypes.data if self.c is not None else 0

    def step(self, x: np.ndarray, s: np.ndarray, at: int) -> np.ndarray:
        """run() for a cascade (sos) with the state moved on in place, for a stream that
        runs block after block: no copy of it, no addresses looked up but x's and y's.
        s: (F, M, S) C-contiguous float64 that the caller owns, at: s.ctypes.data."""
        m, n = x.shape
        y = np.empty((self.F, m, n), x.dtype)
        lib = LIB if n * m * self.F * self.sections >= RELEASE_FROM else HOLD
        check(lib.ob_sos(self.at, self.F, self.sections, x.ctypes.data, y.ctypes.data,
                         x.itemsize, m, n, at))
        return y

    def run(self, x: np.ndarray, s: np.ndarray):
        """x (M, n) contiguous float32 or float64; state s (F, M, S) float64 ->
        (y (F, M, n), new state). The caller's `s` is left as it was."""
        m, n = x.shape
        y = np.empty((self.F, m, n), x.dtype)
        s = s.copy()
        if not n or not m:
            return y, s
        lib = LIB if n * m * self.F * max(self.sections, 1) >= RELEASE_FROM else HOLD
        if self.c is not None:
            r = lib.ob_sos(self.c.ctypes.data, self.F, self.sections, x.ctypes.data,
                           y.ctypes.data, x.itemsize, m, n, s.ctypes.data)
        else:
            r = lib.ob_tf(self.b.ctypes.data, self.a.ctypes.data, self.S, x.ctypes.data,
                          y.ctypes.data, x.itemsize, m, n, s.ctypes.data)
        check(r)
        return y, s


class Reverb:
    """The state block of one reverb channel (obdsp.cpp's Reverb), freed with this object."""

    __slots__ = ("mem", "bytes", "at")

    def __init__(self, rate: int, pre: int, hp: np.ndarray):
        self.bytes = int(LIB.ob_reverb_bytes(rate))
        check(self.bytes)
        self.mem = np.zeros(self.bytes // 8 + 1, np.float64)
        self.at = self.mem.ctypes.data
        row = np.ascontiguousarray((hp[0] / hp[0][3])[[0, 1, 2, 4, 5]], np.float64)
        check(HOLD.ob_reverb_init(self.at, self.bytes, rate, pre, row.ctypes.data))

    def run(self, x: np.ndarray, g: float, a: float, pre: int, mix: float,
            combs: int, aps: int) -> np.ndarray:
        x = np.ascontiguousarray(x, np.float32)
        y = np.empty(len(x), np.float32)
        check(LIB.ob_reverb_run(self.at, self.bytes, x.ctypes.data, y.ctypes.data, len(x),
                                g, a, pre, mix, combs, aps))
        return y

    def rung_out(self, floor: float) -> bool:
        r = HOLD.ob_reverb_rung_out(self.at, self.bytes, floor)
        check(r)
        return bool(r)


def echo(line: np.ndarray, at: int, x: np.ndarray, y: np.ndarray, mix: float, fb: float,
         sos: np.ndarray | None, z: np.ndarray | None) -> int:
    """Echo's steady stretch: y gets the output; returns the line's new oldest sample."""
    pos = c_int64(at)
    check(HOLD.ob_echo(line.ctypes.data, len(line), ctypes.addressof(pos), x.ctypes.data,
                       y.ctypes.data, len(x), mix, fb, None if sos is None else sos.ctypes.data,
                       0 if sos is None else len(sos), None if z is None else z.ctypes.data))
    return pos.value


def cubic(src: np.ndarray, pos0: float, step: float, off: int, n: int,
          dst: np.ndarray | None = None, g: float = 1.0) -> np.ndarray:
    """dsp.hermite read from `src` ((len,) or (len, ch) float32) at pos0 + step * k for
    k < n, from frames floor(pos) + off - 1 .. + 2. With `dst` the frames are added to
    it times `g`; without, a new array gets them."""
    src = np.ascontiguousarray(src, np.float32)
    ch = src.shape[1] if src.ndim == 2 else 1
    add = dst is not None
    if dst is None:
        dst = np.empty((n,) + src.shape[1:], np.float32)
    elif not (dst.flags.c_contiguous and dst.dtype == np.float32 and len(dst) >= n
              and dst.shape[1:] == src.shape[1:]):
        raise ValueError("cubic: dst must be contiguous float32 shaped like src")
    check(HOLD.ob_cubic(src.ctypes.data, len(src), ch, float(pos0), float(step), int(off),
                        int(n), float(g), int(add), dst.ctypes.data))
    return dst


def ring_cubic(buf: np.ndarray, r: int, avail: int, last: np.ndarray, m: int,
               n: int) -> np.ndarray:
    """Ring.read's stretch of m frames to n, read straight from the ring `buf` ((cap, ch)
    float32) at read position r: frames [last, buf[r], buf[r + 1], ...], wrapping at the
    end, the last of the first `avail` repeating past them."""
    out = np.empty((n, buf.shape[1]), np.float32)
    check(HOLD.ob_ring_cubic(buf.ctypes.data, len(buf), buf.shape[1], r, avail,
                             last.ctypes.data, m, n, out.ctypes.data))
    return out


class Limiter:
    """sendfx.Limiter's slow path. Its state lives here, at fixed addresses (finding an
    array's address costs about a microsecond a call): need (2 * la), box (la), fhist
    (hold - 1) and delay ((la, 2)), views of one array, updated in place by each call."""

    __slots__ = ("la", "hold", "need", "box", "fhist", "delay", "env", "work", "wn", "_at")

    def __init__(self, la: int, hold: int):
        self.la, self.hold = la, hold
        mem = np.ones(5 * la + hold - 1, np.float32)
        self.need = mem[:2 * la]
        self.box = mem[2 * la:3 * la]
        self.fhist = mem[3 * la:3 * la + hold - 1]
        self.delay = mem[3 * la + hold - 1:].reshape(la, 2)
        self.delay[:] = 0.0
        self.env = np.zeros(2)
        self.work = np.empty(0, np.float32)
        self.wn = -1   # the block size `work` was sized for
        self._at = [a.ctypes.data for a in (self.need, self.box, self.fhist, self.delay,
                                            self.env)] + [0]

    def run(self, x: np.ndarray, ceiling: float, rel: float,
            env_db: float) -> tuple[np.ndarray, float, float]:
        """-> (out, the released gain at the last sample, the block's deepest cut), dB."""
        n = len(x)
        x = np.ascontiguousarray(x, np.float32)
        if n != self.wn:
            size = HOLD.ob_send_limiter_work(self.la, self.hold, n)
            check(size)
            if len(self.work) < size:
                self.work = np.empty(size, np.float32)
                self._at[5] = self.work.ctypes.data
            self.wn = n
        out = np.empty((n, 2), np.float32)
        env = self.env
        env[0] = env_db
        need, box, fhist, delay, at_env, work = self._at
        check(HOLD.ob_send_limiter(x.ctypes.data, out.ctypes.data, n, self.la, self.hold, ceiling,
                                   rel, need, box, fhist, delay, at_env, work))
        return out, float(env[0]), float(env[1])


def leveler(x: np.ndarray, rate: int, state: int, tune: int) -> np.ndarray:
    """sendfx.VoiceLeveler's block: x levelled (x itself when there's nothing to do).
    state, tune: the addresses of its 8 and 9 doubles (ob_leveler)."""
    x = np.ascontiguousarray(x, np.float32)
    y = np.empty_like(x)
    r = HOLD.ob_leveler(x.ctypes.data, y.ctypes.data, len(x), x.shape[1] if x.ndim == 2 else 1,
                        rate, state, tune)
    check(r)
    return y if r else x


class SmartMono:
    """sendfx.SmartMono's state, and its one call."""

    __slots__ = ("c", "fstate", "bands", "work", "tune")

    def __init__(self, bank: np.ndarray, flip: float, unflip: float, max_gain: float):
        self.c = np.ascontiguousarray((bank / bank[:, :, 3:4])[:, :, [0, 1, 2, 4, 5]], np.float64)
        self.fstate = np.zeros((4, 2, 8))
        self.bands = np.zeros((3, 5))
        self.bands[:, 3:] = 1.0      # polarity +, gain 1
        self.work = np.empty(0)
        self.tune = (flip, unflip, max_gain)

    def run(self, x: np.ndarray, k: float) -> np.ndarray:
        n = len(x)
        x = np.ascontiguousarray(x, np.float32)
        out = np.empty((n, 2), np.float32)
        if len(self.work) < 10 * n:
            self.work = np.empty(10 * n)
        lib = LIB if n >= RELEASE_FROM // 16 else HOLD
        check(lib.ob_smartmono(self.c.ctypes.data, self.fstate.ctypes.data, self.bands.ctypes.data,
                               k, *self.tune, x.ctypes.data, out.ctypes.data, n,
                               self.work.ctypes.data))
        return out


def harmonics(ph: np.ndarray, old: np.ndarray, amps: np.ndarray) -> np.ndarray:
    """Harmonics 1.. of the phases, each gliding from old[k] to amps[k] over the block."""
    ph = np.ascontiguousarray(ph, np.float64)
    old = np.ascontiguousarray(old, np.float64)
    amps = np.ascontiguousarray(amps, np.float64)
    wave = np.empty(len(ph))
    check(HOLD.ob_harmonics(ph.ctypes.data, len(ph), len(amps), old.ctypes.data, amps.ctypes.data,
                            wave.ctypes.data))
    return wave



_char, _addressof = ctypes.c_char, ctypes.addressof


def addr(a: np.ndarray) -> int:
    """A C-contiguous array's address: a.ctypes.data at a third of its cost (that's ~1 µs,
    a lot next to a call of a few)."""
    try:
        return _addressof(_char.from_buffer(a))
    except (TypeError, ValueError, BufferError):   # (read-only, or empty)
        return a.ctypes.data


class TidyGate:
    """cleanmic.Tidy's gate: its state (g, open, held, peak_db, floor_db, open_db), the
    last 1.5 s of (seconds, quietest dB) a block, and its two calls, numpy's log10 between."""

    __slots__ = ("st", "hist", "count", "lv", "db", "at")

    def __init__(self, g: float, open_: bool, held: float, peak_db: float, floor_db: float,
                 open_db: float):
        self.st = np.array([g, float(open_), held, peak_db, floor_db, open_db])
        self.count = np.zeros(1, np.int64)
        self._room(256, 8)

    def _room(self, entries: int, pieces: int) -> None:
        old = getattr(self, "hist", None)
        self.hist = np.zeros((entries, 2))
        if old is not None:
            self.hist[:len(old)] = old
        self.lv = np.empty(pieces, np.float32)
        self.db = np.empty(pieces, np.float32)
        self.at = (self.st.ctypes.data, self.count.ctypes.data, self.hist.ctypes.data,
                   self.lv.ctypes.data, self.db.ctypes.data)

    def run(self, x: np.ndarray, pieces: int, edges: int, decay: int, sense: float | None,
            gate: bool) -> np.ndarray:
        """x: float32, contiguous; edges, decay: the addresses of cleanmic._pieces' arrays."""
        n = len(x)
        if self.count[0] + 1 >= len(self.hist) or pieces > len(self.lv):
            self._room(max(len(self.hist), self.count[0] + 2) * 2, max(len(self.lv), pieces))
        st, count, hist, lv, db = self.at
        xa = addr(x)
        check(HOLD.ob_tidy_levels(xa, n, edges, pieces, lv))
        out = self.db[:pieces]
        np.log10(self.lv[:pieces], out=out)
        np.multiply(out, 20, out=out)
        y = np.empty(n, np.float32)
        check(HOLD.ob_tidy_gate(xa, addr(y), n, edges, pieces, db, decay, hist, len(self.hist),
                                count, st, float("nan") if sense is None else sense,
                                1 if gate else 0))
        return y


def _swaying(fn, hist: np.ndarray, x: np.ndarray, phase: float, w: float, depth: Any,
             last: Any) -> tuple[np.ndarray, float]:
    x = np.ascontiguousarray(x, np.float32)
    y = np.empty(len(x), np.float32)
    st = np.array([phase])
    da = isinstance(depth, np.ndarray)
    check(fn(addr(hist), len(hist), addr(x), addr(y), len(x), addr(st), w,
             0.0 if da else depth, addr(depth) if da else None, *last))
    return y, float(st[0])


def chorus(hist: np.ndarray, x: np.ndarray, phase: float, w: float, depth: Any, c: float,
           mix: float) -> tuple[np.ndarray, float]:
    """modulation.Chorus's block: (output, phase); hist moves on in place."""
    return _swaying(HOLD.ob_chorus, hist, x, phase, w, depth, (c, mix))


_addrs: dict[int, tuple[np.ndarray, int]] = {}


def _inout(a: np.ndarray) -> int:
    """The address of a state or coefficient array that lives from block to block (checked
    the first time). Remembered: `.ctypes.data` costs ~0.6 us, and a voice effect passes
    half a dozen of these every block. Holding the array keeps its id from being reused."""
    hit = _addrs.get(id(a))
    if hit is not None and hit[0] is a:
        return hit[1]
    if a.dtype not in (np.float32, np.float64) or not a.flags.c_contiguous or not a.flags.writeable:
        raise ValueError("a state array must be contiguous, writable float32 / float64")
    if len(_addrs) > 512:      # effects come and go: start over, it's only a cache
        _addrs.clear()
    at = a.ctypes.data
    _addrs[id(a)] = (a, at)
    return at


def shaper(h: np.ndarray, factor: int, up: np.ndarray, down: np.ndarray, x: np.ndarray,
           kind: int, a0: float, a1: float, b0: float = 1.0, b1: float = 1.0) -> np.ndarray:
    """parts._Oversampled.run with a tanh bend: kind 0 Distortion's, 1 Studio polish's
    warmth (ob_shaper). up, down: the lowpasses' memories, updated."""
    x = np.ascontiguousarray(x, np.float32)
    y = np.empty(len(x), np.float32)
    check(HOLD.ob_shaper(_inout(h), len(h), factor, _inout(up), _inout(down), x.ctypes.data,
                         y.ctypes.data, len(x), kind, a0, a1, b0, b1))
    return y


def limiter(x: np.ndarray, look: int, ceiling: float, rate: int, attack: float, release: float,
            lg: np.ndarray, need: np.ndarray, mins: np.ndarray, held: np.ndarray,
            work: np.ndarray) -> np.ndarray:
    """polish.Polish._limit. lg: one double; need, mins, held: its float32 histories
    (2 look - 1, look - 1, look); work: float32 scratch. All but work are updated."""
    x = np.ascontiguousarray(x, np.float32)
    if (len(need) != 2 * look - 1 or len(mins) != look - 1 or len(held) != look
            or need.dtype != np.float32 or mins.dtype != np.float32 or held.dtype != np.float32
            or work.dtype != np.float32):
        raise ValueError("limiter: bad state")
    y = np.empty(len(x), np.float32)
    check(HOLD.ob_limiter(x.ctypes.data, y.ctypes.data, len(x), look, ceiling, rate, attack,
                          release, _inout(lg), _inout(need), _inout(mins), _inout(held),
                          _inout(work), len(work)))
    return y


def fir(x: np.ndarray, h: np.ndarray) -> np.ndarray:
    """np.convolve(x[:, c], h, "same") for each channel of contiguous float32 x ((len,) or
    (len, ch)), h float32 with an odd length; summed in double (to float32 rounding)."""
    if x.dtype != np.float32 or h.dtype != np.float32 or not x.flags.c_contiguous:
        raise ValueError("fir: x must be contiguous float32, h float32")
    h = np.ascontiguousarray(h)
    y = np.empty_like(x)
    check(HOLD.ob_fir(x.ctypes.data, len(x), x.shape[1] if x.ndim == 2 else 1, h.ctypes.data,
                      len(h), y.ctypes.data))
    return y


def _as_float(a: Any) -> np.ndarray:
    a = np.asarray(a)
    return a if a.dtype in (np.float32, np.float64) else a.astype(np.float64)


def running_min(x: np.ndarray, size: int) -> np.ndarray:
    """dsp.running_min: out[i] = min(x[i : i + size]), len(x) - size + 1 values, in x's
    dtype (float32 / float64 run as they are; anything else as float64 and back, exact for
    the integers audio has)."""
    x = np.asarray(x)
    n = len(x)
    if size < 1 or size > n:
        raise ValueError("size must be between 1 and len(x)")
    if size == 1:
        return x.copy()
    need()
    w = np.ascontiguousarray(_as_float(x))
    out = np.empty(n - size + 1, w.dtype)
    check(HOLD.ob_running_min(w.ctypes.data, w.itemsize, n, int(size), out.ctypes.data))
    return out if out.dtype == x.dtype else out.astype(x.dtype)


def hermite(p0: Any, p1: Any, p2: Any, p3: Any, f: Any) -> Any:
    """dsp.hermite: Catmull-Rom between p1 and p2 at fraction f, elementwise; the arguments
    broadcast like numpy's and the result has numpy's dtype (the p's, or wider for f)."""
    ps = [_as_float(p) for p in (p0, p1, p2, p3)]
    fa = _as_float(f)
    pt = np.result_type(*ps)
    shape = np.broadcast_shapes(fa.shape, *(p.shape for p in ps))
    ps = [np.ascontiguousarray(np.broadcast_to(p, shape), pt) for p in ps]
    fa = np.ascontiguousarray(np.broadcast_to(fa, shape))
    out = np.empty(shape, np.result_type(pt, fa.dtype))
    need()
    check(HOLD.ob_hermite(*(p.ctypes.data for p in ps), pt.itemsize, fa.ctypes.data,
                          fa.itemsize, out.size, out.ctypes.data))
    return out[()] if out.ndim == 0 else out
