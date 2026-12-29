"""This PC's own processor, not the one Windows tells this program about: on a PC with an
ARM processor (Snapdragon) Windows runs the app, built for x64, in emulation, and then
platform.machine(), PROCESSOR_ARCHITECTURE and GetNativeSystemInfo all say AMD64."""
from __future__ import annotations

import ctypes
import sys
from functools import lru_cache

NAMES = {0x8664: "x64", 0xAA64: "arm64", 0x014C: "x86"}   # IMAGE_FILE_MACHINE_*


def _native_machine() -> int:
    """IsWow64Process2's native machine, which Microsoft names for telling an emulated
    program its host (Windows 10 1709 and later). 0: Windows didn't say."""
    if sys.platform != "win32":
        return 0
    try:
        k = ctypes.WinDLL("kernel32")
        k.GetCurrentProcess.restype = ctypes.c_void_p
        ask = k.IsWow64Process2
        ask.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ushort),
                        ctypes.POINTER(ctypes.c_ushort)]
        process, native = ctypes.c_ushort(), ctypes.c_ushort()
        if ask(k.GetCurrentProcess(), ctypes.byref(process), ctypes.byref(native)):
            return native.value
    except (AttributeError, OSError):
        pass
    return 0


@lru_cache(maxsize=1)
def native() -> str:
    """One of NAMES' words, or "" when Windows doesn't say. Never fails."""
    return NAMES.get(_native_machine(), "")
