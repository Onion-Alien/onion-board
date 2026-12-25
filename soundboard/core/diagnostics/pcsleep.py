"""Tells a frozen window (hangwatch.py) from an app Windows itself had stopped.

In Modern Standby (most newer laptops) the PC counts as awake, but Windows stops every
thread of a desktop app until it wakes, for minutes or a whole night. The freeze watch's
awake clock runs on meanwhile, so on waking that looked like a freeze of hours. Sleep and
hibernation do the same for the seconds they take. An app that asks is told before
(PowerRegisterSuspendResumeNotification): `listen`, `notices`, `asleep`.

`RunCheck` says whether the app ran at all while its Python stood still: Windows calls a
small function of its own in this app, which needs no Python. It ran on time: something of
ours held every thread. It didn't: nothing in the app could run."""
from __future__ import annotations

import logging
import sys
import threading

log = logging.getLogger(__name__)

PBT_APMSUSPEND, PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC = 0x4, 0x7, 0x12
DEVICE_NOTIFY_CALLBACK = 2
MODERN_STANDBY_AT = 20   # SYSTEM_POWER_CAPABILITIES.AoAc, a byte

notices = 0        # how many times Windows said the PC goes to sleep or woke
asleep = False     # it said "going to sleep", and not yet "awake again"
_kept: list = []   # the callback and what Windows was given, for the app's life
_lock = threading.Lock()


def note(kind: int) -> None:
    """Windows' notice (a PBT_ number), on a thread of its own."""
    global notices, asleep
    if kind == PBT_APMSUSPEND:
        asleep = True
    elif kind in (PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC):
        asleep = False
    else:
        return
    notices += 1


def listen() -> bool:
    """Ask Windows to say when the PC sleeps and wakes; once for the app's life."""
    if sys.platform != "win32":
        return False
    with _lock:
        if _kept:
            return True
        try:
            import ctypes
            from ctypes import wintypes

            proto = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG,
                                       ctypes.c_void_p)

            class Params(ctypes.Structure):   # DEVICE_NOTIFY_SUBSCRIBE_PARAMETERS
                _fields_ = [("callback", proto), ("context", ctypes.c_void_p)]

            def told(_context, kind, _setting):
                note(kind)
                return 0
            params, handle = Params(proto(told), None), ctypes.c_void_p()
            err = ctypes.WinDLL("powrprof").PowerRegisterSuspendResumeNotification(
                wintypes.DWORD(DEVICE_NOTIFY_CALLBACK), ctypes.byref(params),
                ctypes.byref(handle))
            if err:
                log.info("Windows won't say when the PC sleeps (%d)", err)
                return False
            _kept.extend((params, handle))
            return True
        except (OSError, AttributeError):
            return False


def modern_standby() -> bool:
    """This PC sleeps in Modern Standby (S0 low power idle)."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        caps = ctypes.create_string_buffer(256)   # (the struct is 76 bytes)
        if not ctypes.WinDLL("powrprof").GetPwrCapabilities(caps):
            return False
        return caps.raw[MODERN_STANDBY_AT] != 0
    except (OSError, AttributeError):
        return False


class RunCheck:
    """Armed at every look of the watch, for a moment after the next one is due: Windows'
    timer thread in this app then writes the time (QueryUnbiasedInterruptTime itself is
    the function it calls). While the watch looks on time it's put off and never runs."""

    def __init__(self, after_s: float):
        self.after_s = after_s
        self._armed = 0.0   # on the clock the timer writes
        self._timer = None
        if sys.platform != "win32":
            return
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32")
            k32.CreateTimerQueueTimer.argtypes = (
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                wintypes.DWORD, wintypes.DWORD, wintypes.ULONG)
            k32.ChangeTimerQueueTimer.argtypes = (
                ctypes.c_void_p, ctypes.c_void_p, wintypes.ULONG, wintypes.ULONG)
            k32.DeleteTimerQueueTimer.argtypes = (ctypes.c_void_p,) * 3
            self._k32, self._at = k32, ctypes.c_ulonglong()
            handle = ctypes.c_void_p()
            self._now = k32.QueryUnbiasedInterruptTime
            now = ctypes.cast(self._now, ctypes.c_void_p)
            # (a day apart: a timer that runs once can't be put off any more after it did)
            if k32.CreateTimerQueueTimer(ctypes.byref(handle), None, now,
                                         ctypes.byref(self._at), 86_400_000, 86_400_000, 0):
                self._timer = handle
        except (OSError, AttributeError):
            self._timer = None

    def _clock(self) -> float:
        import ctypes
        t = ctypes.c_ulonglong()
        self._now(ctypes.byref(t))
        return t.value / 1e7   # 100 ns units

    def arm(self) -> None:
        if self._timer is not None:
            self._armed = self._clock()
            self._k32.ChangeTimerQueueTimer(None, self._timer, int(self.after_s * 1000),
                                            86_400_000)

    def ran(self) -> bool | None:
        """The app ran, though the watch's own look is long overdue (None: can't tell)."""
        if self._timer is None or not self._armed:
            return None
        due = self._armed + self.after_s
        if self._clock() < due:   # what held the watch up came before this was armed
            return None
        # (as late again and still on time: the timer isn't precise, and a PC is busy)
        return self._armed <= self._at.value / 1e7 <= due + self.after_s

    def close(self) -> None:
        timer, self._timer = self._timer, None
        if timer is not None:   # INVALID_HANDLE_VALUE: only once it isn't running
            import ctypes
            self._k32.DeleteTimerQueueTimer(None, timer, ctypes.c_void_p(-1))
