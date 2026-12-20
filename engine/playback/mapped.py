"""Sounds stay on disk: their decoded cache files are memory-mapped, not read in.

A board of 100 three-minute songs held ~3.5 GB of int16 audio in RAM from the start,
almost none of it playing. Short sounds were read in up to RAM_BUDGET (64 MB) at every
start, played or not: now they're mapped too, and read in by their first press.

A mapped file costs no RAM until its pages are read, and
what has been read is the system's file cache, which Windows takes back when it needs
the memory (it isn't counted as the app's own memory either).

The catch is the audio thread: reading a page that isn't in memory yet waits for the
disk, and on a slow drive that's a stutter. So a press warms the sound first (warm):
the first second is read on a worker thread (warm_soon), and the system is asked to read
the next couple of minutes in the background (PrefetchVirtualMemory); while it plays,
the engine keeps asking for the minutes ahead and reads the next few seconds in
itself (Engine._read_ahead, touch). So the audio thread only ever finds pages already
in memory. The press waits for that read at most WARM_WAIT_S: a sleeping drive or a
PC short of memory took up to two minutes, with the window frozen all along. Past
that the sound is let go silent (Voice.warm) and starts once its first second is in.
Never the whole file at once: asking
for a 2-hour song's 1.4 GB took 70 ms on the pressing thread, at every press and
seek, and far longer from a slow drive.

A mapped file can be deleted (its arrays play on, its name is free at once), but
Windows won't replace one while any array still points into it, nor delete one mapped by
numpy instead of _View. library.unlink_cache (deletes) and store_cached (replaces) cope
with that: what can't go now is left for prune_cache, which runs after each load and at
start-up.
"""
from __future__ import annotations

import collections
import ctypes
import logging
import mmap
import os
import sys
import threading
import weakref
from pathlib import Path

import numpy as np

from soundboard.core.runtime import pollthread

log = logging.getLogger(__name__)

SR = 48000
FRAME_BYTES = 4                   # int16 stereo
MAP_MIN_BYTES = 10 * SR * FRAME_BYTES   # sounds over ~10 s are always mapped...
RAM_BUDGET = 0                    # ...and shorter ones once this much is held in RAM:
                                  # none, so nothing is read in until it's pressed
WARM_S = 1.0                      # read on a worker thread before it plays
WARM_WAIT_S = 0.15                # a press waits this long for it, then plays when it's in
AHEAD_S = 120.0                   # asked for in the background ahead of where it plays
NEAR_S = 5.0                      # ...and read in by the read-ahead thread itself (touch)

_lock = threading.Lock()
_held = 0   # bytes of in-RAM audio from load()/adopt() still alive, against RAM_BUDGET
_counted: set[int] = set()   # id() of those arrays: each counted once, however often adopted


def _give_back(key: int, nbytes: int) -> None:
    global _held
    with _lock:
        _counted.discard(key)
        _held = max(0, _held - nbytes)


def _count(data: np.ndarray, reserved: int = 0) -> None:
    """`data` holds its bytes of RAM_BUDGET until it's freed, whichever way it goes
    (Release RAM, Lite packing it away, a sound removed, its effects applied again):
    given back by the array's own end, so a sound that leaves another way can't keep
    them and push every later sound out to disk. `reserved`: bytes load() already
    took for it."""
    global _held
    key = id(data)
    with _lock:
        _held = max(0, _held - reserved)
        if key in _counted:
            return
        _counted.add(key)
        _held += data.nbytes
    weakref.finalize(data, _give_back, key, data.nbytes)


def held() -> int:
    """Bytes of in-RAM audio counted against RAM_BUDGET now."""
    return _held


def load(path: Path) -> np.ndarray:
    """np.load of a cache file: mapped read-only if it's long or the RAM budget is
    spent, else read in. A plain ndarray either way (a np.memmap subclass would run
    Python code on every slice the audio thread takes)."""
    global _held
    size = path.stat().st_size
    with _lock:
        in_ram = size < MAP_MIN_BYTES and _held + size <= RAM_BUDGET
        if in_ram:
            _held += size   # taken now, so two loads at once can't both squeeze in
    if not in_ram:
        return _map(path)
    try:
        data = np.load(path)
    except BaseException:
        _give_back(-1, size)
        raise
    _count(data, reserved=size)
    return data


def adopt(data: np.ndarray, path: Path) -> np.ndarray:
    """`data` was just written to `path` (store_cached): the mapped file instead of
    the copy in RAM when load() would map it, so a sound decoded, imported or given
    effects just now doesn't stay in RAM until the next start."""
    with _lock:
        in_ram = id(data) in _counted or (
            data.nbytes < MAP_MIN_BYTES and _held + data.nbytes <= RAM_BUDGET)
    if in_ram:
        _count(data)
        return data
    try:
        return _map(path)
    except (OSError, ValueError):
        return data


def _map(path: Path) -> np.ndarray:
    """The cache file mapped read-only, as a plain ndarray: through _View where it can
    (Windows), else numpy's own mapping. A str for numpy, not the Path: it resolves a
    Path once mapped, another trip to the disk."""
    if _create_file is not None:
        try:
            return _View.array(path)
        except (OSError, ValueError):
            log.debug("couldn't map %s through ctypes", path, exc_info=True)
    return np.asarray(np.load(str(path), mmap_mode="r"))


def is_stream(a) -> bool:
    """Is `a` a long sound read from its own file (sounds.stream.Streamed), not an array?"""
    return type(a) is not np.ndarray and getattr(a, "is_stream", False)


def on_disk(a) -> bool:
    """Does `a` live on disk (mapped, or read from its file as it plays)? Then no copy
    of all of it is made (resampled, prepared): that would read it all into RAM."""
    return is_stream(a) or is_mapped(a)


def is_mapped(a: np.ndarray) -> bool:
    """Does `a` (or what it's a view of) live in a mapped file?"""
    b: object = a
    while b is not None:
        if isinstance(b, (np.memmap, mmap.mmap, _View)):
            return True
        b = getattr(b, "base", None)
    return False


# PrefetchVirtualMemory (Windows 8+): reads the ranges in with large I/Os in the
# background, into the file cache, so the audio thread's reads are soft faults
if sys.platform == "win32":
    class _Range(ctypes.Structure):
        _fields_ = [("VirtualAddress", ctypes.c_void_p), ("NumberOfBytes", ctypes.c_size_t)]

    try:
        _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _prefetch = _k32.PrefetchVirtualMemory
        _prefetch.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(_Range),
                              ctypes.c_ulong]
        _prefetch.restype = ctypes.c_int
        _k32.GetCurrentProcess.restype = ctypes.c_void_p
        _proc = _k32.GetCurrentProcess()
    except (OSError, AttributeError):
        _prefetch = None
else:
    _prefetch = None

# _View: a file mapped through ctypes, which lets go of Python's lock for each call
_GENERIC_READ, _SHARE_ALL, _OPEN_EXISTING = 0x80000000, 7, 3
_PAGE_READONLY, _FILE_MAP_READ = 0x02, 0x04
_INVALID = ctypes.c_void_p(-1).value
if sys.platform == "win32":
    try:
        _fk32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _create_file = _fk32.CreateFileW
        _create_file.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong,
                                 ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
                                 ctypes.c_void_p]
        _create_file.restype = ctypes.c_void_p
        _create_mapping = _fk32.CreateFileMappingW
        _create_mapping.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong,
                                    ctypes.c_ulong, ctypes.c_ulong, ctypes.c_wchar_p]
        _create_mapping.restype = ctypes.c_void_p
        _map_view = _fk32.MapViewOfFile
        _map_view.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
                              ctypes.c_ulong, ctypes.c_size_t]
        _map_view.restype = ctypes.c_void_p
        _unmap_view = _fk32.UnmapViewOfFile
        _unmap_view.argtypes = [ctypes.c_void_p]
        _unmap_view.restype = ctypes.c_int
        _close_handle = _fk32.CloseHandle
        _close_handle.argtypes = [ctypes.c_void_p]
        _close_handle.restype = ctypes.c_int
    except (OSError, AttributeError):
        _create_file = None
else:
    _create_file = None


class _View:
    """A whole file mapped read-only through ctypes (Windows), unmapped once the last
    array using it is gone. On Windows mmap.mmap maps the file holding Python's lock,
    and mapping a big file just written takes a while (longer while the virus scanner
    reads it through): every thread stopped, the window too, for up to half a second
    as each long song went in. ctypes lets go of the lock for each call."""

    def __init__(self, path: Path):
        self._file = self._map = self._addr = None
        # the file's name, as np.memmap keeps it (mic.sharestore keys a sound's saved
        # cut shares by it); abspath, not resolve(): no trip to the disk
        self.filename = os.path.abspath(path)
        assert _create_file is not None   # only made where it's there (_map)
        size = path.stat().st_size
        # shared for delete too, unlike mmap.mmap: a sound's old cache goes while
        # something still holds its array (what just played, a preview), so saving an
        # edit over its file doesn't wait for that, or fail. The array stays whole
        h = _create_file(str(path), _GENERIC_READ, _SHARE_ALL, None,
                         _OPEN_EXISTING, 0, None)
        if not h or h == _INVALID:
            raise ctypes.WinError(ctypes.get_last_error())
        self._file = h
        try:
            self._map = _create_mapping(h, None, _PAGE_READONLY, 0, 0, None)
            if not self._map:
                raise ctypes.WinError(ctypes.get_last_error())
            self._addr = _map_view(self._map, _FILE_MAP_READ, 0, 0, 0)
            if not self._addr:
                raise ctypes.WinError(ctypes.get_last_error())
        except BaseException:
            self.close()
            raise
        self.size = size

    @classmethod
    def array(cls, path: Path) -> np.ndarray:
        """The .npy at `path`, its data in a _View (the array's base)."""
        with open(path, "rb") as f:
            version = np.lib.format.read_magic(f)
            read = (np.lib.format.read_array_header_1_0 if version == (1, 0)
                    else np.lib.format.read_array_header_2_0)
            shape, fortran, dtype = read(f)
            offset = f.tell()
        if fortran or dtype.hasobject:
            raise ValueError("not a plain C-order array")
        count = int(np.prod(shape, dtype=np.int64))
        view = cls(path)
        if offset + count * dtype.itemsize > view.size:
            raise ValueError("the file is shorter than its header says")
        return np.frombuffer(view, dtype=dtype, count=count, offset=offset).reshape(shape)

    def __buffer__(self, flags):
        if not self._addr:
            raise ValueError("unmapped")
        raw = (ctypes.c_char * self.size).from_address(self._addr)
        return memoryview(raw).cast("B").toreadonly()

    def close(self):
        if self._addr:
            _unmap_view(self._addr)
            self._addr = None
        if self._map:
            _close_handle(self._map)
            self._map = None
        if self._file:
            _close_handle(self._file)
            self._file = None

    def __del__(self):
        self.close()


_scratch = ctypes.create_string_buffer(int(WARM_S * SR) * FRAME_BYTES)
_scratch_lock = threading.Lock()


def prefetch(a: np.ndarray, frame: int = 0, seconds: float | None = None,
             wrap: bool = False) -> None:
    """Ask the system to read `seconds` (AHEAD_S) of a mapped sound from `frame` on
    into memory, in the background (large I/Os into the file cache, so the audio thread's reads are
    soft faults). wrap: what runs past the end carries on from the start (a loop).
    Does nothing for audio in RAM."""
    if (_prefetch is None or not len(a) or not a.flags.c_contiguous
            or not is_mapped(a)):
        return
    try:
        base, row, n = a.ctypes.data, a.strides[0], len(a)
        frame = min(max(int(frame), 0), n - 1)
        k = max(1, int((AHEAD_S if seconds is None else seconds) * SR))
        ranges = [(base + frame * row, min(k, n - frame) * row)]
        rest = k - (n - frame)
        if wrap and rest > 0 and frame > 0:
            ranges.append((base, min(rest, frame) * row))
        arr = (_Range * len(ranges))(*[_Range(p, m) for p, m in ranges])
        _prefetch(_proc, len(ranges), arr, 0)
    except Exception:  # noqa: BLE001 - a hint only: playing works without it
        log.debug("couldn't prefetch a mapped sound", exc_info=True)


def touch(a: np.ndarray, frame: int = 0, seconds: float = NEAR_S, wrap: bool = False) -> None:
    """Read the next `seconds` of a mapped sound from `frame` on into memory now, on
    this thread, with the GIL released (ctypes.memmove), so the audio thread's reads
    there are soft faults. A prefetch alone isn't enough on a PC short of memory: what
    it read sits in the file cache, which Windows hands to other programs again, and a
    song's pages read a minute ago were gone by the time it played them. The audio
    thread then read them from disk itself, holding the GIL: seconds on a busy drive,
    with the headphones and what others hear stopped too. wrap: what runs past the end
    carries on from the start (a loop). Does nothing for audio in RAM."""
    if not len(a) or not a.flags.c_contiguous or not is_mapped(a):
        return
    try:
        n, row = len(a), a.strides[0]
        frame = min(max(int(frame), 0), n - 1)
        k = max(1, int(seconds * SR))
        parts = [(frame, min(k, n - frame))]
        rest = k - (n - frame)
        if wrap and rest > 0 and frame > 0:
            parts.append((0, min(rest, frame)))
        base, chunk = a.ctypes.data, len(_scratch)
        with _scratch_lock:
            for f0, m in parts:
                at, left = base + f0 * row, m * row
                while left > 0:
                    step = min(left, chunk)
                    ctypes.memmove(_scratch, at, step)
                    at += step
                    left -= step
    except Exception:  # noqa: BLE001 - a hint only: playing works without it
        log.debug("couldn't read ahead in a mapped sound", exc_info=True)


def warm(a: np.ndarray, frame: int = 0) -> None:
    """Get a mapped sound ready to play from `frame`: its first second is read now
    (with the GIL released: ctypes.memmove, so a slow disk holds up only this
    thread, never the audio callback) and the next AHEAD_S are prefetched.
    Does nothing for audio in RAM."""
    if not len(a) or not a.flags.c_contiguous or not is_mapped(a):
        return
    prefetch(a, frame, wrap=True)
    try:
        frame = min(max(int(frame), 0), len(a) - 1)
        at = a.ctypes.data + frame * a.strides[0]
        n = min(a.ctypes.data + a.nbytes - at, len(_scratch))
        with _scratch_lock:
            ctypes.memmove(_scratch, at, n)
    except Exception:  # noqa: BLE001 - a hint only: playing works without it
        log.debug("couldn't warm a mapped sound", exc_info=True)


# One thread kept for every press's warm(), not a new one each time: a press runs on
# the UI or hotkey thread, and Thread.start waits there until the new thread runs
# (core.pollthread: 10 s to 2 min on a PC short of memory). All the cache files are
# in one folder on one drive, so warms one after another are as quick as side by side.
_warmer = pollthread.PollThread("warm")
_warm_jobs: collections.deque = collections.deque()   # (Warming, items) not started yet


def _warm_next() -> None:
    """The oldest Warming's reads. A module function holding nothing once it's done:
    a mapped array still referenced keeps its file from being deleted on Windows."""
    w, items = _warm_jobs.popleft()
    w._run(items)


class Warming:
    """warm() of some mapped sounds, on the warm thread: `done` once they're in.
    The audio thread checks `done` (a plain read) and holds a voice silent until then."""

    __slots__ = ("_ev",)

    def __init__(self, items: list[tuple[np.ndarray, int]]):
        self._ev = threading.Event()
        _warm_jobs.append((self, items))
        _warmer.run(_warm_next)

    def _run(self, items):
        try:
            for a, frame in items:
                if is_stream(a):   # a long sound read from its file: its second decoded
                    a.warm(frame)
                else:
                    warm(a, frame)
        finally:
            self._ev.set()

    @property
    def done(self) -> bool:
        return self._ev.is_set()

    def wait(self, seconds: float) -> bool:
        return self._ev.wait(seconds)


def warm_soon(items: list[tuple[np.ndarray, int]],
              wait: float | None = None) -> Warming | None:
    """warm() each (sound, frame) on a worker thread, never on this one: a slow disk
    froze the window for as long as the read took. Waits up to `wait` (WARM_WAIT_S) for
    it. None: nothing to warm, or it's in already; else the Warming still going, which
    the voice holds on to so it stays silent until it's done."""
    items = [(a, f) for a, f in items
             if len(a) and (is_stream(a) or (a.flags.c_contiguous and is_mapped(a)))]
    if not items:
        return None
    w = Warming(items)
    return None if w.wait(WARM_WAIT_S if wait is None else wait) else w
