"""Keeps the part of the app that's in use in RAM when the PC runs short of memory.

When another program fills the memory (a game loading), Windows moves the app out to the
disk, all of it when the app sits in the tray. Each piece the next tick needs then waits
its turn at a busy disk, one after another: the window and every other thread stopped for
10 s to a minute, at any line, with no CPU in use. Measured with the app in the tray, a
4 GB PC, a slow disk and another program taking all of the memory: frozen 51 to 63 s in
total. Only asking for a minimum (SetProcessWorkingSetSizeEx) didn't help: Windows took
the memory below it all the same.

So once the PC is SHORT and Windows has already cut the app down to KEEP_MB, what it left
is what the app uses: that is locked in RAM (VirtualLock), with what the app reads back
later, up to MOST_MB. With memory to spare again (PLENTY) it's all let go of. Nothing is
ever pushed out here, and a PC with memory to spare never locks anything.

That memory is free again (the game closed) doesn't bring the app back: Windows leaves it
on the disk until each piece is asked for, one at a time. So with memory to spare it's
noted now and then what the app has in RAM (its usual part), and when much of that has
gone it's read back on this thread, before the window needs it. In small pieces and only
while nothing else wants the disk: read in one go, the window's own reads waited behind it
and it stood still twice as long as with nothing done."""
from __future__ import annotations

import logging
import sys
import threading
import time

log = logging.getLogger(__name__)

SHORT = 75      # % of the PC's memory in use from which the app's part is locked...
PLENTY = 65     # ...and under which it's let go of
KEEP_MB = 64    # Windows has cut the app down to this: what's left is in use
MOST_MB = 96    # never more than this locked
CHECK_S = 0.5   # while the PC is getting short: a game takes 1 GB in a second or two
HELD_S = 3.0    # with memory locked: a look goes through all of the app's (5 to 14 ms)
CALM_S = 2.0    # with memory to spare
NOTE_S = 30.0   # with memory to spare: between two notes of what the app has in RAM
GONE = 0.6      # less than this share of its usual part in RAM: read back
BACK_MB = 256   # never more than this read back...
PIECE_KB = 256  # ...this much at a time...
BACK_S = 1.0    # ...and for this long between two looks at the PC's memory
ROOM_MB = 48    # what Windows needs on top of what's locked, to lock it at all
PAGE = 4096

_MIN_KEPT_NO_MAX = 0x1 | 0x8   # QUOTA_LIMITS_HARDWS_MIN_ENABLE | _MAX_DISABLE
_NO_MIN_NO_MAX = 0x2 | 0x8     # ..._MIN_DISABLE | _MAX_DISABLE: as Windows starts an app
_USUAL_MIN = 50 * PAGE         # ...with this
_IO_PRIORITY, _VERY_LOW, _NORMAL = 22, 0, 2   # NtSetInformationThread's ThreadIoPriority


class _Windows:
    """The calls, looked up once. Raises OSError / AttributeError where one is missing."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        self._me = k32.GetCurrentProcess()
        self._query = ctypes.WinDLL("psapi").QueryWorkingSet
        self._query.argtypes = (wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD)
        self._size = k32.SetProcessWorkingSetSizeEx
        self._size.argtypes = (wintypes.HANDLE, ctypes.c_size_t, ctypes.c_size_t,
                               wintypes.DWORD)
        self._lock, self._unlock = k32.VirtualLock, k32.VirtualUnlock
        for call in (self._lock, self._unlock):
            call.argtypes = (ctypes.c_void_p, ctypes.c_size_t)
        self._fetch = k32.PrefetchVirtualMemory
        self._fetch.argtypes = (wintypes.HANDLE, ctypes.c_size_t, ctypes.c_void_p,
                                wintypes.ULONG)
        self._read = k32.ReadProcessMemory
        self._read.argtypes = (wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                               ctypes.c_size_t, ctypes.c_void_p)
        self._thread = ctypes.WinDLL("ntdll").NtSetInformationThread
        self._thread.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                 wintypes.ULONG)

    def allow(self, mb: int) -> bool:
        """Let this process lock `mb` (0: back to how Windows starts an app)."""
        if not mb:
            return bool(self._size(self._me, _USUAL_MIN, 1 << 30, _NO_MIN_NO_MAX))
        return bool(self._size(self._me, (mb + ROOM_MB) << 20, 1 << 30, _MIN_KEPT_NO_MAX))

    def in_ram(self):
        """The addresses of this process's pages in RAM now, sorted (numpy)."""
        import numpy as np
        size = 1 << 16
        while size <= 1 << 22:
            got = np.zeros(size + 1, np.uint64)   # (how many, then one entry a page)
            if self._query(self._me, got.ctypes.data, got.nbytes):
                return np.sort(got[1:int(got[0]) + 1] & ~np.uint64(PAGE - 1))
            size *= 4   # (didn't fit)
        return np.zeros(0, np.uint64)

    def lock(self, pages, on: bool = True):
        """Lock (or let go of) `pages`, neighbours in one call; the ones that worked."""
        import numpy as np
        if not len(pages):
            return pages
        call, done = self._lock if on else self._unlock, []
        for run in _runs(pages):
            if call(int(run[0]), len(run) * PAGE):
                done.append(run)
            elif len(run) > 1:   # one page of it is gone: Windows refuses them all
                done.append(run[[bool(call(int(p), PAGE)) for p in run]])
        return np.concatenate(done) if done else pages[:0]

    def give_way(self, on: bool) -> None:
        """This thread's disk reads wait for everyone else's (`on`), or are as any again.
        Not THREAD_MODE_BACKGROUND_BEGIN: that slows the thread itself down too, and it
        would hold Python's lock meanwhile."""
        import ctypes
        level = ctypes.c_ulong(_VERY_LOW if on else _NORMAL)
        self._thread(ctypes.c_void_p(-2), _IO_PRIORITY, ctypes.byref(level), 4)

    def bring_back(self, pages) -> None:
        """Read `pages` back into RAM: asked for together, then each looked at with
        ReadProcessMemory (one that was freed since is only refused)."""
        import numpy as np
        buf = np.zeros(PIECE_KB << 10, np.uint8)
        runs = _runs(pages)
        at = np.array([(int(r[0]), len(r) * PAGE) for r in runs], np.uint64)
        self._fetch(self._me, len(at), at.ctypes.data, 0)
        for start, size in at.tolist():
            self._read(self._me, start, buf.ctypes.data, size, None)


def _runs(pages) -> list:
    """`pages` (sorted) split into stretches of neighbours."""
    import numpy as np
    return np.split(pages, np.flatnonzero(np.diff(pages) != PAGE) + 1) if len(pages) else []


class Keeper:
    def __init__(self, keep_mb: int = KEEP_MB, most_mb: int = MOST_MB):
        self.keep, self.most = keep_mb, most_mb
        self._win = _Windows()
        self._held = None    # the pages locked now (numpy), None: none
        self._usual = None   # the pages it had in RAM with memory to spare (numpy)
        self._noted = 0.0    # when those were last looked at (time.monotonic)
        self._back = None    # the pages still to be read back (numpy), None: none
        self._told = False

    @property
    def held_mb(self) -> float:
        return 0.0 if self._held is None else len(self._held) * PAGE / (1 << 20)

    def check(self, load: int | None, in_ram_bytes: int | None) -> float:
        """One look: `load` % of the PC's memory in use, `in_ram_bytes` of the app in
        RAM. How long to wait for the next one."""
        import numpy as np
        if load is None or in_ram_bytes is None:
            return CALM_S
        if load < PLENTY:
            if self._held is not None:
                self._win.lock(self._held, on=False)
                self._win.allow(0)
                self._held = None
            return self._calm(in_ram_bytes)
        self._back = None   # (no room for it)
        if load < SHORT:
            return CHECK_S
        if self._held is None and in_ram_bytes > self.keep << 20:
            return CHECK_S   # (not cut down yet: can't tell what's in use)
        if self._held is None and not self._win.allow(self.most):
            return CALM_S
        new = self._win.in_ram()
        if self._held is not None:   # (what the app freed since isn't locked any more)
            self._held = np.intersect1d(self._held, new, assume_unique=True)
            new = np.setdiff1d(new, self._held, assume_unique=True)
        room = (self.most << 20) // PAGE - (0 if self._held is None else len(self._held))
        got = self._win.lock(new[:room])
        if len(got):
            self._held = got if self._held is None else np.union1d(self._held, got)
            if not self._told:
                self._told = True
                log.info("the PC is short of memory (%d%% in use): keeping the %.0f MB in "
                         "use in RAM", load, self.held_mb)
        return CHECK_S if self._held is None else HELD_S

    def _calm(self, in_ram_bytes: int) -> float:
        """Memory to spare: note what's in RAM, or read back what Windows moved out.
        How long to wait for the next look."""
        import numpy as np
        if self._back is not None:
            return self._read_on()
        if self._usual is not None and in_ram_bytes < len(self._usual) * PAGE * GONE:
            gone = np.setdiff1d(self._usual, self._win.in_ram(), assume_unique=True)
            self._back = gone[:(BACK_MB << 20) // PAGE]
            log.info("Windows moved the app out of RAM (%.0f MB of its usual %.0f left): "
                     "reading it back", in_ram_bytes / (1 << 20),
                     len(self._usual) * PAGE / (1 << 20))
            return self._read_on()
        if self._usual is None or time.monotonic() - self._noted >= NOTE_S:
            now = self._win.in_ram()
            self._usual = now if self._usual is None else np.union1d(self._usual, now)
            self._noted = time.monotonic()
        return CALM_S

    def _read_on(self) -> float:
        """The next pieces of what's to be read back, for BACK_S."""
        until, piece = time.monotonic() + BACK_S, (PIECE_KB << 10) // PAGE
        self._win.give_way(True)
        try:
            while len(self._back) and time.monotonic() < until:
                now, self._back = self._back[:piece], self._back[piece:]
                self._win.bring_back(now)
        finally:
            self._win.give_way(False)
        if len(self._back):
            return 0.0
        self._back, self._noted = None, time.monotonic()
        self._usual = self._win.in_ram()   # (what the app freed since is forgotten)
        log.info("the app is back in RAM")
        return CALM_S


_stop: threading.Event | None = None


def start() -> None:
    """Once the window is up. Never fails: without it the app runs as before."""
    global _stop
    if sys.platform != "win32" or _stop is not None:
        return
    try:
        keeper = Keeper()
    except (OSError, AttributeError) as e:
        log.info("can't keep the app in RAM: %s", e)
        return
    _stop = threading.Event()
    threading.Thread(target=_watch, args=(keeper, _stop), daemon=True, name="keep-in-ram").start()


def _watch(keeper: Keeper, stop: threading.Event):
    from soundboard.core.diagnostics import hangwatch
    wait = CALM_S
    while not stop.wait(wait):
        try:
            wait = keeper.check(hangwatch.memory_load(), hangwatch.working_set())
        except Exception:  # noqa: BLE001 - only a help: the app runs without it
            log.warning("keeping the app in RAM stopped", exc_info=True)
            return
