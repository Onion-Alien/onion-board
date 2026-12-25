"""A clock that stands still while the PC sleeps (time.monotonic goes on through it on
Windows): the freeze watch and the device watch count with it."""
from __future__ import annotations

import sys
import time
from collections.abc import Callable


def awake_clock() -> Callable[[], float]:
    """Seconds the PC has been awake (Windows' unbiased interrupt time: sleep and
    hibernation left out), else time.monotonic."""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import POINTER, c_ulonglong
            for dll, name in (("kernelbase", "QueryUnbiasedInterruptTimePrecise"),
                              ("kernel32", "QueryUnbiasedInterruptTime")):
                try:
                    f = getattr(ctypes.WinDLL(dll), name)
                except (OSError, AttributeError):
                    continue
                f.argtypes = (POINTER(c_ulonglong),)

                def awake(f=f) -> float:   # (both threads call it: a value each)
                    t = c_ulonglong()
                    f(ctypes.byref(t))
                    return t.value / 1e7   # 100 ns units
                awake()
                return awake
        except (OSError, AttributeError, ImportError):
            pass
    return time.monotonic
