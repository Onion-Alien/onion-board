"""One thread kept for the app's life, for a timer's small look-up that runs again and
again (Windows' default output every 1.5 s, Discord's settings every 10 s).

Those used to start a new thread every time. On the UI thread, Thread.start waits until
the new thread is running, and a new thread first has to get through Windows' start-up
of it (every loaded DLL is told about it, one thread at a time) and then Python's lock:
2.0.4's window was caught in that wait in freezes of 10 s and more. Handing the job to
a thread that's already running never waits."""
from __future__ import annotations

import _thread
import logging
import queue
import sys
import threading
from collections.abc import Callable

from soundboard.core.runtime import threadnames

log = logging.getLogger(__name__)


class Started:
    """A thread from start(): its ``ident``, ``is_alive()`` and ``join()``, like a
    Thread's."""

    def __init__(self):
        self.ident: int | None = None
        self._done = threading.Event()

    def is_alive(self) -> bool:
        return not self._done.is_set()

    def join(self, timeout: float | None = None) -> None:
        self._done.wait(timeout)


def start(fn: Callable[[], object], name: str) -> Started:
    """Run fn() on a new daemon thread named ``name``, without waiting for it to get
    going. ``Thread.start`` waits for that with no limit; with the PC swapping, the
    first start of a long-lived thread from a UI tick held the window 30 s to 2 min."""
    started = Started()

    def body():
        threading.current_thread().name = name
        try:
            fn()
        finally:
            threadnames.over()
            started._done.set()
    started.ident = _thread.start_new_thread(body, ())
    return started


_waiting: list[Callable[[], object]] = []   # starts Windows refused, for try_again()


def refused(e: RuntimeError, name: str, again: Callable[[], object] | None = None) -> None:
    """Windows had no memory left for the new thread ``name`` ("can't start new thread"):
    saved as a problem report (with the numbers that say whose memory it was), never
    raised, as whoever asked had already noted that it's being done and would never ask
    again. ``again()`` runs at the window's next tick (try_again)."""
    if sys.is_finalizing():   # (Python itself refuses while the app closes)
        return
    if again is not None and again not in _waiting:
        _waiting.append(again)
    from soundboard.core.diagnostics import applog
    applog.report(e, where=f"background task '{name}'")


def try_again() -> None:
    """The window's tick, about once a second: the refused starts, once more."""
    if _waiting:
        now, _waiting[:] = _waiting[:], []
        for again in now:
            again()


class PollThread:
    def __init__(self, name: str):
        self.name = name
        self._q: queue.SimpleQueue[Callable[[], object] | None] = queue.SimpleQueue()
        self._lock = threading.Lock()
        self._thread: Started | None = None
        self._stopped = False

    def run(self, fn: Callable[[], object]) -> None:
        """Call fn() on the thread, after the jobs before it. Never waits for it (only
        the first call starts the thread); fn's errors are logged, never raised.
        Nothing once stopped."""
        with self._lock:
            if self._stopped:
                return
            self._q.put(fn)
        self._ensure()

    def _ensure(self) -> None:
        try:
            with self._lock:
                if self._thread is None and not self._stopped:
                    self._thread = start(self._loop, self.name)
        except RuntimeError as e:   # the job stays queued
            refused(e, self.name, self._ensure)

    def stop(self) -> None:
        """The thread ends after the job it's on (without waiting for it)."""
        with self._lock:
            self._stopped = True
            self._q.put(None)

    def _loop(self):
        while True:
            fn = self._q.get()
            if fn is None:
                return
            try:
                fn()
            except Exception:  # noqa: BLE001 - the next look must still run
                log.exception("%s failed", self.name)
