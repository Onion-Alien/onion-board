"""sounddevice, with the part of PortAudio the app never uses switched off.

PortAudio lists every sound device four times over, once per Windows sound system. The
app only uses WASAPI's list. The one for WDM-KS (Windows' raw driver level) can break the
app: it counts the devices, makes room for that many, then asks Windows again while it
fills the list in. A device that comes back in between (a USB headset plugged in again, a
driver restarting) is written past the end of the list, and the app closes without a
word a moment later, in whatever touches memory next. A re-scan runs exactly when devices
come and go.

So PortAudio is told there are no WDM-KS devices. Only that part of it asks Windows' set-up
library (setupapi) for devices; the other three lists stay as they were.

And a stream goes on after a block that failed in sounddevice's own code (_GoOn).

Import sounddevice from here (`from engine.playback.portaudio import sd`): importing it
already lists the devices once.
"""
from __future__ import annotations

import ctypes
import logging
import os
import struct
import sysconfig
import time
from ctypes import wintypes
from typing import Any

log = logging.getLogger(__name__)

_LIB, _ASK = b"setupapi.dll", b"SetupDiEnumDeviceInterfaces"
_PAGE_READWRITE = 0x04
_kept: list[Any] = []   # the stand-in function: PortAudio calls it for as long as the app runs


def _import_slot(base: int, lib: bytes, name: bytes) -> int | None:
    """Where the 64-bit DLL loaded at `base` keeps the address of `lib`'s function `name`
    (its import table), or None when it doesn't import it."""
    def read(fmt: str, at: int) -> tuple:
        return struct.unpack(fmt, ctypes.string_at(base + at, struct.calcsize(fmt)))
    pe = read("<I", 0x3C)[0]
    if read("<H", pe + 24)[0] != 0x20B:   # not a 64-bit DLL
        return None
    entry = read("<I", pe + 24 + 120)[0]
    while entry:
        names, _time, _chain, dll, slots = read("<5I", entry)
        if not dll:
            return None
        if ctypes.string_at(base + dll).lower() == lib:
            i = 0
            while hint := read("<Q", (names or slots) + 8 * i)[0]:
                # (the top bit: imported by number, it has no name)
                if not hint >> 63 and ctypes.string_at(base + hint + 2) == name:
                    return base + slots + 8 * i
                i += 1
        entry += 20
    return None


def skip_wdmks(base: int) -> bool:
    """Make the PortAudio loaded at `base` find no WDM-KS devices. False: it doesn't ask
    for them the way this knows, so it's left as it was."""
    slot = _import_slot(base, _LIB, _ASK)
    if slot is None:
        return False
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                               wintypes.DWORD, ctypes.c_void_p)
    none_left = proto(lambda *_a: 0)   # "no more devices", whichever one it asks for
    protect = ctypes.WinDLL("kernel32", use_last_error=True).VirtualProtect
    protect.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD,
                        ctypes.POINTER(wintypes.DWORD)]
    old = wintypes.DWORD()
    if not protect(slot, 8, _PAGE_READWRITE, ctypes.byref(old)):
        return False
    _kept.append(none_left)   # before PortAudio can call it
    ctypes.c_void_p.from_address(slot).value = ctypes.cast(none_left, ctypes.c_void_p).value
    protect(slot, 8, old.value, ctypes.byref(old))
    return True


def _load() -> None:
    """Load the PortAudio sounddevice is about to use, and switch WDM-KS off in it. (With
    sounddevice imported already, it's the same copy: off from the next re-scan on.)"""
    if sysconfig.get_platform() != "win-amd64":   # the only one the app ships
        return
    try:
        import _sounddevice_data
        name = f"libportaudio64bit{'-asio' if 'SD_ENABLE_ASIO' in os.environ else ''}.dll"
        dll = ctypes.WinDLL(os.path.join(next(iter(_sounddevice_data.__path__)),
                                         "portaudio-binaries", name))
        if not skip_wdmks(dll._handle):
            log.warning("PortAudio lists WDM-KS devices: it doesn't ask for them as expected")
    except Exception:  # noqa: BLE001 - then it's PortAudio as it comes
        log.exception("could not switch PortAudio's WDM-KS list off")


_load()

import sounddevice as sd  # noqa: E402 - after _load

NO_MEMORY = -9992        # paInsufficientMemory
INVALID_DEVICE = -9996   # paInvalidDevice
INVALID_CHANNELS = -9998   # paInvalidChannelCount


def open_input(**kw: Any) -> Any:
    """sd.InputStream(**kw), with Windows' own error when it doesn't open.

    PortAudio answers "Insufficient memory" whenever Windows won't hand it the device, most
    often because it was just unplugged, and "Invalid device" whenever Windows won't start
    one it did hand over (another app has it to itself). It keeps Windows' number, but
    sounddevice only asks for it after an "Unanticipated host error": here it's in the error
    the same way."""
    lib = sd._lib
    try:
        lib.Pa_GetLastHostErrorInfo().errorCode = 0   # (an older failure's stays there)
    except Exception:  # noqa: BLE001 - only for what the error says
        log.debug("PortAudio's last error can't be cleared", exc_info=True)
        return sd.InputStream(**kw)
    try:
        return sd.InputStream(**kw)
    except sd.PortAudioError as e:
        if len(e.args) != 2 or e.args[1] not in (NO_MEMORY, INVALID_DEVICE):
            raise
        info = lib.Pa_GetLastHostErrorInfo()
        if not info.errorCode:   # really no memory, or no such device
            raise
        text: Any = sd._ffi.string(info.errorText)
        raise sd.PortAudioError(e.args[0], e.args[1], (
            lib.Pa_HostApiTypeIdToHostApiIndex(info.hostApiType), info.errorCode,
            text.decode(errors="replace"))) from e


SAY_EVERY_S = 60.0   # blocks lost one after another are one line in the log
_said_at = float("-inf")


def _block_lost(kind, error, tb) -> None:
    """An error in a stream's callback outside the engine's own guard (EngineBus._guard), on
    the audio thread."""
    global _said_at
    now = time.monotonic()
    if now - _said_at < SAY_EVERY_S:
        return
    _said_at = now
    log.error("a block of sound was lost: the stream goes on", exc_info=(kind, error, tb))


class _GoOn:
    """Stands in for sounddevice's cffi: a stream goes on after a callback that failed.

    sounddevice wraps every block in a few small objects before the engine's callback gets
    it. With no memory left for one of them, its callback answered "stop the stream" and the
    mic was dead until the watchdog opened it again (or longer: opening one takes memory
    too). Only that block is lost now."""

    def __init__(self, ffi: Any):
        self._ffi = ffi
        self.buffer, self.NULL = ffi.buffer, ffi.NULL   # (asked for every block)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ffi, name)

    def callback(self, kind: str, *args: Any, **kw: Any) -> Any:
        if kind == "PaStreamCallback":
            kw.update(error=sd._lib.paContinue, onerror=_block_lost)
        return self._ffi.callback(kind, *args, **kw)


sd._ffi = _GoOn(sd._ffi)
