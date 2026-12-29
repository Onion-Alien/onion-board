"""The watchdog's reopens: a device whose driver is stuck never keeps the others silent.

A check (Engine._watch) reopens what stopped one device after another on the device thread.
A driver can take many seconds to open or close one (a wireless headset switched off), and
every other device that had stopped waited for it. Once a reopen has taken STUCK_S, the next
check runs on a thread of its own beside it, and takes the devices that aren't being reopened.

The same when several are opened in one go, at the start, after a re-scan or for a device picked
in the window (each): past STUCK_S on one, the rest of them open on a thread beside it.

They all share the device thread's claim, let go of by the last one: a re-scan (PortAudio's
list is freed) or a device picked in the window never runs beside a reopen. Only the mic is a
PortAudio stream, and it's opened holding DEVICES; an output is a lane of the native engine's,
which opens different lanes side by side.
"""
from __future__ import annotations

import collections
import threading
import time
from typing import TYPE_CHECKING

from engine.playback.engineparts import DeviceWorker

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

STUCK_S = 2.0   # a reopen this long holds up the others: they get a thread of their own
MAX_BESIDE = 3   # ...and at most this many of those


class Reopens:
    """Which devices are being reopened, and the checks doing it."""

    def __init__(self, devices: DeviceWorker):
        self.devices = devices
        self._lock = threading.Lock()
        self._checks = 0   # running now
        self._since: dict[str, float] = {}   # device -> its reopen's start (monotonic)
        # the ones that were stuck since the claim was taken: not again before it's let go
        # of, or two slow devices could take turns and nobody else ever got the claim
        self._slow: set[str] = set()
        self._beside: list[DeviceWorker] = []
        self._freed = threading.Condition(self._lock)   # told when a device is let go of
        self._asked: set[str] = set()   # the ones each() is opening now
        self._opened: list[str] = []   # opened beside a stuck one, till opened() is asked

    def start(self, check: Callable[[], object], done: Callable[..., None]) -> bool:
        """check() on the device thread, then done(its result), which calls finished(). With
        a check already running: beside it if that one is stuck, else not (False)."""
        if self.devices.claim():
            with self._lock:
                self._checks = 1
            self.devices.run(check, done, "reopen")
            return True
        with self._lock:
            now = time.monotonic()
            stuck = [k for k, t in self._since.items() if now - t >= STUCK_S]
            if not self._checks or len(stuck) < self._checks:
                return False   # (something else has the claim, or a check that gets on)
            worker = self._spare()
            if worker is None:
                return False
            self._checks += 1

        def finished(result):
            worker.release()
            done(result)
        worker.run(check, finished, "reopen")
        return True

    def _spare(self) -> DeviceWorker | None:
        """(holding _lock) A thread to go on beside the stuck ones, claimed."""
        worker = next((w for w in self._beside if w.claim()), None)
        if worker is None and len(self._beside) < MAX_BESIDE:
            worker = DeviceWorker(f"devices-{len(self._beside) + 2}")
            worker.claim()
            self._beside.append(worker)
        return worker

    def finished(self):
        """A check is over; the last one lets go of the claim."""
        with self._lock:
            self._checks -= 1
            if self._checks <= 0:
                self._slow.clear()
                self.devices.release()

    def free(self, device: str) -> bool:
        """`device` can be reopened now: it isn't already, nor was stuck a moment ago."""
        return device not in self._since and device not in self._slow

    def take(self, device: str) -> bool:
        """This thread reopens `device` now, till drop(). False: another one does."""
        with self._lock:
            if not self.free(device):
                return False
            self._since[device] = time.monotonic()
            return True

    def drop(self, device: str):
        with self._lock:
            if time.monotonic() - self._since.pop(device) >= STUCK_S and self._checks:
                self._slow.add(device)
            self._freed.notify_all()

    def waiting(self) -> list[str]:
        """The devices each() has been opening for STUCK_S or longer."""
        with self._lock:
            now = time.monotonic()
            return sorted(k for k in self._asked if now - self._since.get(k, now) >= STUCK_S)

    def opened(self) -> list[str]:
        """The devices each() has opened beside a stuck one since this was last asked."""
        with self._lock:
            got, self._opened = self._opened, []
        return got

    def each(self, steps: Iterable[tuple[str | None, Callable[[], object]]]):
        """Every step's work(), one after another on this thread; while the ones begun are
        all stuck, the rest go on beside them. Back once all of them are done. `steps`:
        (the device it opens, or None; work). Never call it holding DEVICES, except for
        steps that don't need it: a thread beside this one would wait for it for good."""
        todo = collections.deque(steps)
        turn = threading.Condition()
        begun: dict[int, float] = {}   # who's on a step -> since when (0: this thread)
        failed: list[Exception] = []

        def step(me: int):
            with turn:
                begun.pop(me, None)
                turn.notify_all()
                if not todo:
                    return None
                begun[me] = time.monotonic()
                return todo.popleft()

        def go_on(me: int):
            while (got := step(me)) is not None:
                device, work = got
                try:
                    self._open(device, work)
                except Exception as e:  # noqa: BLE001 - the other devices still open
                    failed.append(e)
                if me and device:
                    with self._lock:
                        self._opened.append(device)

        def overtake(me: int):
            with turn:
                while todo:
                    left = STUCK_S - (time.monotonic() - max(begun.values())) if begun \
                        else STUCK_S
                    if left <= 0:
                        break
                    turn.wait(left)
                else:
                    return   # (the ones before got on)
            self.devices.overtaken = True
            send(me + 1)
            go_on(me)

        def send(me: int):
            with turn:
                if not todo:
                    return
            with self._lock:
                worker = self._spare()
            if worker is not None:   # (none left: they take their turns)
                worker.run(lambda: overtake(me), lambda _r: worker.release(), "")

        if len(todo) > 1:
            send(1)
        go_on(0)
        with turn:
            turn.wait_for(lambda: not begun)
        if failed:
            raise failed[0]

    def _open(self, device: str | None, work: Callable[[], object]):
        """work() for one of each()'s steps, once nobody else is on `device`."""
        if device is None:
            work()
            return
        with self._lock:
            self._freed.wait_for(lambda: device not in self._since)
            self._since[device] = time.monotonic()
            self._asked.add(device)
        try:
            work()
        finally:
            with self._lock:
                self._asked.discard(device)
            self.drop(device)
