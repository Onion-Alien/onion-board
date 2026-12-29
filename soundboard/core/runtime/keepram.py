"""Keeps the app in RAM, so the window never has to wait for a slow disk.

When another program fills the memory (a game loading), Windows moves the app out to the
disk, all of it when the app sits in the tray. Each piece the next tick needs then waits
its turn at a busy disk, one after another: the window and every other thread stopped for
10 s to a minute, at any line, with no CPU in use. And it stays out once the memory is free
again: with half of it free, the first clicks on the window still took half a minute.
Only asking for a minimum (SetProcessWorkingSetSizeEx) didn't help: Windows took the memory
below it all the same.

So with memory to spare what the app has in RAM is locked there (VirtualLock), up to a
small share of the PC's memory (share_mb). An app started on a PC that's already SHORT has
been cut down before that: once it's at KEEP_MB, what Windows left is what it uses, and
that is locked. Nothing is ever pushed out here, and locking takes no memory the app
didn't have already."""
from __future__ import annotations

import logging
import sys
import threading

log = logging.getLogger(__name__)

SHORT = 75      # % of the PC's memory in use from which only what Windows left is locked
KEEP_MB = 64    # Windows has cut the app down to this: what's left is in use
LEAST_MB = 96   # never more than this locked on a small PC...
MOST_MB = 160   # ...and than this on any
SHARE = 0.02    # of the PC's memory, between those two
CHECK_S = 0.5   # nothing locked yet on a PC that's short: a game takes 1 GB in a second or two
HELD_S = 3.0    # short, with memory locked: a look goes through all of the app's (5 to 14 ms)
CALM_S = 15.0   # with memory to spare
ROOM_MB = 48    # what Windows needs on top of what's locked, to lock it at all
PAGE = 4096

_MIN_KEPT_NO_MAX = 0x1 | 0x8   # QUOTA_LIMITS_HARDWS_MIN_ENABLE | _MAX_DISABLE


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
        self._lock = k32.VirtualLock
        self._lock.argtypes = (ctypes.c_void_p, ctypes.c_size_t)

    def allow(self, mb: int) -> bool:
        """Let this process lock `mb`."""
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

    def lock(self, pages):
        """Lock `pages`, neighbours in one call; the ones that worked."""
        import numpy as np
        if not len(pages):
            return pages
        starts = np.flatnonzero(np.diff(pages, prepend=pages[0]) != PAGE)
        done = []
        for run in np.split(pages, starts[starts > 0]):
            if self._lock(int(run[0]), len(run) * PAGE):
                done.append(run)
            elif len(run) > 1:   # one page of it is gone: Windows refuses them all
                done.append(run[[bool(self._lock(int(p), PAGE)) for p in run]])
        return np.concatenate(done) if done else pages[:0]


def share_mb(total: int | None) -> int:
    """How much of the app may be locked on a PC with `total` bytes of memory."""
    return int(min(MOST_MB, max(LEAST_MB, (total or 0) * SHARE / (1 << 20))))


class Keeper:
    def __init__(self, keep_mb: int = KEEP_MB, most_mb: int = LEAST_MB):
        self.keep, self.most = keep_mb, most_mb
        self._win = _Windows()
        self._held = None    # the pages locked now (numpy), None: none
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
        if load >= SHORT and self._held is None and in_ram_bytes > self.keep << 20:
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
            # (not union1d: it loads 3 MB of numpy nothing else here uses)
            self._held = (got if self._held is None
                          else np.sort(np.concatenate((self._held, got))))
            if not self._told:
                self._told = True
                log.info("keeping %.0f MB of the app in RAM (%d%% of the PC's memory in use)",
                         self.held_mb, load)
        if load < SHORT:
            return CALM_S
        return CHECK_S if self._held is None else HELD_S


_stop: threading.Event | None = None


def start() -> None:
    """Once the window is up. Never fails: without it the app runs as before."""
    global _stop
    if sys.platform != "win32" or _stop is not None:
        return
    from soundboard.core.diagnostics import hangwatch
    try:
        keeper = Keeper(most_mb=share_mb(hangwatch.memory_total()))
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
