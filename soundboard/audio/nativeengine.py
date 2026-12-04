"""The native playback engine (native/engine/obengine.cpp): pad sounds played from C++ with
no Python on the audio thread, or None when it's off or not there.

Off unless ONIONBOARD_NATIVE_ENGINE=1: an early test of moving playback out of Python. While
it's on, a pad sound heard in your headphones plays from the C++ stream instead of the
headphones' Python callback; the Python voice still runs there, silent, for its place, its
progress bar and the outputs the engine doesn't do yet (Engine._native_fits says which
sounds it takes, Engine._native_keeps when one goes back to Python mid-play).

The DLL plays straight from the sound's own array: nothing is copied. This keeps each array
alive until the DLL says it let go of it (a sound that's played on is unloaded after
IDLE_S). Calls go through PyDLL: each is a few microseconds (a queue push or an atomic),
except open and close, which wait on the device and let go of Python's lock."""
from __future__ import annotations

import ctypes
import itertools
import logging
import os
import sys
import threading
import time
from ctypes import c_char_p, c_double, c_float, c_int, c_int64, c_uint32, c_void_p
from pathlib import Path
from typing import Any

import numpy as np

log = logging.getLogger(__name__)

ABI = 1
NAME = "obengine.dll" if sys.platform == "win32" else "libobengine.so"
ENV = "ONIONBOARD_NATIVE_ENGINE"
RATE = 48000
PERIOD_MS = 10
IDLE_S = 30.0          # a sound not played on the engine for this long is let go of
# (being let go of, it plays from Python: the DLL ignores a play queued after its unload)
FREE, READY, RELEASED = 0, 1, 2


def _path() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "engine" / NAME
    return Path(__file__).resolve().parents[2] / "build" / "engine" / NAME


def wanted() -> bool:
    """The switch: on only with ONIONBOARD_NATIVE_ENGINE=1."""
    return os.environ.get(ENV, "").strip() == "1"


def _declare(lib):
    u, i, i64, f, vp = c_uint32, c_int, c_int64, c_float, c_void_p
    for name, args, res in (
        ("ob_eng_abi", [], i),
        ("ob_eng_open", [c_char_p, i, i], i),
        ("ob_eng_close", [], None),
        ("ob_eng_running", [], i),
        ("ob_eng_epoch", [], i),
        ("ob_eng_device_rate", [], i),
        ("ob_eng_load", [vp, i64, i], i),
        ("ob_eng_unload", [i], i),
        ("ob_eng_state", [i], i),
        ("ob_eng_users", [i], i),
        ("ob_eng_forget", [i], i),
        ("ob_eng_play", [u, i, f, i, i64, f, f, c_double], i),
        ("ob_eng_stop", [u, f], i),
        ("ob_eng_pause", [u, i], i),
        ("ob_eng_seek", [u, f], i),
        ("ob_eng_gain", [u, f], i),
        ("ob_eng_speed", [u, c_double], i),
        ("ob_eng_kill", [u], i),
        ("ob_eng_master", [f], None),
        ("ob_eng_peak", [], f),
        ("ob_eng_voices", [], i),
        ("ob_eng_stats", [vp], None),
        ("ob_eng_render", [vp, i], i),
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
    except (OSError, AttributeError) as ex:
        log.warning("native playback engine not loaded (%s): sounds play from Python", ex)
        return None
    return lib, hold


def playable(data: Any) -> bool:
    """Can the engine play this array straight from its memory?"""
    return (type(data) is np.ndarray and data.ndim == 2 and data.shape[1] == 2
            and data.dtype in (np.float32, np.int16) and data.flags.c_contiguous
            and len(data) > 0)


class NativeEngine:
    """One per process: the DLL's state is global. Everything but kill, master, peak and
    alive runs on threads that aren't audio threads, one at a time (`lock`)."""

    def __init__(self, libs: tuple[Any, Any]):
        self.lib, self.hold = libs
        self.lock = threading.Lock()
        self.epoch = int(self.hold.ob_eng_epoch())
        self.device: str | None = None     # the device it plays on (None: closed)
        # id(array) -> [array, sound id, last played (monotonic)]: held while the DLL has it
        self._sounds: dict[int, list] = {}
        self._ids = itertools.count(1)
        self._master = -1.0
        self._reaped = 0.0

    # ------------------------------------------------------------------ device
    def open(self, name: str | None, null: bool = False) -> bool:
        """Play on `name` (None: the default device; `null`: no real device, for tests)."""
        with self.lock:
            r = self.lib.ob_eng_open((name or "").encode("utf-8"), 1 if null else 0, PERIOD_MS)
            self.epoch = int(self.hold.ob_eng_epoch())
            self._master = -1.0
            self._reap(force=True)
            self.device = (name or "") if r == 0 else None
        if r:
            log.info("native playback engine: can't open %r (%d): sounds play from Python",
                     name, r)
        else:
            log.info("native playback engine playing on %r at %d Hz", name or "default",
                     self.hold.ob_eng_device_rate())
        return r == 0

    def close(self):
        with self.lock:
            self.lib.ob_eng_close()
            self.epoch = int(self.hold.ob_eng_epoch())
            self.device = None
            self._reap(force=True)

    def alive(self) -> bool:
        """The stream is playing (safe from the audio thread)."""
        return self.device is not None and bool(self.hold.ob_eng_running())

    # ------------------------------------------------------------------ sounds
    def _sound(self, data: np.ndarray) -> int:
        e = self._sounds.get(id(data))
        if e is not None and e[0] is data:
            if e[2] < 0:   # being let go of (_reap): plays from Python till that's done
                return -1
            e[2] = time.monotonic()
            return e[1]
        sid = int(self.hold.ob_eng_load(data.ctypes.data, len(data),
                                        1 if data.dtype == np.int16 else 0))
        if sid >= 0:
            self._sounds[id(data)] = [data, sid, time.monotonic()]
        return sid

    def _reap(self, force: bool = False):
        """Let go of the arrays the DLL let go of; unload the ones played on long ago
        (looked at once a second at most: a press mustn't walk every sound)."""
        now = time.monotonic()
        if not force and now - self._reaped < 1.0:
            return
        self._reaped = now
        for key, (_data, sid, last) in list(self._sounds.items()):
            st = int(self.hold.ob_eng_state(sid))
            if st == RELEASED or (force and st != READY):
                self.hold.ob_eng_forget(sid)
                del self._sounds[key]
            elif (st == READY and 0 <= last < now - IDLE_S and not self.hold.ob_eng_users(sid)
                  and self.hold.ob_eng_unload(sid)):
                self._sounds[key][2] = -1.0   # (asked: RELEASED once the audio thread's done)

    def held(self) -> int:
        return len(self._sounds)

    # ------------------------------------------------------------------ voices
    def play(self, data: np.ndarray, gain: float, loop: bool = False, start: int = 0,
             fade_in: float = 0.0, fade_out: float = 0.0, speed: float = 1.0) -> int:
        """Start `data` (48 kHz stereo, see playable); its handle, or 0 (not taken)."""
        if not playable(data):
            return 0
        with self.lock:
            if self.device is None:
                return 0
            self._reap()
            sid = self._sound(data)
            if sid < 0:
                return 0
            h = next(self._ids) & 0xFFFFFFFF or next(self._ids)
            ok = self.hold.ob_eng_play(h, sid, float(gain), int(bool(loop)), int(start),
                                       float(fade_in), float(fade_out), float(speed))
            return h if ok else 0

    def stop(self, handle: int, fade: float = 0.0) -> bool:
        with self.lock:
            return bool(self.hold.ob_eng_stop(handle, float(fade)))

    def stop_all(self, fade: float = 0.0) -> bool:
        return self.stop(0, fade)

    def pause(self, handle: int, on: bool) -> bool:
        with self.lock:
            return bool(self.hold.ob_eng_pause(handle, int(bool(on))))

    def seek(self, handle: int, frac: float) -> bool:
        with self.lock:
            return bool(self.hold.ob_eng_seek(handle, float(frac)))

    def gain(self, handle: int, gain: float) -> bool:
        with self.lock:
            return bool(self.hold.ob_eng_gain(handle, float(gain)))

    def speed(self, handle: int, speed: float) -> bool:
        with self.lock:
            return bool(self.hold.ob_eng_speed(handle, float(speed)))

    # ------------------------------------------- safe from the Python audio thread
    def kill(self, handle: int) -> bool:
        """Fade one out at once, without the queue or the lock."""
        return bool(self.hold.ob_eng_kill(handle))

    def master(self, vol: float):
        if vol != self._master:
            self._master = vol
            self.hold.ob_eng_master(float(vol))

    def peak(self) -> float:
        return float(self.hold.ob_eng_peak())

    def voices(self) -> int:
        return int(self.hold.ob_eng_voices())

    def stats(self) -> tuple[int, int, int]:
        """(blocks mixed, frames mixed, commands or plays dropped)."""
        a = (c_int64 * 3)()
        self.hold.ob_eng_stats(ctypes.addressof(a))
        return int(a[0]), int(a[1]), int(a[2])

    def render(self, frames: int) -> np.ndarray:
        """One block of the mix with no device open (tests)."""
        out = np.zeros((frames, 2), np.float32)
        with self.lock:
            if self.hold.ob_eng_render(out.ctypes.data, frames):
                raise RuntimeError("the engine is playing on a device: it mixes there")
        return out


_ONE: NativeEngine | None = None
_TRIED = False
_ONE_LOCK = threading.Lock()


def get() -> NativeEngine | None:
    """The engine when the switch is on and the DLL loads, else None (sounds play from
    Python, as always)."""
    global _ONE, _TRIED
    if not wanted():
        return None
    with _ONE_LOCK:
        if not _TRIED:
            _TRIED = True
            libs = load()
            _ONE = NativeEngine(libs) if libs else None
        return _ONE
