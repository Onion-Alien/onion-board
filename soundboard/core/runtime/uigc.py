"""Python's garbage collector, run on the UI thread only.

Left alone, a collection runs on whichever thread happens to allocate past the
threshold: the audio callbacks, the network relay, a decoder. When that collection
frees a Qt object caught in a reference cycle (a closed dialog, a finished player),
the object is destroyed on that thread. A QObject with a running timer can't stop it
from another thread ("QObject::~QObject: Timers cannot be stopped from another
thread"), so the timer stays registered and its next tick lands on freed memory: an
access violation inside QCoreApplication::notify, under load, every few hundred runs.
On the audio threads the collection is a stutter as well.

So automatic collection is switched off and a UI-thread timer runs the same
generational collections the interpreter would have, at the same thresholds. That
starts as soon as the app object exists (from_start), not when the window is up:
startup runs threads too.

The same goes for what a thread lets go of when it ends. Its target is often a tab's
bound method or a closure over the tab: switch the tab off while the thread works and
the thread's reference can be the last one, so the tab's Python side (and every Qt
object only it holds) was freed on the worker. That corrupted the heap now and then,
and the crash came later somewhere else (switching tabs, a constructor, a teardown).
So a finished thread hands its target and arguments over, and the same UI-thread timer
lets go of them (hand_threads_to_ui, let_go).

A collection still holds Python's lock from start to end, and the audio callbacks need
it too: on the UI thread a pause isn't free, the sound playing waits it out. A
gen-0 collection of 50,000 new objects took ~8 ms, a full one ~30 ms (a skip). So the
collector keeps every pause short: gen 0 is collected small and often (YOUNG new
objects, checked every INTERVAL_MS), and what's alive once the window is up is set
aside (gc.freeze), so a gen-2 collection only goes through what's been made since.
What's set aside is gone through too (a deep sweep: gc.unfreeze, collect, freeze), but
only when nothing's playing (`quiet`), every DEEP_S; or, never quiet, after DEEP_MAX_S.

A deep sweep touches every object the app has, and on a PC short of memory Windows has
moved most of them out to the page file while the app sat in the background: the sweep
read them all back from disk with Python's lock held, and every thread, the sound too,
stopped for 10 s to over 2 minutes (freeze reports: `all-held`, `paging`, `mem-80`).
So a deep sweep also waits until the app is the one in front and the PC has memory to
spare (`warm`), and how long the last one took is kept (last_deep) for those reports.
Being in front isn't enough the moment the app comes back, though: after a while in the
tray or behind a game, most of it can still be on disk, and the
sweep, long overdue by then, ran on the first tick (2.7.1's freeze reports: `gc-sweep`,
`paging`, no `mem-80`). So back in front after AWAY_S or more, the clock starts again:
the next deep sweep is a full DEEP_S later, once the app is used and back in RAM.
The same for one that started in the tray or behind another window: away from the start.
Even in front, with memory to spare by then, much of the app could still be on disk
(12 s freezes in the sweep, `paging`): so `warm` also asks how much of the app's own
memory is in RAM, and waits while it's under RESIDENT.
Tabs let go of ten minutes after they were last used are the same: sweeping them out at
once ran right then, the app long in the background and on disk (freeze reports:
`collect_all`, up to 16 s, `all-held`). So that asks for a deep sweep (sweep_soon), done
once nothing plays and `safe` says it reads next to nothing back from disk.

While nothing plays (`quiet`) the timer checks every QUIET_MS instead: a pause then
can't be heard, and the app making little, the young collections stay small. The
first check that finds something playing goes back to INTERVAL_MS.
"""
from __future__ import annotations

import gc
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QGuiApplication

from soundboard.core.runtime import latercalls, overridepin

INTERVAL_MS = 100
QUIET_MS = 500        # ...and while nothing plays (`quiet`)
YOUNG = 5_000         # new objects before a gen-0 collection (~1 ms each)
DEEP_S = 600          # the set-aside objects gone through again, when it's quiet...
DEEP_MAX_S = 3600     # ...or after this long anyway (the radio on all day)
COLD_MEMORY = 80      # % of the PC's memory in use from which deep sweeps wait
AWAY_S = 30           # out of the front this long: the deep sweep's clock starts again
RESIDENT = 0.5        # share of the app's own memory in RAM below which deep sweeps wait
IN_RAM = 0.8          # ...and below which the app counts as moved out to disk (on_disk)
ASK_AGAIN_S = 30      # one asked for that has to wait: looked at again this often

last_deep = (0.0, 0.0)   # the last deep sweep: (time.monotonic() it ended, seconds taken)

_handed: list[tuple] = []   # (target, args, kwargs) of finished threads, until let_go
_handed_lock = threading.Lock()
_thread_run = threading.Thread.run
_startup: QTimer | None = None   # from_start's timer, until a UiCollector takes over
_asked = False   # sweep_soon: a deep sweep is wanted before its usual time


def from_start(app: QObject) -> None:
    """Collections on the UI thread only from now on, while the app starts and before
    the UiCollector exists (it needs the window). The loading screen, the stall watch,
    the sound library and the audio start their threads during that time, and with
    automatic collection still on, any of them could run a collection that freed a Qt
    object: the access violation this module is for, at startup. A timer on `app`
    collects what's due at the interpreter's own thresholds instead; it only ticks
    while the UI thread runs its events, and a collection waits until then."""
    global _startup
    if _startup is not None:
        return
    latercalls.install()
    gc.disable()
    _startup = QTimer(app)
    _startup.timeout.connect(lambda: collect_due())
    _startup.start(INTERVAL_MS)


def _end_startup() -> None:
    global _startup
    timer, _startup = _startup, None
    if timer is not None:
        timer.stop()
        timer.deleteLater()


def _run(self):
    """threading.Thread.run, but the target and its arguments are kept for let_go
    instead of being let go of here, on the thread."""
    try:
        if self._target is not None:
            self._target(*self._args, **self._kwargs)
    finally:
        # built and handed over under the lock: no reference is left on this thread
        # that let_go (which takes the lock) could leave as the last one
        if threading.current_thread() is not threading.main_thread():
            with _handed_lock:
                _handed.append((self._target, self._args, self._kwargs))
        del self._target, self._args, self._kwargs


def hand_threads_to_ui():
    """From now on, what a finished thread was given is let go of by let_go."""
    threading.Thread.run = _run


@contextmanager
def let_go_on_ui(kept) -> Iterator[None]:
    """`kept` (other threads' stack frames) is let go of by let_go, on the UI thread. Drop
    your own names for it inside the `with`: let_go waits for the lock, so none of them
    can be the last."""
    with _handed_lock:
        _handed.append((kept, (), {}))
        del kept
        yield


def let_go() -> int:
    """Let go of what finished threads handed over (on this thread, the UI one); how
    many threads' worth."""
    with _handed_lock:
        done = _handed[:]
        _handed.clear()
    n = len(done)
    del done
    return n


def collect_all() -> None:
    """Full collection on the UI thread, including frozen objects, preserving freeze state."""
    let_go()
    frozen = gc.get_freeze_count() > 0
    if frozen:
        gc.unfreeze()
    try:
        gc.collect()
    finally:
        if frozen:
            gc.freeze()


def sweep_soon() -> None:
    """Something big was let go of (a tab): the UiCollector does a deep sweep as soon as
    nothing plays and it's `safe`, instead of here and now, whatever that costs."""
    global _asked
    _asked = True


def on_disk() -> bool | None:
    """Windows has moved a good part of the app's memory out to disk (a while in the
    background, a game in front). Tidying up then frees no RAM and reads it all back, on
    the UI thread. None where unknown."""
    from soundboard.core.diagnostics import hangwatch
    share = hangwatch.resident_share()
    return None if share is None else share < IN_RAM


def safe() -> bool:
    """A deep sweep now reads next to nothing back from disk: the app is `warm`, or it's
    in the background but still in RAM (however full that is)."""
    return warm() or on_disk() is False


def collect_due(thresholds=None) -> int:
    """Collect the generations the interpreter would have by now (on this thread);
    the oldest one collected, or -1 for none."""
    thresholds = thresholds or gc.get_threshold()
    counts = gc.get_count()
    gen = -1
    for g in range(3):
        if counts[g] <= thresholds[g]:
            break
        gen = g
    if gen >= 0:
        gc.collect(gen)
    return gen


def warm() -> bool:
    """A deep sweep won't read the app back from disk: the app is the one in front
    (Windows keeps its memory in RAM; one in the background is the first it moves
    out), the PC isn't short of memory, and the app's memory is mostly in RAM, not
    still on disk from a while away."""
    from soundboard.core.diagnostics import hangwatch
    if QGuiApplication.applicationState() != Qt.ApplicationState.ApplicationActive:
        return False
    load = hangwatch.memory_load()
    if load is not None and load >= COLD_MEMORY:
        return False
    share = hangwatch.resident_share()
    return share is None or share >= RESIDENT


class UiCollector(QObject):
    """`quiet`: True while nothing is playing (Engine.quiet), when a deep sweep's
    pause can't be heard. `warm`: True when a deep sweep won't page the app back in
    (warm() by default). `freeze` False: nothing is set aside (the tests' collector:
    a test that checks something is freed by gc.collect() can't have it set aside)."""

    def __init__(self, parent=None, interval_ms: int = INTERVAL_MS,
                 quiet: Callable[[], bool] | None = None, freeze: bool = True,
                 warm: Callable[[], bool] = warm, quiet_ms: int = QUIET_MS,
                 safe: Callable[[], bool] = safe):
        super().__init__(parent)
        self._interval = interval_ms
        self._quiet_interval = max(interval_ms, quiet_ms)
        self.thresholds = (YOUNG, *gc.get_threshold()[1:])
        self._quiet = quiet or (lambda: True)
        self._warm = warm
        self._safe = safe
        self._look_at = 0.0   # when a sweep asked for (sweep_soon) may be looked at again
        self._freeze = freeze
        _end_startup()   # from_start's timer: this one does it from now on
        gc.disable()
        if freeze:
            gc.freeze()   # what start-up made: gone through by the deep sweeps only
        self._deep_at = time.monotonic()
        self._away_at: float | None = None   # when the app left the front, while away
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            if QGuiApplication.applicationState() != Qt.ApplicationState.ApplicationActive:
                self._away_at = self._deep_at   # (no change of state will say so)
            app.applicationStateChanged.connect(self.state_changed)
        hand_threads_to_ui()
        overridepin.pin()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.check)
        self._timer.start(interval_ms)

    def state_changed(self, state, now: float | None = None):
        """Back in front after AWAY_S or more: the next deep sweep a full DEEP_S later
        (see the module)."""
        now = time.monotonic() if now is None else now
        if state != Qt.ApplicationState.ApplicationActive:
            if self._away_at is None:
                self._away_at = now
            return
        if self._away_at is not None and now - self._away_at >= AWAY_S:
            self._deep_at = now
        self._away_at = None

    def check(self) -> int:
        quiet = self._quiet()
        pace = self._quiet_interval if quiet else self._interval
        if self._timer.interval() != pace:
            self._timer.setInterval(pace)
        let_go()
        overridepin.pin_new(warm=self._warm)   # classes imported since (a tab, an add-on)
        now = time.monotonic()
        since = now - self._deep_at
        if (self._freeze and since > DEEP_S and (since > DEEP_MAX_S or quiet)
                and self._warm()):
            return self.deep()
        if _asked and quiet and now >= self._look_at:
            if self._safe():
                return self.deep()
            self._look_at = now + ASK_AGAIN_S
        gen = collect_due(self.thresholds)
        if gen == 2 and self._freeze:
            gc.freeze()   # what lived through it: set aside till the next deep sweep
        return gen

    def deep(self) -> int:
        """Everything, the set-aside objects too, collected; then set aside again."""
        global last_deep, _asked
        _asked = False
        self._deep_at = start = time.monotonic()
        gc.unfreeze()
        gc.collect()
        if self._freeze:
            gc.freeze()
        end = time.monotonic()
        last_deep = (end, end - start)
        return 3

    def stop(self):
        self._timer.stop()
        threading.Thread.run = _thread_run
        let_go()
        if self._freeze:
            gc.unfreeze()
        gc.enable()
