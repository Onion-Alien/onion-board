"""The watchdog's reopens: a device whose driver is stuck never keeps the others silent.

A check (Engine._watch) reopens what stopped one device after another on the device thread.
A driver can take many seconds to open or close one (a wireless headset switched off), and
every other device that had stopped waited for it. Once a reopen has taken STUCK_S, the next
check runs on a thread of its own beside it, and takes the devices that aren't being reopened.

They all share the device thread's claim, let go of by the last one: a re-scan (PortAudio's
list is freed) or a device picked in the window never runs beside a reopen. Only the mic is a
PortAudio stream, and it's opened holding DEVICES; an output is a lane of the native engine's,
which opens different lanes side by side.
"""
from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING

from engine.playback.engineparts import DeviceWorker

if TYPE_CHECKING:
    from collections.abc import Callable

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
            worker = next((w for w in self._beside if w.claim()), None)
            if worker is None:
                if len(self._beside) >= MAX_BESIDE:
                    return False
                worker = DeviceWorker(f"devices-{len(self._beside) + 2}")
                worker.claim()
                self._beside.append(worker)
            self._checks += 1

        def finished(result):
            worker.release()
            done(result)
        worker.run(check, finished, "reopen")
        return True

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
