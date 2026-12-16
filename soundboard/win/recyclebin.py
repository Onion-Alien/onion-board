"""Moving a file to the Windows Recycle Bin, or leaving it alone: never deleting it.

SHFileOperation deletes a file for good, and says it went well, when its drive has no
Recycle Bin (a network folder, a USB stick), the bin is switched off, or the file is too
big for it. IFileOperation asks us before it deletes, saying whether the file would go to
the bin: on a no, we stop it. It doesn't count the size, so that's looked up first."""
from __future__ import annotations

import ctypes
import logging
import sys
import uuid
from ctypes import POINTER, byref, c_long, c_ulong, c_void_p
from pathlib import Path

log = logging.getLogger(__name__)

_S_OK, _E_ABORT, _E_NOINTERFACE, _E_POINTER = 0, -2147467260, -2147467262, -2147467261
_TSF_DELETE_RECYCLE_IF_POSSIBLE = 0x80
_FOF_SILENT, _FOF_NOCONFIRMATION, _FOF_ALLOWUNDO, _FOF_NOERRORUI = 4, 16, 64, 1024
_IUNKNOWN = uuid.UUID("00000000-0000-0000-C000-000000000046").bytes_le
_SINK = uuid.UUID("04B0F1A7-9490-44BC-96E1-4296A31252E2").bytes_le
_ISHELLITEM = uuid.UUID("43826D1E-E718-42EE-BC55-A1E261C37BFE").bytes_le
_FILEOPERATION = uuid.UUID("3AD05575-8857-4850-9277-11B85BDB8E09").bytes_le
_IFILEOPERATION = uuid.UUID("947AAB5F-0A5C-4C13-B4D6-4BF7836FC9F8").bytes_le

# IFileOperationProgressSink's methods after IUnknown's three, by their arguments
# (after `this`): P a pointer, U a number
_SINK_METHODS = ("", "U", "UPP", "UPPUP", "UPPP", "UPPPUP", "UPPP", "UPPPUP", "UP",
                 "UPUP", "UPP", "UPPPUUP", "UU", "", "", "")
_BITBUCKET = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume"   # MB
_PRE_DELETE = 8   # PreDeleteItem(flags, item)


def _sink():
    """(our IFileOperationProgressSink, what has to stay alive as long as it's used,
    the list it adds each refused delete's flags to)."""
    refused: list[int] = []

    def query(this, iid, out):
        if not out:
            return _E_POINTER
        if ctypes.string_at(iid, 16) in (_IUNKNOWN, _SINK):
            ctypes.cast(out, POINTER(c_void_p))[0] = this
            return _S_OK
        ctypes.cast(out, POINTER(c_void_p))[0] = None
        return _E_NOINTERFACE

    def pre_delete(_this, flags, _item):
        if flags & _TSF_DELETE_RECYCLE_IF_POSSIBLE:
            return _S_OK
        refused.append(flags)
        return _E_ABORT

    P = c_void_p
    table = [ctypes.WINFUNCTYPE(c_long, P, P, P)(query),
             ctypes.WINFUNCTYPE(c_ulong, P)(lambda this: 1),    # AddRef, Release: it lives
             ctypes.WINFUNCTYPE(c_ulong, P)(lambda this: 1)]    # as long as the caller's
    for i, args in enumerate(_SINK_METHODS):
        kind = ctypes.WINFUNCTYPE(c_long, P, *(P if a == "P" else c_ulong for a in args))
        table.append(kind(pre_delete if i == _PRE_DELETE else lambda *a: _S_OK))
    vtable = (P * len(table))(*(ctypes.cast(f, P).value for f in table))
    sink = (P * 1)(ctypes.addressof(vtable))
    return sink, (table, vtable), refused


def _call(obj: c_void_p, index: int, *args) -> int:
    """Method `index` of a COM object; `args` are (ctypes type, value)."""
    vtable = ctypes.cast(obj, POINTER(POINTER(c_void_p)))[0]
    kind = ctypes.WINFUNCTYPE(c_long, c_void_p, *(t for t, _v in args))
    return kind(vtable[index])(obj, *(v for _t, v in args))


def _too_big(path: Path) -> bool:
    """Is the file bigger than its drive's whole Recycle Bin (the size set in the bin's
    Properties)? With none written down, Windows' own is gigabytes."""
    import winreg
    k = ctypes.WinDLL("kernel32")
    root, volume = ctypes.create_unicode_buffer(1024), ctypes.create_unicode_buffer(64)
    if not (k.GetVolumePathNameW(str(path), root, len(root))
            and k.GetVolumeNameForVolumeMountPointW(root, volume, len(volume))):
        return False
    guid = volume.value[volume.value.find("{"):].rstrip("\\")   # \\?\Volume{...}\ -> {...}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"{_BITBUCKET}\{guid}") as h:
            return path.stat().st_size > winreg.QueryValueEx(h, "MaxCapacity")[0] << 20
    except OSError:
        return False


def to_bin(path: Path) -> bool:
    """`path` to the Recycle Bin. False, with the file still there, when it can't go there
    (no bin on that drive, the bin is off, too big for it, a program has it open)."""
    if sys.platform != "win32" or not path.exists():
        return False
    path = path.resolve()
    if _too_big(path):
        log.info("%s is too big for the Recycle Bin: left alone", path.name)
        return False
    ole32, shell32 = ctypes.WinDLL("ole32"), ctypes.WinDLL("shell32")
    ole32.CoInitializeEx.argtypes = [c_void_p, c_ulong]
    ole32.CoInitializeEx.restype = c_long
    ole32.CoCreateInstance.argtypes = [c_void_p, c_void_p, c_ulong, c_void_p, c_void_p]
    ole32.CoCreateInstance.restype = c_long
    shell32.SHCreateItemFromParsingName.argtypes = [ctypes.c_wchar_p, c_void_p, c_void_p,
                                                    c_void_p]
    shell32.SHCreateItemFromParsingName.restype = c_long
    started = ole32.CoInitializeEx(None, 2) >= 0   # (already the other kind here: it works too)
    op, item = c_void_p(), c_void_p()
    sink, alive, refused = _sink()
    try:
        steps = (
            lambda: ole32.CoCreateInstance(_FILEOPERATION, None, 1, _IFILEOPERATION, byref(op)),
            lambda: shell32.SHCreateItemFromParsingName(str(path), None, _ISHELLITEM,
                                                        byref(item)),
            lambda: _call(op, 5, (c_ulong, _FOF_SILENT | _FOF_NOCONFIRMATION | _FOF_ALLOWUNDO
                                  | _FOF_NOERRORUI)),                      # SetOperationFlags
            lambda: _call(op, 18, (c_void_p, item), (c_void_p, ctypes.addressof(sink))),
            lambda: _call(op, 21))                           # DeleteItem, PerformOperations
        hr = next((h for h in (step() for step in steps) if h < 0), 0)
        gone = not path.exists()
        if refused:
            log.info("%s can't go to the Recycle Bin: left alone", path.name)
        elif hr < 0 or not gone:
            log.info("Windows didn't bin %s (0x%08x)", path.name, hr & 0xFFFFFFFF)
        return gone
    finally:
        for obj in (item, op):
            if obj:
                _call(obj, 2)   # Release
        if started:
            ole32.CoUninitialize()
        del alive
