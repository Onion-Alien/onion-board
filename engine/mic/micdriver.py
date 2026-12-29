"""What a mic's driver tells Windows about the streams it makes. Reads only, no admin.

Windows runs the modern effect slots (stream, mode, endpoint) on a mic whose driver says
which kinds of stream ("signal processing modes") it has. An old-style driver
doesn't know the question: then Windows looks at the two old-style slots only, and an effect
in any other one never starts, however often the audio restarts. Shown on a test PC with
AudioRelay's virtual mic: nothing in the stream, mode or endpoint slots, alone or in a list,
and every stream in the old ones."""
from __future__ import annotations

import contextlib
import ctypes
import logging
import re
import struct
import threading
import time
import uuid
import winreg
from ctypes import wintypes

from engine.mic.micbase import CAPTURE_KEY

log = logging.getLogger("engine.mic.directmic")

DEVICE_ID = "{b3f8fa53-0004-438e-9003-51a46e139bfc},2"   # "{1}.ROOT\\MEDIA\\0001"
CAPTURE_FILTERS = (r"SYSTEM\CurrentControlSet\Control\DeviceClasses"
                   r"\{65e8773d-8f56-11d0-a3b9-00a0c9223196}")   # KSCATEGORY_CAPTURE
_PIN = uuid.UUID("{8c134960-51ad-11cf-878a-94f801c10000}").bytes_le     # KSPROPSETID_Pin
_CTYPES, _DATAFLOW, _COMMUNICATION = 1, 2, 7
_OUT, _SINKS = 2, (1, 3)                 # data leaves the driver there, into a stream
_MODES = uuid.UUID("{4f67b528-30c9-40de-b2fb-859ddd1f3470}").bytes_le   # ..._AudioSignalProcessing
_GET, _IOCTL_KS_PROPERTY = 1, 0x2F0003
_UNKNOWN = (1168, 1170)   # ERROR_NOT_FOUND, ERROR_SET_NOT_FOUND: the driver has no such property
ANSWER_S = 2.0            # a driver that takes longer: can't tell
KEEP_S = 600.0            # an answer is kept this long (the mic's status asks every 2 s)

_kept: dict[str, tuple[float, list[str] | None]] = {}
_out: dict[str, tuple[float, threading.Event]] = {}   # mic -> its question, still out
_lock = threading.Lock()
_here = threading.local()


@contextlib.contextmanager
def no_wait():
    """In here, on this thread, modes() gives what's known now ("can't tell" at first) and
    lets the answer come in for the next look: for the window's thread."""
    was, _here.no_wait = getattr(_here, "no_wait", False), True
    try:
        yield
    finally:
        _here.no_wait = was


def modes(guid: str) -> list[str] | None:
    """The kinds of stream the driver of the mic `guid` says it makes, as Windows' GUIDs;
    [] when it doesn't know the question (an old-style driver); None when that can't be told
    (unplugged, a filter that won't open, no answer in ANSWER_S). Never fails.

    Asked on a thread of its own: a driver may never answer. One question at a time for a
    mic, so such a driver keeps one thread, not one more with every look."""
    guid, now = guid.lower(), time.monotonic()
    with _lock:
        kept = _kept.get(guid)
        if kept is not None and now - kept[0] < KEEP_S:
            return kept[1]
        asked = _out.get(guid)
        new = asked is None
        if asked is None:
            asked = _out[guid] = now, threading.Event()
    since, answered = asked
    if new:
        try:
            threading.Thread(target=_answer, args=(guid, answered), name="mic driver look",
                             daemon=True).start()
        except RuntimeError:   # Windows gives no new thread now: the next look asks again
            log.info("couldn't start asking the mic's driver", exc_info=True)
            with _lock:
                _out.pop(guid, None)
            return kept[1] if kept else None
    if not getattr(_here, "no_wait", False):
        answered.wait(max(0.0, since + ANSWER_S - now))
    with _lock:
        kept = _kept.get(guid)
    return kept[1] if kept else None


def _answer(guid: str, answered: threading.Event):
    got = None
    try:
        got = _ask(_filters(guid))
    except Exception:  # noqa: BLE001 - a look
        log.info("couldn't ask the mic's driver about its streams", exc_info=True)
    with _lock:
        _kept[guid] = time.monotonic(), got
        _out.pop(guid, None)
    answered.set()


def old_style(guid: str) -> bool:
    """The mic's driver is one Windows runs only old-style effects on. Never fails."""
    return modes(guid) == []


def _filters(guid: str) -> list[str]:
    """The paths of the recording filters of the device the mic `guid` is on."""
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"{CAPTURE_KEY}\{guid}\Properties") as k:
        device = re.sub(r"^\{[^}]*\}\.", "", str(winreg.QueryValueEx(k, DEVICE_ID)[0]))
    category = CAPTURE_FILTERS.rpartition("\\")[2]
    name = f"{device.replace(chr(92), '#')}#{category}"
    out = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"{CAPTURE_FILTERS}\##?#{name}") as k:
        for i in range(winreg.QueryInfoKey(k)[0]):
            ref = winreg.EnumKey(k, i)
            if ref.startswith("#"):
                out.append("\\\\?\\" + name + ("\\" + ref[1:] if ref[1:] else ""))
    return out


def _ask(paths: list[str]) -> list[str] | None:
    """modes() of the recording filters `paths`: [] when a pin that records doesn't know
    the question and none answers it."""
    found: list[str] = []
    old = False
    for path in paths:
        with _Filter(path) as f:
            for pin in range(f.number(_CTYPES, 0)):
                if f.number(_DATAFLOW, pin) != _OUT or f.number(_COMMUNICATION, pin) not in _SINKS:
                    continue
                data, err = f.get(_MODES, 0, pin)
                if err in _UNKNOWN:
                    old = True
                elif not err:
                    n = struct.unpack_from("<I", data, 4)[0]   # KSMULTIPLE_ITEM: size, count
                    found += [f"{{{uuid.UUID(bytes_le=data[at:at + 16])}}}".upper()
                              for at in range(8, 8 + 16 * n, 16)]
    return list(dict.fromkeys(found)) or ([] if old else None)


class _Filter:
    """A driver's kernel streaming filter, open for questions (KsProperty)."""

    def __init__(self, path: str):
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k.CreateFileW.restype = wintypes.HANDLE
        self.k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                       ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                       wintypes.HANDLE]
        self.k.CloseHandle.argtypes = [wintypes.HANDLE]
        self.k.DeviceIoControl.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
            wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        # read and write, shared, only if it exists
        self.h = self.k.CreateFileW(path, 0xC0000000, 3, None, 3, 0x80, None)
        if self.h in (None, wintypes.HANDLE(-1).value):
            raise ctypes.WinError(ctypes.get_last_error())

    def get(self, prop_set: bytes, prop: int, pin: int) -> tuple[bytes, int]:
        """A pin's property (KSP_PIN) and Windows' error number, 0 when it answered."""
        ask = prop_set + struct.pack("<4I", prop, _GET, pin, 0)
        out = ctypes.create_string_buffer(4096)
        n = wintypes.DWORD()
        if self.k.DeviceIoControl(self.h, _IOCTL_KS_PROPERTY, ask, len(ask), out, len(out),
                                  ctypes.byref(n), None):
            return out.raw[:n.value], 0
        return b"", ctypes.get_last_error() or -1

    def number(self, prop: int, pin: int) -> int:
        data, err = self.get(_PIN, prop, pin)
        return struct.unpack_from("<I", data)[0] if not err and len(data) >= 4 else 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.k.CloseHandle(self.h)
