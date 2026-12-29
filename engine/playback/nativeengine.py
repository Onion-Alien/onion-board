"""The native playback engine (engine/native/engine/obengine.cpp): what you hear mixed in C++ with
no Python on the audio threads, or None when its DLL won't load (then nothing plays, and
failed() says why). It has three lanes, one per output: the send device
(LANE_SEND, what others hear), your headphones (LANE_HEAR) and the stream output
(LANE_STREAM). Each plays on the output's device itself, and runs the whole chain:
the pad sounds, the radio, captured programs and your mic pushed into its rings, the EQ,
the voice chat shaping, ducking, mono, the limiters. Each lane keeps its sounds' places
(where) and meters (meter): Python reads them when it needs them.

The DLL plays straight from each sound's own array: nothing is copied. This keeps each array
alive until the DLL says it let go of it (a sound that's played on is unloaded after
IDLE_S). Calls go through PyDLL: each is a few microseconds (a queue push, a copy into a
ring or an atomic), except open and close, which wait on the device and let go of Python's
lock."""
from __future__ import annotations

import contextlib
import ctypes
import itertools
import logging
import sys
import threading
import time
from collections.abc import Callable, Iterator
from ctypes import c_char_p, c_double, c_float, c_int, c_int64, c_uint32, c_void_p
from pathlib import Path
from typing import Any

import numpy as np

from engine.dsp import nativedsp
from engine.playback import openwhy

log = logging.getLogger(__name__)

ABI = 30
MIC_PICK = 65   # ints mic_in keeps for a mic with 3+ inputs (micpick.h STATE)
NAME = "obengine.dll" if sys.platform == "win32" else "libobengine.so"
RATE = 48000
PERIOD_MS = 10
IDLE_S = 30.0          # a sound not played on the engine for this long is let go of
PREVIEW_IDLE_S = 1.0   # ...and a preview once nothing plays it (a press reaches its lane by then)
# (the DLL ignores a play queued after its unload: it's loaded again)
FREE, READY, RELEASED = 0, 1, 2
LANE_SEND, LANE_HEAR, LANE_STREAM = 0, 1, 2
# Also play on: a lane per device with nothing on it but what the send lane plays
LANE_COPY, MAX_COPIES = 3, 8
NLANES = LANE_COPY + MAX_COPIES
LANES = {"main": LANE_SEND, "mon": LANE_HEAR, "obs": LANE_STREAM}
KEY_OF = {lane: key for key, lane in LANES.items()}   # (any other lane: a copy)
RING_RADIO, RING_MIC, RING_AUX = 0, 1, 2
RING_SENT = RING_AUX + 32   # what's sent, for headphones that hear it (Hear what they hear)
WHERE_ENDED, WHERE_QUEUED = -1.0, -2.0   # (where())
MAX_AUX = 32           # captured programs with a ring of their own
F_LOOP, F_PREVIEW, F_PAUSED, F_FIXED, F_STAGED, F_LINE = 1, 2, 4, 8, 16, 32
MAX_LINE = 256       # points in a sound's volume line a lane plays (more: thinned first)
MIC_OFF, MIC_RUNNING, MIC_BACK = 0, 1, 2   # the mic pump's state
MIC_BLOCK = 480        # the most frames of clean mic in one of its blocks
MAX_SEC = 8
AA_MAX = 1023         # the live speed's lowpass taps, at most
MIN_SPEED, MAX_SPEED = 0.025, 40.0   # Redline's 0.1-10x live, times a sound's own 0.25-4x
MAX_STAGED = 16       # sounds with their own live stage on one lane
MAX_LIVE = 4          # Live controls stages on one of them (soundfx.MAX_LIVE)


class Sos(ctypes.Structure):
    _fields_ = [("n", c_int), ("pad_", c_int), ("c", (c_double * 5) * MAX_SEC)]


OS_TAPS = 48          # parts._Oversampled's lowpass taps (the live distortion's)


class FxSet(ctypes.Structure):
    """obengine.cpp's FxSet: the live effects' knobs and the filters Python designs."""

    _fields_ = [("k", c_double * 6), ("volume", c_double), ("on", c_int),
                ("shelf_key", c_int), ("shelf", Sos), ("crunch_lp", Sos)]


class StageSet(ctypes.Structure):
    """obengine.cpp's StageSet: one sound's own live stage (liveknobs.Stage) on a lane."""

    _fields_ = [("handle", c_uint32), ("nfx", c_int), ("speed", c_double),
                ("pitch_st", c_double), ("gain", c_double), ("aa_n", c_int), ("pa_key", c_int),
                ("aa", c_float * AA_MAX), ("pad_", c_int), ("pa", Sos),
                ("fx", FxSet * MAX_LIVE)]


class BusLive(ctypes.Structure):
    """obengine.cpp's BusLive: the radio's or the programs' live pitch and effects."""

    _fields_ = [("pitch_st", c_double), ("pa_key", c_int), ("gen", c_int), ("pa", Sos),
                ("fx", FxSet)]


BUS_RADIO, BUS_APPS = 0, 1


class Params(ctypes.Structure):
    """obengine.cpp's Params, field for field: one lane's chain settings."""

    _fields_ = [
        ("size", c_int), ("send_shape", c_int),
        ("sounds", c_float), ("radio", c_float), ("aux", c_float * MAX_AUX),
        ("bus", c_float), ("mic", c_float), ("send", c_float), ("out", c_float),
        ("mic_on", c_int), ("mic_gate", c_int),
        ("loud_bus", c_int), ("loud_send", c_int), ("loud_ceiling", c_float), ("loud_out", c_int),
        ("eq_sounds", c_int), ("eq_voice", c_int), ("eq_key", c_int), ("eq", Sos),
        ("dest_on", c_int), ("dest_key", c_int), ("bass", c_float), ("comp", c_float),
        ("dest_mono", c_int), ("lp", Sos), ("bp", Sos), ("cut", Sos), ("ceil", Sos),
        ("duck_db", c_float), ("mono", c_int), ("limiter", c_int), ("safety", c_int),
        ("soft", c_int), ("pad_", c_int),
        ("mono_coef", c_double * 80), ("mono_tune", c_double * 3),
        ("speed", c_double), ("pitch_st", c_double), ("aa_n", c_int), ("pa_key", c_int),
        ("aa", c_float * AA_MAX), ("pad2_", c_int), ("pa", Sos),
        ("fx", FxSet), ("fx_gen", c_int), ("bus_new", c_int), ("fx_echo_lp", Sos),
        ("fx_rev_hp", Sos), ("fx_os", c_float * OS_TAPS), ("stage", StageSet * MAX_STAGED),
        ("live", BusLive * 2), ("take", c_int), ("take_radio", c_float),
        ("tap", c_int), ("sent", c_float), ("play_radio", c_float),
        ("play_aux", c_float * MAX_AUX), ("out_late", c_int), ("copies", c_int),
        ("mic_apart", c_int), ("hear_sent", c_int),
    ]

    def __init__(self, **kw):
        super().__init__()
        self.size = ctypes.sizeof(Params)
        self.sounds = self.bus = self.send = self.out = 1.0
        self.loud_ceiling = 1.0
        self.speed = 1.0
        self.pa_key = -1
        self.fx.volume = 1.0
        for e in self.live:
            e.pa_key = -1
            e.fx.volume = 1.0
        for k, v in kw.items():
            if isinstance(v, (list, tuple)):
                getattr(self, k)[:] = v
            else:
                setattr(self, k, v)

    def key(self) -> bytes:
        """Its bytes: two Params with the same key change nothing."""
        return bytes(self)


def sos(rows: Any) -> Sos:
    """A filter's second-order sections (rows b0 b1 b2 a0 a1 a2, as dsp.butter and
    eq.design make them; None: none) as obengine wants them, divided by a0."""
    s = Sos()
    if rows is None:
        return s
    a = np.asarray(rows, np.float64).reshape(-1, 6)
    if len(a) > MAX_SEC:
        raise ValueError(f"{len(a)} sections, at most {MAX_SEC}")
    s.n = len(a)
    for k, r in enumerate(a):
        b0, b1, b2, a0, a1, a2 = (float(v) for v in r)
        for j, v in enumerate((b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0)):
            s.c[k][j] = v
    return s


_MONO: tuple | None = None


def mono_tune() -> tuple:
    """sendfx.SmartMono's crossover bank at RATE ((4, 4, 5) doubles) and its tuning."""
    global _MONO
    if _MONO is None:
        from engine.dsp.sendfx import SmartMono
        b = SmartMono.bank(RATE)
        coef = np.ascontiguousarray((b / b[:, :, 3:4])[:, :, [0, 1, 2, 4, 5]], np.float64)
        _MONO = (coef.ravel(), (SmartMono.FLIP_BELOW, SmartMono.UNFLIP_ABOVE, SmartMono.MAX_GAIN))
    return _MONO


def _path() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "engine" / NAME
    return Path(__file__).resolve().parents[2] / "build" / "engine" / NAME


def _declare(lib):
    u, i, i64, f, vp = c_uint32, c_int, c_int64, c_float, c_void_p
    for name, args, res in (
        ("ob_eng_abi", [], i),
        ("ob_eng_params_size", [], i),
        ("ob_eng_lanes", [], i),
        ("ob_eng_max_aux", [], i),
        ("ob_eng_open", [i, c_char_p, c_char_p, i, i, i, i], i),
        ("ob_eng_close", [i], None),
        ("ob_eng_pull", [i], i),
        ("ob_eng_running", [i], i),
        ("ob_eng_since", [i], c_double),
        ("ob_eng_epoch", [i], i),
        ("ob_eng_device_rate", [i], i),
        ("ob_eng_load", [vp, i64, i], i),
        ("ob_eng_unload", [i], i),
        ("ob_eng_state", [i], i),
        ("ob_eng_users", [i], i),
        ("ob_eng_forget", [i], i),
        ("ob_eng_load_paged", [i64, i64, i64], i),
        ("ob_eng_page", [i, i64, vp, i64], i),
        ("ob_eng_mixing", [vp], None),
        ("ob_eng_page_misses", [], i64),
        ("ob_eng_play", [i, u, i, f, i, i64, f, f, c_double], i),
        ("ob_eng_line", [i, u, vp, i], i),
        ("ob_eng_stop", [i, u, f], i),
        ("ob_eng_pause", [i, u, i], i),
        ("ob_eng_seek", [i, u, f], i),
        ("ob_eng_gain", [i, u, f], i),
        ("ob_eng_speed", [i, u, c_double], i),
        ("ob_eng_kill", [i, u], i),
        ("ob_eng_params", [i, vp, i], i),
        ("ob_eng_active", [i, i], None),
        ("ob_eng_write", [i, i, vp, i], i),
        ("ob_eng_ring_end", [i, i, i], None),
        ("ob_eng_ring_stats", [i, i, vp], None),
        ("ob_eng_take", [i, vp, i, vp], i),
        ("ob_eng_tap", [i, vp, i, vp], i),
        ("ob_eng_peak", [i], f),
        ("ob_eng_playing", [i], f),
        ("ob_eng_voices", [i], i),
        ("ob_eng_stats", [i, vp], None),
        ("ob_eng_counters", [vp, i], i),
        ("ob_eng_lane_counters", [i, vp, i], i),
        ("ob_eng_render", [i, vp, i], i),
        ("ob_mp_start", [i, vp, i64], i),
        ("ob_mp_stop", [], i64),
        ("ob_mp_state", [], i),
        ("ob_mp_wait", [i], i),
        ("ob_mp_live", [], i),
        ("ob_mp_flags", [i, i, i], None),
        ("ob_mp_take", [vp, i, vp], i),
        ("ob_mp_insert", [i64, vp, i], i),
        ("ob_mp_stats", [vp], None),
        ("ob_mp_voice", [vp], i),
        ("ob_eng_sound_voice", [i, vp], i),
        ("ob_eng_open_way", [i], i),
        ("ob_eng_open_err", [i], i),
        ("ob_eng_open_hr", [i], i),
        ("ob_eng_open_ways", [vp, i], i),
        ("ob_eng_open_fail", [u], None),
        ("ob_mp_voice_blocks", [], i64),
        ("ob_mp_level", [i, vp], None),
        ("ob_mp_gain", [f], None),
        ("ob_mp_resample", [i, vp, i, vp, i, i], i),
        ("ob_mp_hear", [i], None),
        ("ob_mp_howled", [], i),
        ("ob_mp_rnnoise", [vp, vp, vp], i),
        ("ob_mp_deepfilter", [vp], i),
        ("ob_df_starting", [i], None),
        ("ob_df_run", [vp, vp, u], c_double),
        ("ob_mp_clean_strong_err", [], i),
        ("ob_mp_clean", [i, i, f, c_double, i], None),
        ("ob_mp_clean_meter", [vp], None),
        ("ob_mp_clean_run", [vp, i, i, i, i, f, c_double, i], i),
        ("ob_mp_quiet", [i, i], None),
        ("ob_mp_quiet_take", [vp], f),
        ("ob_eng_frames", [i], i64),
        ("ob_eng_meter", [i, vp], i),
        ("ob_eng_where", [i, vp, i, vp], i),
        ("ob_howl_new", [i], vp),
        ("ob_howl_free", [vp], None),
        ("ob_howl_reset", [vp], None),
        ("ob_howl_feed", [vp, vp, i], i),
        ("ob_mic_in", [vp, i, i, vp, vp, vp, vp], f),
        # the voice changer's effects (obvoice.cpp): voicefx.native
        ("ob_vfx_abi", [], i),
        ("ob_vfx_new", [i, i, vp, i], vp),
        ("ob_vfx_free", [vp], None),
        ("ob_vfx_run", [vp, vp, i, i, vp, vp, i], i),
        ("ob_vfx_finish", [vp, vp, i, vp, vp, vp, i, c_double], i),
        ("ob_vfx_latency", [vp, vp, i], c_double),
        ("ob_vfx_stats", [vp, vp], None),
        ("ob_vc_new", [i], vp),
        ("ob_vc_free", [vp], None),
        ("ob_vc_ran", [vp], c_int64),
        ("ob_vc_set", [vp, vp, vp, i, i], i),
        ("ob_vc_reset", [vp], None),
        ("ob_vc_run", [vp, vp, i], i),
        ("ob_vc_rate", [vp], i),
        ("ob_vc_layer", [vp, i, vp, vp, i, i], i),
        ("ob_vc_bank", [vp, i, i, vp, vp, vp, vp, i], i),
        ("ob_vfx_bank", [vp, vp, vp, vp, vp, i], i),
        ("ob_vfx_still", [i], None),
    ):
        fn = getattr(lib, name)
        fn.argtypes, fn.restype = args, res


def load(path: Path | None = None) -> tuple[Any, Any] | None:
    """(lib that lets go of Python's lock, lib that holds it), or None."""
    path = path or _path()
    try:
        lib, hold = ctypes.CDLL(str(path)), ctypes.PyDLL(str(path))
        _declare(lib)
        _declare(hold)
        if hold.ob_eng_abi() != ABI:
            raise OSError(f"it's version {hold.ob_eng_abi()}, this app needs {ABI}")
        if hold.ob_eng_params_size() != ctypes.sizeof(Params):
            raise OSError("its settings block doesn't match this app's")
    except (OSError, AttributeError) as ex:
        global _WHY, FAULT
        _WHY, FAULT = str(ex) or type(ex).__name__, nativedsp.fault(path, ex)
        # (counted with its reason by usage.audio_dlls, not as a log line too)
        log.error("native playback engine not loaded (%s): no sound plays", ex,
                  extra={"counted": True})
        return None
    return lib, hold


def is_stream(data: Any) -> bool:
    """A long sound read from its file (sounds.stream.Streamed: mapped.is_stream)."""
    return type(data) is not np.ndarray and bool(getattr(data, "is_stream", False))


def _page_ptr(piece: np.ndarray) -> int | None:
    """A decoded second's address for the engine, or None (not one it can read: silence)."""
    ok = (type(piece) is np.ndarray and piece.dtype == np.float32 and piece.ndim == 2
          and piece.shape[1] == 2 and piece.flags.c_contiguous)
    return piece.ctypes.data if ok else None


def playable(data: Any) -> bool:
    """Can the engine play this array straight from its memory, or this stream from its
    decoded seconds (a paged sound: they're always 48 kHz)?"""
    if is_stream(data):
        return len(data) > 0
    return (type(data) is np.ndarray and data.ndim == 2 and data.shape[1] == 2
            and data.dtype in (np.float32, np.int16) and data.flags.c_contiguous
            and len(data) > 0)


class NativeEngine:
    """One per process: the DLL's state is global. Everything but kill, active, write,
    peak and alive runs one at a time (`lock`). A lane's device opening or closing (100 ms
    and more) runs outside it, one at a time per lane (`_busy`): the other lanes play and
    take presses meanwhile, and that lane refuses them (play gives 0: tried again) until
    it's open. The Python outputs' callbacks only try for the lock
    (enginenative._native_lane) and keep the last block's choice while it's held."""

    def __init__(self, libs: tuple[Any, Any]):
        self.lib, self.hold = libs
        self.lock = threading.RLock()
        # a lane whose device is opening or closing outside the lock (see _claim)
        self._busy = [False] * NLANES
        self._dev_free = threading.Condition(self.lock)
        self._mic_lane = 0   # the lane the mic pump was last started on (mic_start)
        self.epoch = [int(self.hold.ob_eng_epoch(k)) for k in range(NLANES)]
        # the device each lane plays on (None: closed; "" the default; "pulled": none,
        # ob_eng_render makes its blocks)
        self.device: list[str | None] = [None] * NLANES
        # id(array) -> [array, sound id, last played (monotonic)]: held while the DLL has it
        self._sounds: dict[Any, list] = {}
        # (key, array, sound id): being let go of while a lane that isn't mixing (a device
        # unplugged or asleep, a pulled lane not rendered) still has the unload queued; held
        # until it's applied (the lane mixes again or is closed). Played meanwhile: afresh.
        self._leaving: list[tuple[Any, Any, int]] = []
        self._ids = itertools.count(1)
        self._params: list[bytes | None] = [None] * NLANES
        self._active = [False] * NLANES
        self._reaped = 0.0
        self._bufs: dict[str, np.ndarray] = {}   # take/tap's scratch (_scratch)
        # paged sounds (a stream's decoded seconds, read in place): id(core) -> [core, sound
        # ids]; the seconds taken back, held until no lane can still be reading them
        self._page_lock = threading.Lock()
        self._paged: dict[int, list] = {}
        self._retired: list[tuple[np.ndarray, list[int]]] = []
        self._open_logged: dict[tuple[int, str], tuple] = {}
        # each lane's last failed open: (openwhy's word, miniaudio's number)
        self.open_why: list[tuple[str, int]] = [(openwhy.OTHER, 0)] * NLANES
        # how bad a failed open is right now (Engine: only info while Windows' audio
        # restarts for the mic effect, as no device opens then)
        self.fault_level: Callable[[], int] = lambda: logging.WARNING

    # ------------------------------------------------------------------ devices
    def open(self, lane: int, name: str | None, null: bool = False,
             endpoint: str | None = None, only: bool = False) -> bool:
        """Play `lane` on `name` (None: the default device; `null`: no real device, tests).
        `endpoint`: that device's id (devicelist.endpoint_of), as two can have one name;
        `only`: never another device of that name in its place."""
        with self.lock:
            self._claim((lane,))
            alone_ok = not self._maybe_used(lane, name or "")
        r = -3
        try:   # (the slow part: tries up to every way, without the lock)
            r = self.lib.ob_eng_open(lane, (name or "").encode("utf-8"),
                                     (endpoint or "").encode("ascii", "ignore"),
                                     1 if only else 0, 1 if null else 0, PERIOD_MS,
                                     1 if alone_ok else 0)
        finally:
            with self.lock:
                self._done((lane,), (name or "") if r == 0 else None)
        way = self.open_way(lane) if r == 0 else -1
        err = int(self.hold.ob_eng_open_err(lane))
        hr = int(self.hold.ob_eng_open_hr(lane))
        why = openwhy.native(r, err, hr)
        err = hr or err   # (Windows' own number says more)
        if r and r != -4 and openwhy.service_down():
            why = openwhy.SERVICE
        self.open_why[lane] = (why, err)
        # the watchdog tries a failing device again and again: each outcome is a warning
        # the first time in a row, then quiet till the device opens as asked
        key = (lane, name or "")
        # (r -2, unplugged: nothing is wrong, it's opened once it's back)
        lvl = logging.INFO if r == -2 else self.fault_level()
        was = self._open_logged.get(key)
        if was is not None and was[:2] == (r, way) and was[2] >= lvl:
            lvl = logging.DEBUG
        else:
            self._open_logged[key] = (r, way, lvl)
        extra = openwhy.extra(KEY_OF.get(lane, "copy"), why, err)
        if r == -4:
            log.log(lvl, "native engine lane %d: more than one device is called %r; not "
                    "guessing which", lane, name, extra=extra)
            return False
        if r:
            log.log(lvl, "native engine lane %d: can't open %r any way (%d): %s %d", lane, name,
                    r, why, err, extra=extra)
            return False
        ways = self.open_ways()
        if name and lane != LANE_HEAR and way == len(ways) - 1:
            # the default device stood in for a named one: fine for your headphones, never
            # for what others hear (a cable's send on your speakers) or a copy of it (the
            # engine refuses that itself: this is for a DLL that doesn't)
            self.close(lane)
            log.log(lvl, "native engine lane %d: %r won't open; not playing it on the default "
                    "device instead", lane, name, extra=extra)
            return False
        if way > 0:   # (the engine tried again itself: say how it got there)
            log.log(lvl, "native engine lane %d: %r didn't open as asked (%s %d); it plays with "
                    "%s", lane, name or "default", why, err, ways[way],
                    extra=extra | {"way": openwhy.WAYS.get(ways[way], "")})
        else:
            del self._open_logged[key]
        log.info("native engine lane %d playing on %r at %d Hz", lane,
                 "default" if self.stands_in(lane) else name or "default",
                 self.hold.ob_eng_device_rate(lane))
        return True

    def _maybe_used(self, lane: int, name: str) -> bool:
        """(under the lock) Another output of ours plays on that device, or may: one on the
        default device can be on any, one opening right now hasn't said. Then `lane` doesn't
        get it to itself (exclusive mode), which would stop the other."""
        stand_in = len(self.open_ways()) - 1
        for k, at in enumerate(self.device):
            if k == lane or at == "pulled":   # (pulled: on no device)
                continue
            if self._busy[k]:
                return True
            if at is None:
                continue
            if not at or not name or self.open_way(k) == stand_in or self._same(at, name):
                return True
        return False

    @staticmethod
    def _same(a: str, b: str) -> bool:
        """One device's name, or that and one a list cut short (as the engine matches them)."""
        return a == b or (min(len(a), len(b)) >= 24 and (a.startswith(b) or b.startswith(a)))

    def alone_on(self, name: str) -> list[int]:
        """The lanes that have the device `name` to themselves (exclusive mode): no other
        output opens on it till they let go."""
        ways = self.open_ways()
        with self.lock:
            return [k for k, at in enumerate(self.device)
                    if at and at != "pulled" and self._same(at, name)
                    and ways[max(self.open_way(k), 0)] == "exclusive mode"]

    def open_way(self, lane: int) -> int:
        """How the lane's device opened: 0 as asked, else an index into open_ways(); -1 not
        open."""
        return int(self.hold.ob_eng_open_way(lane))

    def stands_in(self, lane: int) -> bool:
        """The lane plays on Windows' default device in place of the one it was opened on."""
        return self.open_way(lane) == len(self.open_ways()) - 1 > 0

    def open_ways(self) -> list[str]:
        """The ways the engine tries to open a device, in order ("as asked" first)."""
        buf = ctypes.create_string_buffer(256)
        n = int(self.hold.ob_eng_open_ways(buf, len(buf)))
        return buf.value.decode().split("|") if n > 0 else ["as asked"]

    def pull(self, lane: int) -> None:
        """The lane with no device: render() makes its blocks (tests, the mic pump)."""
        with self.lock:
            self._wait_free((lane,))
            self.lib.ob_eng_pull(lane)
            self._opened(lane, "pulled")

    def close(self, lane: int | None = None):
        """Close one lane (None: all of them)."""
        lanes = tuple(range(NLANES)) if lane is None else (lane,)
        with self.lock:
            self._claim(lanes)
        try:   # (waits for each stream's thread: without the lock)
            for k in lanes:
                self.lib.ob_eng_close(k)
        finally:
            with self.lock:
                self._done(lanes, None)

    def _wait_free(self, lanes) -> None:
        """(under the lock) Until no other thread is opening or closing these lanes."""
        while any(self._busy[k] for k in lanes):
            self._dev_free.wait()

    def _claim(self, lanes) -> None:
        """(under the lock) These lanes' devices are opened or closed now, by this thread
        and without the lock: closed meanwhile, so nothing else touches them in the DLL."""
        self._wait_free(lanes)
        for k in lanes:
            self._busy[k] = True
            self.device[k] = None

    def _done(self, lanes, device: str | None) -> None:
        """(under the lock) _claim's lanes opened on `device` (None: closed)."""
        for k in lanes:
            self._busy[k] = False
            self._opened(k, device)
        self._dev_free.notify_all()

    def _opened(self, lane: int, device: str | None):
        if device is None and (self._leaving or any(e[2] < 0 for e in self._sounds.values())):
            # (a sound let go of just as the lane closed can still be in its queue, which
            # nobody takes from now: it and every sound after it were kept till the lane
            # opened again. Closed once more: that empties it)
            self.hold.ob_eng_close(lane)
        self.epoch[lane] = int(self.hold.ob_eng_epoch(lane))
        self.device[lane] = device
        self._params[lane] = None
        self._active[lane] = False
        self._reap(force=True)

    def is_open(self, lane: int) -> bool:
        return self.device[lane] is not None

    def alive(self, lane: int) -> bool:
        """The lane's stream is playing (safe from an audio thread)."""
        d = self.device[lane]
        return d is not None and (d == "pulled" or bool(self.hold.ob_eng_running(lane)))

    # ------------------------------------------------------------------ sounds
    def _sound(self, data: np.ndarray, preview: bool = False) -> int:
        """Its sound id, loaded if need be. Each entry: [data, sid, last press (-1.0: being
        let go of), preview]; a preview's is let go of once nothing plays it (_reap)."""
        if is_stream(data):
            return self._stream_sound(data, preview)
        e = self._sounds.get(id(data))
        if e is not None and e[0] is data:
            if e[2] < 0 and not self._let_go(id(data), e):
                self._leave(id(data), e)   # (a lane still holds it: loaded afresh)
            if e[2] >= 0:
                e[2] = time.monotonic()
                e[3] = e[3] and preview   # (played as a pad too: kept like one)
                return e[1]
        sid = int(self.hold.ob_eng_load(data.ctypes.data, len(data),
                                        1 if data.dtype == np.int16 else 0))
        if sid >= 0:
            self._sounds[id(data)] = [data, sid, time.monotonic(), preview]
        return sid

    # ---- paged sounds (sounds.stream)
    def _stream_sound(self, data: Any, preview: bool = False) -> int:
        """A stream (or a slice of one) as a paged sound: its seconds as they're decoded."""
        core = data._core
        key = ("stream", id(core), data._a, data._b)
        e = self._sounds.get(key)
        if e is not None and e[0]._core is core:
            if e[2] < 0 and not self._let_go(key, e):
                self._leave(key, e)   # (a lane still holds it: loaded afresh)
            if e[2] >= 0:
                e[2] = time.monotonic()
                e[3] = e[3] and preview
                return e[1]
        sid = int(self.hold.ob_eng_load_paged(len(data), data._a, core.n))
        if sid < 0:
            return sid
        self._sounds[key] = [data, sid, time.monotonic(), preview]
        with self._page_lock:
            ent = self._paged.get(id(core))
            if ent is None or ent[0] is not core:
                ent = self._paged[id(core)] = [core, set()]
                core.listeners.append(self._on_piece)
            ent[1].add(sid)
            for k, piece in list(core.pieces.items()):
                self.hold.ob_eng_page(sid, k, _page_ptr(piece), len(piece))
        return sid

    def _on_piece(self, core: Any, k: int, piece, old):
        """(the decoder's thread, or a press's) Second k of a stream came in or went."""
        with self._page_lock:
            ent = self._paged.get(id(core))
            if ent is None or ent[0] is not core:
                return
            for sid in ent[1]:
                if piece is not None:
                    self.hold.ob_eng_page(sid, k, _page_ptr(piece), len(piece))
                else:
                    self.hold.ob_eng_page(sid, k, None, 0)
            if old is not None:   # (kept till every lane is past where it could read it)
                self._retired.append((old, self._mixing()))
                self._retire()

    def _mixing(self) -> list[int]:
        a = (ctypes.c_uint64 * NLANES)()
        self.hold.ob_eng_mixing(ctypes.addressof(a))
        return [int(v) for v in a]

    def _retire(self):
        """Let go of the seconds no lane can still be reading (under _page_lock): each lane
        was out of its mix when it was taken back, or has started or ended one since."""
        if not self._retired:
            return
        now = self._mixing()
        self._retired = [(x, snap) for x, snap in self._retired
                         if not all(s % 2 == 0 or n != s for s, n in zip(snap, now))]

    def _let_go(self, key, e: list) -> bool:
        """A sound being let go of (_reap) that every lane has let go of now: forgotten, so
        it's loaded afresh. False while a lane still holds it."""
        if int(self.hold.ob_eng_state(e[1])) != RELEASED:
            return False
        self._forget(key, e[1])
        del self._sounds[key]
        return True

    def _leave(self, key, e: list):
        """A sound being let go of that a lane still holds (it hasn't mixed since): kept
        apart until it lets go, so the next press loads the same array again."""
        self._leaving.append((key, e[0], e[1]))
        del self._sounds[key]

    def _forget(self, key, sid: int) -> bool:
        """ob_eng_forget, and a paged sound's stream told no more (its page table goes)."""
        with self._page_lock:
            if isinstance(key, tuple):
                ent = self._paged.get(key[1])
                if ent is not None:
                    ent[1].discard(sid)
                    if not ent[1]:
                        with_core = ent[0]
                        del self._paged[key[1]]
                        if self._on_piece in with_core.listeners:
                            with_core.listeners.remove(self._on_piece)
            return bool(self.hold.ob_eng_forget(sid))

    def page_misses(self) -> int:
        """Samples of streams that played as silence: their second wasn't decoded yet."""
        return int(self.hold.ob_eng_page_misses())

    def _reap(self, force: bool = False):
        """Let go of the arrays the DLL let go of; unload the ones played on long ago
        (looked at once a second at most: a press mustn't walk every sound). `force`:
        a lane opened or closed, so look now, and with every lane closed let go of all."""
        now = time.monotonic()
        if not force and now - self._reaped < 1.0:
            return
        self._reaped = now
        none_open = all(d is None for d in self.device[:LANE_COPY])   # (copies play no sounds)
        with self._page_lock:
            self._retire()
        still = []
        for key, data, sid in self._leaving:
            st = int(self.hold.ob_eng_state(sid))
            if st == RELEASED:
                self._forget(key, sid)
            elif st == READY:
                still.append((key, data, sid))
        self._leaving = still
        # (none while one is stuck: a lane that doesn't mix would hold each, and a press
        # would load it again. One asked at an earlier look and still held counts.)
        stuck = bool(self._leaving) or any(
            e[2] < 0 and int(self.hold.ob_eng_state(e[1])) == READY
            for e in self._sounds.values())
        for key, (_data, sid, last, preview) in list(self._sounds.items()):
            st = int(self.hold.ob_eng_state(sid))
            if st == RELEASED:
                self._forget(key, sid)
                del self._sounds[key]
            elif st == READY and (none_open or (
                    not stuck and
                    0 <= last < now - (PREVIEW_IDLE_S if preview else IDLE_S) and
                    not self.hold.ob_eng_users(sid))):
                if self.hold.ob_eng_unload(sid):
                    self._sounds[key][2] = -1.0   # (RELEASED once every lane has let go)
                if none_open and int(self.hold.ob_eng_state(sid)) == RELEASED:
                    self._forget(key, sid)
                    del self._sounds[key]
            elif st != READY:
                del self._sounds[key]

    def tidy(self) -> None:
        """(the watchdog, about once a second) What _reap lets go of, also while nothing
        is pressed: the sounds and stream seconds no lane plays any more. Skipped while
        a lane holds the lock."""
        if self.lock.acquire(blocking=False):
            try:
                self._reap()
            finally:
                self.lock.release()

    def let_go_soon(self) -> None:
        """What nothing plays goes at the next looks (tidy) instead of IDLE_S after its last
        press: a file that's to be replaced can't be while its sound is loaded. The others
        load again at their next press (nothing is copied). Skipped while a lane holds
        the lock: ask again."""
        if self.lock.acquire(blocking=False):
            try:
                # (not at once: a press a moment ago has to reach its lane first)
                old = max(time.monotonic() - IDLE_S + PREVIEW_IDLE_S, 0.0)
                for e in self._sounds.values():
                    e[2] = min(e[2], old)
            finally:
                self.lock.release()

    def held(self) -> int:
        return len(self._sounds) + len(self._leaving)

    # ------------------------------------------------------------------ voices
    def play(self, lane: int, data: np.ndarray, gain: float, loop: bool = False, start: int = 0,
             fade_in: float = 0.0, fade_out: float = 0.0, speed: float = 1.0,
             preview: bool = False, paused: bool = False, fixed: bool = False,
             staged: bool = False, line: np.ndarray | None = None) -> int:
        """Start `data` (48 kHz stereo, see playable) on `lane`; its handle, or 0 (not
        taken now: enginenative tries again for a few blocks). `fixed`: the app's own
        playback, which the live speed and pitch leave alone. `staged`: it has its own live
        stage, which comes in the settings (Params.stage): held where it is until then.
        `line`: its volume line (see line()), sent ahead of it."""
        if not playable(data):
            return 0
        with self.lock:
            if self.device[lane] is None:
                return 0
            self._reap()
            sid = self._sound(data, preview)
            if sid < 0:
                return 0
            h = next(self._ids) & 0xFFFFFFFF or next(self._ids)
            flags = ((F_LOOP if loop else 0) | (F_PREVIEW if preview else 0)
                     | (F_PAUSED if paused else 0) | (F_FIXED if fixed else 0)
                     | (F_STAGED if staged else 0))
            if line is not None:
                if not self._line(lane, h, line):
                    return 0
                flags |= F_LINE
            ok = self.hold.ob_eng_play(lane, h, sid, float(gain), flags, int(start),
                                       float(fade_in), float(fade_out), float(speed))
            return h if ok else 0

    def line(self, lane: int, handle: int, pts: np.ndarray | None) -> bool:
        """Voice `handle` follows this volume line from where it is: (n, 3) float64 rows of
        volumeline.points placed over its sound (seconds from its start, level, bend), at
        most MAX_LINE; None: its plain fades again."""
        with self.lock:
            return not self._busy[lane] and self._line(lane, handle, pts)

    def _line(self, lane: int, handle: int, pts: np.ndarray | None) -> bool:
        if pts is None:
            return bool(self.hold.ob_eng_line(lane, handle, None, 0))
        pts = np.ascontiguousarray(pts, np.float64)
        return bool(self.hold.ob_eng_line(lane, handle, pts.ctypes.data, len(pts)))

    def stop(self, lane: int, handle: int, fade: float = 0.0) -> bool:
        with self.lock:
            return not self._busy[lane] and bool(self.hold.ob_eng_stop(lane, handle, float(fade)))

    def stop_all(self, fade: float = 0.0):
        with self.lock:
            for k in range(3):
                if self.device[k] is not None:
                    self.hold.ob_eng_stop(k, 0, float(fade))

    def pause(self, lane: int, handle: int, on: bool) -> bool:
        with self.lock:
            return not self._busy[lane] and bool(
                self.hold.ob_eng_pause(lane, handle, int(bool(on))))

    def seek(self, lane: int, handle: int, frac: float) -> bool:
        with self.lock:
            return not self._busy[lane] and bool(self.hold.ob_eng_seek(lane, handle, float(frac)))

    def gain(self, lane: int, handle: int, gain: float) -> bool:
        with self.lock:
            return not self._busy[lane] and bool(self.hold.ob_eng_gain(lane, handle, float(gain)))

    def speed(self, lane: int, handle: int, speed: float) -> bool:
        with self.lock:
            return not self._busy[lane] and bool(self.hold.ob_eng_speed(lane, handle, float(speed)))

    # ------------------------------------------------------------------ the chain
    def params(self, lane: int, p: Params) -> bool:
        """The lane's chain settings; sent only when they changed. True: sent."""
        k = p.key()
        if k == self._params[lane]:
            return False
        with self.lock:
            if self._busy[lane]:
                return False   # (opening: sent afresh once it's open, see _opened)
            if not self.hold.ob_eng_params(lane, ctypes.byref(p), ctypes.sizeof(p)):
                raise ValueError("the engine refused these settings")
            self._params[lane] = k
        return True

    # ------------------------------------------- safe from the Python audio threads
    def kill(self, lane: int, handle: int) -> bool:
        """Fade one out at once, without the queue or the lock."""
        return bool(self.hold.ob_eng_kill(lane, handle))

    def active(self, lane: int, on: bool):
        """The lane is heard (it fades in over 10 ms), or Python's stream is."""
        if on != self._active[lane]:
            self._active[lane] = on
            self.hold.ob_eng_active(lane, int(on))

    def heard(self, lane: int) -> bool:
        return self._active[lane]

    def write(self, lane: int, ring: int, x: np.ndarray) -> int:
        """Push (n, 2) float32 at RATE into one of the lane's rings (one thread per ring)."""
        if self.device[lane] is None or not len(x):
            return 0
        if x.dtype != np.float32 or not x.flags.c_contiguous or x.ndim != 2 or x.shape[1] != 2:
            x = np.ascontiguousarray(x, np.float32).reshape(-1, 2)
        return int(self.hold.ob_eng_write(lane, ring, x.ctypes.data, len(x)))

    def ring_end(self, lane: int, ring: int, clear: bool = False):
        """The source stopped: what's queued fades out (`clear`: is dropped)."""
        self.hold.ob_eng_ring_end(lane, ring, 2 if clear else 1)

    def ring_stats(self, lane: int, ring: int) -> tuple[int, int, int]:
        """(ran dry, skipped ahead, frames queued)."""
        a = (c_int64 * 3)()
        self.hold.ob_eng_ring_stats(lane, ring, ctypes.addressof(a))
        return int(a[0]), int(a[1]), int(a[2])

    def peak(self, lane: int) -> float:
        return float(self.hold.ob_eng_peak(lane))

    def mixing(self, lane: int) -> int:
        """The lane's mixing count: up by one as each block starts and as it ends (odd while
        one is under way). Settings sent before it's read are in every block started after."""
        return self._mixing()[lane]

    def voices(self, lane: int) -> int:
        return int(self.hold.ob_eng_voices(lane))

    def stats(self, lane: int) -> tuple[int, int, int]:
        """(blocks mixed, frames mixed, commands or plays dropped)."""
        a = (c_int64 * 3)()
        self.hold.ob_eng_stats(lane, ctypes.addressof(a))
        return int(a[0]), int(a[1]), int(a[2])

    COUNTERS = ("lanes_made", "lanes_open", "big_blocks", "big_bytes", "pitch_bufs",
                "pump_wakes", "pump_live_wakes", "mic_skipped")
    LANE_COUNTERS = ("mode", "stage_slots", "stage_pitch_bufs", "callback_max_ns",
                     "late_callbacks", "aa_misses", "idle_skips", "limiter_skips")
    CALLBACK_BINS = 16

    def counters(self) -> dict[str, int]:
        """What the engine holds and how often the mic pump wakes (for measuring only):
        COUNTERS' names to their values."""
        a = (c_int64 * len(self.COUNTERS))()
        n = self.hold.ob_eng_counters(ctypes.addressof(a), len(a))
        return {k: int(a[j]) for j, k in enumerate(self.COUNTERS[:n])}

    def lane_counters(self, lane: int) -> dict[str, Any]:
        """A lane's numbers (for measuring only): LANE_COUNTERS' names to their values, and
        "callback_us", the callbacks by time (entry k: from 2**k to 2**(k+1) microseconds).
        Empty if the lane was never used."""
        a = (c_int64 * (len(self.LANE_COUNTERS) + self.CALLBACK_BINS))()
        n = self.hold.ob_eng_lane_counters(lane, ctypes.addressof(a), len(a))
        if n <= 0:
            return {}
        out: dict[str, Any] = {k: int(a[j]) for j, k in enumerate(self.LANE_COUNTERS)}
        out["callback_us"] = [int(v) for v in a[len(self.LANE_COUNTERS):n]]
        return out

    def take(self, lane: int, frames: int = 1 << 19) -> np.ndarray:
        """Up to `frames` of the play take `lane` recorded since the last call ((n, 2)
        float32 at RATE; Params.take). From one thread at a time."""
        buf = self._scratch("take", frames)
        n = self.hold.ob_eng_take(lane, buf.ctypes.data, frames, None)
        return buf[:n].copy()   # (just what came: a recording keeps every one)

    def tap(self, lane: int, frames: int = 1 << 19) -> np.ndarray:
        """Up to `frames` of what `lane` played since the last call ((n, 2) float32 at RATE,
        as it made it: Params.tap). From one thread at a time."""
        buf = self._scratch("tap", frames)
        n = self.hold.ob_eng_tap(lane, buf.ctypes.data, frames, None)
        return buf[:n].copy()

    def _scratch(self, kind: str, frames: int) -> np.ndarray:
        """(take/tap: each from one thread at a time) a buffer of at least `frames`."""
        buf = self._bufs.get(kind)
        if buf is None or len(buf) < frames:
            buf = self._bufs[kind] = np.empty((frames, 2), np.float32)
        return buf[:frames]

    def playing(self, lane: int) -> float:
        """The loudest of what played on the lane's last block before the mic (the
        playing meter: EngineBus._bus's `play`)."""
        return float(self.hold.ob_eng_playing(lane))

    def render(self, lane: int, frames: int) -> np.ndarray:
        """One block of a pulled lane's mix (see pull)."""
        out = np.zeros((frames, 2), np.float32)
        if self.hold.ob_eng_render(lane, out.ctypes.data, frames):
            raise RuntimeError("the lane isn't pulled: it mixes on its device")
        return out

    # ------------------------------------------------------------------ the mic pump
    # (obengine.cpp, "the mic effect's pump": what's sent into the mic effect, mixed on the
    # DLL's own thread, paced by the clean mic; micring.DirectMicStream drives it)
    def mic_start(self, lane: int, ring_addr: int, mic_pos: int) -> int:
        """Start the pump on pulled `lane`, writing the ring file mapped at `ring_addr`,
        from clean-mic frame `mic_pos` (-1: the clean mic isn't coming, it keeps time
        itself until it does): 0, or why not (< 0)."""
        with self.lock:
            if self.device[lane] != "pulled":
                return -1
            self._mic_lane = lane
            return int(self.lib.ob_mp_start(lane, ring_addr, int(mic_pos)))

    def mic_stop(self) -> int:
        """Stop it (what it took goes out first): the clean-mic frame to go on from, or -1
        if it wasn't running. Waits for its thread (a block, at most), without Python's lock
        (one at a time with closing its lane, which stops it too)."""
        with self.lock:
            # (its lane opening or closing stops the pump too. Not the others: headphones
            # whose driver is stuck would keep what others hear from being reopened)
            self._wait_free((self._mic_lane,))
            return int(self.lib.ob_mp_stop())

    def mic_state(self) -> int:
        """MIC_OFF, MIC_RUNNING or MIC_BACK (it handed back by itself: mic_stop)."""
        return int(self.hold.ob_mp_state())

    def mic_wait(self, secs: float) -> bool:
        """Wait, without Python's lock, until the pump hands over a block (mic_take) or
        `secs` pass. False: it can't wait here (not started, or not on this system)."""
        return int(self.lib.ob_mp_wait(max(0, int(secs * 1000)))) >= 0

    def mic_live(self) -> int:
        """The rate it takes the clean mic at, or 0: the clean mic isn't coming, the pump
        keeps time itself (the board's mic is back on its own device)."""
        return int(self.hold.ob_mp_live())

    def mic_flags(self, insert: bool, changed: bool, dead: int | None = None):
        self.hold.ob_mp_flags(int(insert), int(changed), -1)   # (the pump finds `dead` itself)

    def mic_level(self, tune: np.ndarray | None):
        """Keep my voice at one volume in the pump (sendfx.VoiceLeveler's 9 tuning numbers,
        float64), or None: off."""
        self.hold.ob_mp_level(0 if tune is None else 1,
                              None if tune is None else tune.ctypes.data)

    def mic_gain(self, g: float | None):
        """The mic effect's own level for the real mic before the gate (EngineBus.
        _direct_mic_gain), written by the pump with each block; None: not written."""
        self.hold.ob_mp_gain(-1.0 if g is None else float(g))

    def mic_hear(self, on: bool):
        """You hear yourself: the pump feeds LANE_HEAR's mic ring, with its howl guard."""
        self.hold.ob_mp_hear(1 if on else 0)

    def mic_in(self, indata: np.ndarray, out: np.ndarray, pw: np.ndarray,
               dead: np.ndarray, pick: np.ndarray) -> float:
        """The mic's way in on its own stream (EngineBus._mic): `indata` (frames, ch) float32
        into `out` (frames, 2) float32, a mono mic on both channels, NaN / Inf made silent,
        a dead channel of two filled from the live one (`pw`: 2 float64 and `dead`: 1 int32,
        -1 none, kept between blocks). Of three or more inputs, the first two or the one that
        carries the sound (`pick`: MIC_PICK int32, 0 when the mic opens). The block's peak."""
        return float(self.hold.ob_mic_in(indata.ctypes.data, len(indata), indata.shape[1],
                                         out.ctypes.data, pw.ctypes.data, dead.ctypes.data,
                                         pick.ctypes.data))

    def mic_howled(self) -> bool:
        """Hearing yourself was stopped because the mic howled (once)."""
        return bool(self.hold.ob_mp_howled())

    def mic_voice(self, chain: int | None) -> bool:
        """The pump runs your voice through this voicefx.native chain itself (made at RATE,
        kept alive while set), or None: Python's insert, as before."""
        return bool(self.hold.ob_mp_voice(chain or None))

    def sound_voice(self, lane: int, chain: int | None) -> bool:
        """The lane runs its pad sounds through this voicefx.native chain (made at RATE, kept
        alive while set, one per lane), or None: no voice on the sounds."""
        return bool(self.hold.ob_eng_sound_voice(lane, chain or None))

    def mic_voice_blocks(self) -> int:
        """Blocks whose voice the pump's own chain made."""
        return int(self.hold.ob_mp_voice_blocks())

    def mic_take(self, buf: np.ndarray) -> tuple[int, int, int, bool]:
        """The next block the pump took into `buf` ((MIC_BLOCK, 2) float32): (frames, its
        number, the clean-mic frame it ends at, whether it's clean mic: False, silence made
        on the pump's own clock); frames 0: none waiting."""
        info = (c_int64 * 3)()
        n = int(self.hold.ob_mp_take(buf.ctypes.data, len(buf), ctypes.addressof(info)))
        return n, int(info[0]), int(info[1]), bool(info[2])

    def mic_quiet_take(self) -> tuple[float, int]:
        """(ob_mp_quiet) The mic's peak (-1: no clean mic) and the frames sent since."""
        info = (c_int64 * 6)()
        pk = float(self.hold.ob_mp_quiet_take(ctypes.addressof(info)))
        return pk if info[1] else -1.0, int(info[0])

    def mic_insert(self, seq: int, y: np.ndarray) -> bool:
        """The voice effects' version of block `seq`, (n, 2) float32."""
        y = np.ascontiguousarray(y, np.float32)
        if y.ndim != 2 or y.shape[1] != 2:
            return False
        return bool(self.hold.ob_mp_insert(int(seq), y.ctypes.data, len(y)))

    def mic_rnnoise(self, create: int, frame: int, destroy: int) -> bool:
        """Clean mic's RNNoise for the pump: the loaded rnnoise.dll's rnnoise_create,
        rnnoise_process_frame and rnnoise_destroy (addresses). False: the pump can't clean."""
        return bool(self.hold.ob_mp_rnnoise(create, frame, destroy))

    def mic_deepfilter(self, descriptor_fn: int | None) -> bool:
        """Clean mic's Strong (DeepFilterNet) for the pump: the loaded deep_filter.dll's
        ladspa_descriptor address (or None to clear in tests). False: refused / cleared."""
        return bool(self.hold.ob_mp_deepfilter(descriptor_fn or 0))

    @contextlib.contextmanager
    def deepfilter_starting(self) -> Iterator[None]:
        """Held while Python starts a deep_filter.dll plugin, so the pump's worker never
        starts its own at the same time (the DLL crashes the app then)."""
        self.lib.ob_df_starting(1)   # (lets go of Python's lock while it waits)
        try:
            yield
        finally:
            self.lib.ob_df_starting(0)

    def deepfilter_run(self, run, inst: int, n: int) -> float:
        """One run of a plugin of Python's own (its `run`, its instance, the samples): the
        seconds it took, without the wait for Python's lock afterwards."""
        return self.lib.ob_df_run(ctypes.cast(run, ctypes.c_void_p), inst, n)

    def mic_clean_strong_err(self) -> int:
        """Strong status in the pump: 0 OK, 1 no DLL, 2 didn't start, 3 too slow, 4 stalled
        for good, 5 stalled and tried again (deepfilter.TRIED_AGAIN), 6 resting after too
        many late runs (deepfilter.RESTING)."""
        return int(self.hold.ob_mp_clean_strong_err())

    def mic_clean(self, on: bool, strength: int = 2, volume: float = 1.0,
                  sense: float | None = None, agc: bool = False):
        """Clean mic run by the pump (strength 0 no network, 1 Light, 2 Normal, 3 Strong;
        Input volume, 1 = as it is; Input sensitivity in dB, None automatic; AGC), or off."""
        self.hold.ob_mp_clean(int(on), int(strength), float(volume),
                              float("nan") if sense is None else float(sense), int(agc))

    def mic_clean_meter(self) -> tuple[float, float, float]:
        """While the pump cleans: (the cleaned voice's last peak, the loudest 2.5 ms of the
        last frame in dB, where the gate opens in dB)."""
        a = (ctypes.c_float * 3)()
        self.hold.ob_mp_clean_meter(ctypes.addressof(a))
        return float(a[0]), float(a[1]), float(a[2])

    def mic_clean_run(self, x: np.ndarray, block: int, fresh: bool, strength: int,
                      volume: float = 1.0, sense: float | None = None,
                      agc: bool = False) -> bool:
        """(Tests) Mono float32 `x` cleaned in place as the pump cleans, `block` at a time."""
        return int(self.hold.ob_mp_clean_run(
            x.ctypes.data, len(x), int(block), int(fresh), int(strength), float(volume),
            float("nan") if sense is None else float(sense), int(agc))) == 0

    def frames(self, lane: int) -> int:
        """Frames the lane has mixed since it was made (-1: never made): its clock."""
        return int(self.hold.ob_eng_frames(lane))

    def since(self, lane: int) -> float:
        """Seconds since the lane's last callback (-1: none since it opened)."""
        return float(self.hold.ob_eng_since(lane))

    def meter(self, lane: int) -> tuple[float, float, float]:
        """(the loudest the lane played, the loudest of what played before the mic, the
        longest wait in seconds between two of its callbacks) since the last call."""
        a = (c_float * 3)()
        self.hold.ob_eng_meter(lane, ctypes.addressof(a))
        return float(a[0]), float(a[1]), float(a[2])

    def where(self, lane: int, handles) -> np.ndarray:
        """Where voices `handles` are on `lane` as its last block left them: 0..1 of the way
        through, WHERE_ENDED (ended, refused or let go of) or WHERE_QUEUED (not started)."""
        h = np.ascontiguousarray(handles, np.uint32)
        out = np.empty(len(h), np.float32)
        if len(h):
            self.hold.ob_eng_where(lane, h.ctypes.data, len(h), out.ctypes.data)
        return out

    def mic_stats(self) -> dict[str, int]:
        a = (c_int64 * 9)()
        self.hold.ob_mp_stats(ctypes.addressof(a))
        return dict(zip(("sent", "inserted", "late", "clean", "lost", "handbacks", "clock",
                         "state", "mic_pos"), (int(v) for v in a)))


_ONE: NativeEngine | None = None
_TRIED = False
_WHY: str | None = None   # why the last load() failed
FAULT = ""                # ...as one safe word (nativedsp.fault)
_ONE_LOCK = threading.Lock()


def failed() -> str | None:
    """Why the engine didn't load (the app tells the user once), else None: it's running,
    or not tried yet."""
    return _WHY if _TRIED and _ONE is None else None


def get() -> NativeEngine | None:
    """The engine, or None when its DLL won't load (nothing plays: failed() says why)."""
    global _ONE, _TRIED
    with _ONE_LOCK:
        if not _TRIED:
            _TRIED = True
            libs = load()
            _ONE = NativeEngine(libs) if libs else None
        return _ONE
