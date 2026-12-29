"""Clean mic's Strong: DeepFilterNet, an optional download.

DeepFilterNet (MIT or Apache-2.0, docs/licenses/DeepFilterNet-MIT.txt) takes out nearly
everything but a voice, 48 kHz, 10 ms at a time. Its Windows build is upstream's LADSPA
plugin DLL (~50 MB, the model inside it), so it isn't in the app or its installer:
`download()` fetches that one pinned file from DeepFilterNet's own GitHub release and
keeps it only if its SHA-256 matches, into %APPDATA%\\OnionBoard\\models\\deepfilter.

The plugin runs the model on a worker thread of its own, and its `run()` waits (sleeps)
until that thread has the block ready. It also ends the whole process when it falls
too far behind (it panics). So the audio thread never calls it: `Stream` hands the mic
to a thread of ours that does, and takes back what's ready, and that thread stops
calling it long before the plugin would give up (`_Plugin.run`). One plugin is made
per use ("live", "clip") and kept for the run: closing one leaves its worker behind.
Plugins of one loaded DLL share parts of the model with counts that aren't thread-safe:
two at work at once end the app (heap corruption, an access violation or an illegal
instruction, seconds or hours in). So each use loads a copy of the DLL of its own
(`_load_own`) and the native mic pump has the downloaded file: one plugin at work per copy, ever.
One given up for its late runs is left idle, and a fresh one takes over in its copy.
Windows' 1 ms timer is asked for while one runs (the plugin's waits are 2 ms; at the
default 15.6 ms it fell behind).
"""
from __future__ import annotations

import contextlib
import ctypes
import logging
import os
import shutil
import sys
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from soundboard.core.upkeep import updates
from soundboard.i18n import _
from soundboard.sounds import library

if TYPE_CHECKING:
    from engine.playback.nativeengine import NativeEngine

log = logging.getLogger(__name__)

VERSION = "0.5.6"
TRUSTED = ("https://github.com/Rikorose/DeepFilterNet/releases/download/",)
URL = (f"{TRUSTED[0]}v{VERSION}/"
       f"deep_filter_ladspa-{VERSION}-x86_64-pc-windows-msvc.dll")
SHA256 = "f97e34275eb884b6076a96d261683d2a43c6b2d97ddf9e346bc06f7c8057eb04"
SIZE = 50671104
MAX_SIZE = 64 << 20
NAME = "deep_filter.dll"
USES = ("live", "clip")   # Python's plugins, each with its own copy of the DLL (_load_own)
FEATURE = "addons"   # its switch in Settings > Privacy & security, as other add-ons'

RATE = 48000
FRAME = 480          # its frame: 10 ms at 48 kHz
DELAY = 960          # its output trails its input by two frames (measured: 20 ms)
PRIME = 2 * FRAME    # Stream: silence the output starts with, for our thread's slack
BACKLOG = 8 * FRAME  # Stream: mic waiting to be cleaned, at most (80 ms)
# the plugin's ports after Audio In / Out: attenuation limit (100 dB: no limit), min
# processing threshold, max ERB / DF thresholds, min buffer frames, post-filter beta.
# Its thresholds skip the work on frames that are only noise or already clean voice:
# a third less CPU than its defaults (-15, 35, 35), the same cleaning (measured)
CONTROLS = (100.0, -10.0, 30.0, 20.0, 0.0, 0.0)
GIVE_UP = 40         # late runs before we stop (the plugin panics at ~100)
# ...which may be a crowded PC, not a slow plugin: Normal cleans, and after a break (frames) a
# fresh plugin is tried on silence, a frame for each of the mic's. Strong is back once it kept
# up for TRIAL runs, else another break. The old one is never run again: the delay its late
# runs added never goes (it only says so). Too slow for good: the time after RESTS, or FRESH
# fresh ones made (the same in obengine.cpp: DF_RESTS)
RESTS = 3
FRESH = 10
TRIAL = 1000
TRIAL_LATE = 2       # late in a trial, at most (its first runs)
BREAK = 30 * RATE // FRAME
STALL_S = 0.5        # Stream: this long with nothing back and it has stopped
START_S = 10.0       # ...or this long to start
# a stall may be one hold-up of a busy PC: Strong is tried again after so much mic time,
# then it's off for good (the same in obengine.cpp: DF_AGAIN_S)
AGAIN_S = (2.0, 10.0, 30.0)


def folder() -> Path:
    return library.APP_DIR / "models" / "deepfilter"


def path() -> Path:
    return folder() / NAME


def _copy_path(use: str) -> Path:
    """`use`'s own copy of the DLL (_load_own), next to the download."""
    return folder() / f"deep_filter-{use}.dll"


def downloaded() -> bool:
    """Strong's download is on this PC (and wasn't removed this run)."""
    return path().is_file()


def download(progress: Callable[[int, int], object] | None = None,
             cancelled: Callable[[], bool] | None = None) -> Path:
    """Fetch the DLL (updates.fetch: HTTPS from DeepFilterNet's release only, size
    capped, SHA-256 checked; progress / cancel / Offline as other downloads). Raises
    updates.UpdateError with a message for the user. Call off the UI thread."""
    _sweep()
    return updates.fetch(URL, SHA256, path(), TRUSTED, MAX_SIZE, "model", SIZE,
                         progress, cancelled, FEATURE, resilient=True)


def remove() -> None:
    """Delete the download and its copies. Loaded this run, Windows keeps the file open:
    it's moved aside and deleted on the next download. Raises OSError."""
    for p in (path(), *(_copy_path(use) for use in USES)):
        if not p.exists():
            continue
        try:
            p.unlink()
        except PermissionError:
            p.rename(p.with_name(f"{NAME}.old-{uuid.uuid4().hex[:8]}"))


def _sweep():
    """Delete what remove() had to leave behind."""
    for old in folder().glob(f"{NAME}.old-*") if folder().is_dir() else ():
        try:
            old.unlink()
        except OSError:
            pass


def friendly(e: Exception) -> str:
    """A failed download, as a sentence for the card."""
    if isinstance(e, updates.UpdateError):
        text = str(e)
    elif isinstance(e, OSError):
        text = _("couldn't reach GitHub. Check your internet connection")
    else:
        text = str(e) or type(e).__name__
    return text[:1].upper() + text[1:]


# ---------------------------------------------------------------- the plugin
_ul = ctypes.c_ulong
_fp = ctypes.POINTER(ctypes.c_float)


class _Descriptor(ctypes.Structure):
    _fields_ = [("UniqueID", _ul), ("Label", ctypes.c_char_p), ("Properties", ctypes.c_int),
                ("Name", ctypes.c_char_p), ("Maker", ctypes.c_char_p),
                ("Copyright", ctypes.c_char_p), ("PortCount", _ul),
                ("PortDescriptors", ctypes.c_void_p), ("PortNames", ctypes.c_void_p),
                ("PortRangeHints", ctypes.c_void_p), ("ImplementationData", ctypes.c_void_p),
                ("instantiate", ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, _ul)),
                ("connect_port", ctypes.CFUNCTYPE(None, ctypes.c_void_p, _ul, _fp)),
                ("activate", ctypes.CFUNCTYPE(None, ctypes.c_void_p)),
                ("run", ctypes.CFUNCTYPE(None, ctypes.c_void_p, _ul)),
                ("run_adding", ctypes.c_void_p), ("set_run_adding_gain", ctypes.c_void_p),
                ("deactivate", ctypes.CFUNCTYPE(None, ctypes.c_void_p)),
                ("cleanup", ctypes.CFUNCTYPE(None, ctypes.c_void_p))]


_lock = threading.Lock()
_plugins: dict[str, _Plugin] = {}
_lib: ctypes.CDLL | None = None
_own_libs: dict[str, ctypes.CDLL] = {}   # by use: its own copy of the DLL (_load_own)
_lib_lock = threading.Lock()
_make_lock = threading.Lock()   # plugin(): one is made per use, whoever asks at once
_start_lock = threading.Lock()   # one plugin starts at a time (_one_start)
_load_failed = False   # descriptor_addr: the DLL wouldn't load (said once)
_timer_users = 0


def _fine_timer(on: bool):
    """Windows' 1 ms timer while a plugin runs (counted)."""
    global _timer_users
    if sys.platform != "win32":
        return
    with _lock:
        _timer_users += 1 if on else -1
        first, last = on and _timer_users == 1, not on and _timer_users == 0
    try:
        if first:
            ctypes.windll.winmm.timeBeginPeriod(1)
        elif last:
            ctypes.windll.winmm.timeEndPeriod(1)
    except (OSError, AttributeError):
        pass


_PF_AVX = 39    # PF_AVX_INSTRUCTIONS_AVAILABLE
_PF_AVX2 = 40   # PF_AVX2_INSTRUCTIONS_AVAILABLE


def _cpu_supported() -> bool:
    """This CPU has the AVX2 instructions deep_filter.dll is built for (without them its
    first run takes the whole app down). True when it can't be asked."""
    if sys.platform != "win32":
        return True
    try:
        fn = ctypes.windll.kernel32.IsProcessorFeaturePresent
        return bool(fn(_PF_AVX)) and bool(fn(_PF_AVX2))
    except (OSError, AttributeError):
        return True


def _open(p: Path) -> ctypes.CDLL:
    lib = ctypes.CDLL(str(p))
    lib.ladspa_descriptor.restype = ctypes.POINTER(_Descriptor)
    lib.ladspa_descriptor.argtypes = [_ul]
    return lib


def _check_cpu():
    if not _cpu_supported():
        log.info("DeepFilterNet needs AVX2, which this CPU doesn't have")
        raise RuntimeError(_("it didn't start"))   # (said on the card)


def _load_lib() -> ctypes.CDLL:
    """deep_filter.dll, loaded once (kept for the process): the native mic pump's. Raises
    RuntimeError or OSError."""
    global _lib
    with _lib_lock:
        if _lib is None:
            _check_cpu()
            p = path()
            if not p.is_file():
                raise RuntimeError(_("Strong isn't downloaded"))
            _lib = _open(p)
        return _lib


def _load_own(use: str) -> ctypes.CDLL:
    """The DLL for `use`'s plugin alone, loaded once from a copy of its own: the model's
    shared counts (the module's docstring) are per loaded DLL, and Windows loads a file
    once however often it's asked, a hard link to it too. Raises RuntimeError or OSError."""
    with _lib_lock:
        lib = _own_libs.get(use)
        if lib is None:
            _check_cpu()
            src, p = path(), _copy_path(use)
            if not src.is_file():
                raise RuntimeError(_("Strong isn't downloaded"))
            try:
                _copy(src, p)
            except OSError as ex:
                log.warning("DeepFilterNet's copy for %s wasn't made: %s", use, ex)
                raise RuntimeError(_("it didn't start")) from ex
            lib = _own_libs[use] = _open(p)
        return lib


def _copy(src: Path, dest: Path):
    """`dest` is a whole copy of `src` (kept from an earlier run while it still is one)."""
    a = src.stat()
    if dest.is_file():
        b = dest.stat()
        if b.st_size == a.st_size and abs(b.st_mtime - a.st_mtime) < 3:   # (FAT: 2 s steps)
            return
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f"{NAME}.old-{uuid.uuid4().hex[:8]}")   # (half made: _sweep's)
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


_ahead: threading.Thread | None = None   # load_ahead's thread while it loads


def _load_quietly():
    """load_ahead's thread: deep_filter.dll loaded below normal priority (a new 50 MB DLL
    takes Windows most of a second the first time, more on a slower PC)."""
    global _load_failed
    if sys.platform == "win32":
        try:
            k32 = ctypes.windll.kernel32
            k32.SetThreadPriority(ctypes.c_void_p(k32.GetCurrentThread()), -1)   # below normal
        except (OSError, AttributeError):
            pass
    try:
        _load_lib()
    except (OSError, RuntimeError, AttributeError) as ex:
        _load_failed = True
        log.warning("DeepFilterNet didn't load for the mic pump: %s", ex)


def load_ahead() -> bool:
    """deep_filter.dll is loaded (True), or it's being loaded on a thread of its own and
    this says False at once. For the mic feed's thread, which must never wait for it:
    loading it there held the feed long enough to be reopened as stalled."""
    global _ahead
    if _lib is not None:
        return True
    if _load_failed or not downloaded():
        return False
    with _lock:
        if _ahead is None or not _ahead.is_alive():
            _ahead = threading.Thread(target=_load_quietly, daemon=True,
                                      name="clean-mic-strong-load")
            _ahead.start()
    return _lib is not None


def load_failed() -> bool:
    """deep_filter.dll was there but wouldn't load (said once)."""
    return _load_failed


def descriptor_addr() -> int | None:
    """The address of deep_filter.dll's ladspa_descriptor, for the native mic pump
    (nativeengine.NativeEngine.mic_deepfilter), or None: not downloaded, or it won't
    load (said once)."""
    global _load_failed
    if _load_failed or not downloaded():
        return None
    try:
        return ctypes.cast(_load_lib().ladspa_descriptor, ctypes.c_void_p).value
    except (OSError, RuntimeError, AttributeError) as ex:
        _load_failed = True
        log.warning("DeepFilterNet didn't load for the mic pump: %s", ex)
        return None


def error_text(code: int) -> str:
    """Why Strong stopped in the native mic pump (ob_mp_clean_strong_err's code), as
    Stream.error says it, or "" (0: it hasn't; TRIED_AGAIN, RESTING: it may well come back)."""
    return {1: _("Strong isn't downloaded"), 2: _("it didn't start"),
            3: _("it's too slow on this PC"), 4: _("it stopped answering")}.get(code, "")


TRIED_AGAIN = 5   # the code while a stalled Strong waits for its next try
RESTING = 6       # ...and while one with too many late runs makes up for them

# ...and as the usage count's word (usagelog.EXTRA)
ERROR_WHY = {1: "not-installed", 2: "no-start", 3: "too-slow", 4: "no-answer", RESTING: "busy-pc"}


@contextlib.contextmanager
def _one_start() -> Iterator[None]:
    """Held while a plugin starts, so this module's and the native mic pump's own (which
    takes the engine's side of the lock) don't load their models at the same moment. What
    keeps two plugins from ending the app is a DLL each (_load_own): the model is still
    being copied, on the plugin's own thread, after its start has returned."""
    from engine.playback import nativeengine
    engine = nativeengine.get()
    with _start_lock, engine.deepfilter_starting() if engine else contextlib.nullcontext():
        yield


class _Plugin:
    """One DeepFilterNet (mono) at 48 kHz. `run` is called by one thread at a time
    (`lock`). `broken` says why it can't be used any more, for good."""

    _engine: NativeEngine | None = None   # times its runs (_run)
    resting = False   # too many late runs: a break, then a fresh one tried on silence (rest)
    _use = ""
    _rests = 0        # how many more times it may
    _fresh = FRESH    # ...and fresh ones it may make
    _skip = 0         # frames of its break left

    def __init__(self, use: str):
        from engine.playback import nativeengine
        lib = _load_own(use)
        self._engine = nativeengine.get()
        with _one_start():
            self._start(lib)
        self.lock = threading.Lock()
        self.broken = ""
        self._late = 0    # as the plugin counts its late runs (each adds a frame of delay)
        self._calm = 0
        self._use = use
        self._rests = RESTS if use == "live" else 0   # (a clip is over by then)

    def _start(self, lib):
        ptr = lib.ladspa_descriptor(0)
        if not ptr or ptr.contents.Label != b"deep_filter_mono":
            raise RuntimeError("not DeepFilterNet's plugin")
        d = self._d = ptr.contents
        self._h = d.instantiate(ctypes.byref(d), RATE)
        if not self._h:
            raise RuntimeError("DeepFilterNet didn't start")
        self._in = np.zeros(FRAME, np.float32)
        self._out = np.zeros(FRAME, np.float32)
        self._ctl = [np.array([v], np.float32) for v in CONTROLS]
        for i, a in enumerate([self._in, self._out, *self._ctl]):
            d.connect_port(self._h, i, a.ctypes.data_as(_fp))
        d.activate(self._h)

    def delay(self) -> int:
        """Samples its output trails its input by, now."""
        return DELAY + self._late * FRAME

    def _run(self) -> float:
        """The plugin over one frame: the seconds it took. Not by Python's clock, which
        also counts the wait for Python's lock afterwards: 40 of those, in a second of a
        busy window, looked like a PC too slow for it."""
        if self._engine is not None:
            return self._engine.deepfilter_run(self._d.run, self._h, FRAME)
        t = time.perf_counter()
        self._d.run(self._h, FRAME)
        return time.perf_counter() - t

    def run(self, frame: np.ndarray) -> np.ndarray | None:
        """One frame cleaned (a frame behind: the first answers are silence), or None
        once it's too slow to go on (`broken`, or `resting` for now)."""
        if self.broken or self._skip:   # (given up: run on, it would end the app)
            return None
        if not np.all(np.isfinite(frame)):
            frame = np.nan_to_num(frame, nan=0.0, posinf=0.0, neginf=0.0)
        self._in[:] = frame
        took = self._run() * RATE / FRAME   # of the frame's own length
        # the plugin's own bookkeeping, mirrored: a run as long as its frame adds a
        # frame of delay, 1000 quick ones in a row take one back, and at a second of
        # delay it ends the process. We stop well before. (It can also drop below its
        # first frame of delay; not counted here, so ours is never under its count.)
        if took >= 1.0:
            self._late += 1
            self._calm = 0
            if self.resting and self._late > TRIAL_LATE and self._fresh > 0:
                self._skip = BREAK
            elif not self.resting and self._late >= GIVE_UP and self._rests and self._fresh:
                self._rests -= 1
                self._skip = BREAK
                self.resting = True
                log.warning("DeepFilterNet: %d late frames, resting", self._late,
                            extra={"why": ERROR_WHY[RESTING]})
                return None
            elif self._late >= (TRIAL_LATE + 1 if self.resting else GIVE_UP):
                self.resting = False
                self.broken = _("it's too slow on this PC")
                log.warning("DeepFilterNet: %d late frames, stopped", self._late)
                return None
        else:
            self._calm += 1
            if self._calm >= TRIAL:
                self.resting = False
            if self._calm > 1000 and took < 0.5 and self._late > 0:
                self._late -= 1
                self._calm = 0
        out = self._out.copy()
        if not np.all(np.isfinite(out)):
            out = np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0)
        return out

    def rest(self):
        """One of the mic's frames gone by while `resting`."""
        if self._skip == 0:
            self.run(np.zeros(FRAME, np.float32))
            return
        self._skip -= 1
        if self._skip == 0:
            self._fresh -= 1
            try:
                with _one_start():   # in the same DLL: fine with the old one idle for good
                    self._start(_load_own(self._use))
            except (OSError, RuntimeError) as ex:
                log.warning("DeepFilterNet didn't start again: %s", ex)
                self.broken = _("it didn't start")
            self._late = self._calm = 0


def plugin(use: str) -> _Plugin:
    """The plugin for `use` ("live", "clip"), made the first time (~0.4 s). Raises
    RuntimeError (or OSError when the DLL won't load)."""
    with _make_lock:   # (two made in one DLL would end the app, the spare one too)
        p = _plugins.get(use)
        if p is None:
            p = _plugins[use] = _Plugin(use)
    if p.broken:
        raise RuntimeError(p.broken)
    return p


class Stream:
    """Strong cleaning of a 48 kHz mic. `feed(x)` (the audio thread, never waits)
    gives back as many samples, cleaned, `latency()` late; None while it starts (the
    caller cleans with RNNoise meanwhile). `error` is set once it has stopped for
    good (it didn't load, it's too slow, it stalled): the caller falls back."""

    def __init__(self):
        self.ready = False
        self.error = ""
        self.resting = False   # not ready, and it's not the start (_Plugin.resting)
        self.stalled = False   # ...it was a stall: worth another try
        self._todo: deque[np.ndarray] = deque()   # mic in, for our thread
        self._done: deque[np.ndarray] = deque()   # cleaned frames back
        self._have = np.zeros(PRIME, np.float32)  # cleaned, not given out yet
        self._late = 0      # silence given out when it fell short, for latency()
        self._dropped = 0   # ...and mic left out after a hold-up (_work), which takes it back
        self._short_s = 0.0
        self._wake = threading.Event()
        self._plugin: _Plugin | None = None
        self._stop = False
        self._started = time.monotonic()
        threading.Thread(target=self._work, daemon=True, name="clean-mic-strong").start()

    def latency(self) -> float:
        p = self._plugin
        late = max(self._late - self._dropped, 0)
        return ((p.delay() if p is not None else DELAY) + PRIME + late) / RATE

    def feed(self, x: np.ndarray) -> np.ndarray | None:
        if self.error:
            return None
        if not self.ready:
            if self.resting:
                self._todo.append(x)
                self._wake.set()
                return None
            if time.monotonic() - self._started > START_S:
                self.error = _("it didn't start")
            return None
        self._todo.append(x)
        self._wake.set()
        n = len(x)
        done = self._done
        got = [self._have] if len(self._have) else []
        size = len(self._have)
        while size < n and done:
            f = done.popleft()
            got.append(f)
            size += len(f)
        have = np.concatenate(got) if len(got) > 1 else (got[0] if got else np.zeros(0, np.float32))
        if size >= n:
            self._have = have[n:]
            self._short_s = 0.0
            return have[:n]
        # short: what there is, after silence (that much later from now on)
        self._short_s += (n - size) / RATE
        if self._short_s > STALL_S:
            self.stalled = True
            self.error = _("it stopped answering")
        self._late += n - size
        self._have = np.zeros(0, np.float32)
        return np.concatenate([np.zeros(n - size, np.float32), have])

    def _work(self):
        _fine_timer(True)
        try:
            try:
                p = plugin("live")
            except Exception as ex:  # noqa: BLE001 - said on the card, Normal cleans
                self.error = str(ex)
                log.warning("Clean mic Strong didn't start: %s", ex)
                return
            with p.lock:
                p.run(np.zeros(FRAME, np.float32))   # what's left from an earlier use
                self._plugin = p
                self.resting = p.resting   # (from an earlier use)
                self.ready = not p.resting
                pending = np.zeros(0, np.float32)
                while not self._stop:
                    self._wake.wait(0.05)
                    self._wake.clear()
                    got = [pending]
                    while self._todo:
                        got.append(self._todo.popleft())
                    pending = np.concatenate(got) if len(got) > 1 else pending
                    # after a hold-up only the newest BACKLOG: feed() gave out silence in
                    # the meantime, so cleaning the rest would only add its length of delay
                    # for good (the native pump's worker does the same)
                    if len(pending) > BACKLOG:
                        self._dropped += len(pending) - BACKLOG
                        pending = pending[-BACKLOG:]
                    i = 0
                    while len(pending) - i >= FRAME and not self._stop:
                        if self.resting:
                            p.rest()
                            i += FRAME
                            if p.broken:
                                self.error = p.broken
                                return
                            if not p.resting:   # as at the start
                                self._todo.clear()
                                self._done.clear()
                                self._have = np.zeros(PRIME, np.float32)
                                self._late = self._dropped = 0
                                self._short_s = 0.0
                                pending, i = np.zeros(0, np.float32), 0
                                self.ready = True   # (first: feed() never sees neither)
                                self.resting = False
                                log.info("Clean mic Strong is back")
                            continue
                        y = p.run(pending[i:i + FRAME])
                        if y is None and p.resting:
                            self.resting, self.ready = True, False
                            continue
                        if y is None:
                            self.error = p.broken
                            return
                        self._done.append(y)
                        i += FRAME
                    pending = pending[i:]
        finally:
            _fine_timer(False)

    def close(self):
        self._stop = True
        self._wake.set()


def clean_clip(m: np.ndarray) -> np.ndarray:
    """A whole 48 kHz recording cleaned, lined up with it and the same length (Hear
    the difference's After). Off the UI thread; about a third of the clip's length
    (each frame is given a few ms, so the plugin never runs late). Raises
    RuntimeError."""
    p = plugin("clip")
    n = len(m)
    x = np.concatenate([np.asarray(m, np.float32), np.zeros(DELAY + 4 * FRAME, np.float32)])
    x = np.concatenate([x, np.zeros(-len(x) % FRAME, np.float32)])
    out = np.empty(len(x), np.float32)
    _fine_timer(True)
    try:
        with p.lock:
            p.run(np.zeros(FRAME, np.float32))
            lag = p.delay()
            for i in range(0, len(x), FRAME):
                y = p.run(x[i:i + FRAME])
                if y is None:
                    raise RuntimeError(p.broken)
                out[i:i + FRAME] = y
                time.sleep(0.003)
    finally:
        _fine_timer(False)
    return out[lag:lag + n]

