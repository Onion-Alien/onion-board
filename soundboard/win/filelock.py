"""Which programs have a file open (Windows' Restart Manager): for the log, when a file can't
be replaced because something else is using it."""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from pathlib import Path


class _Process(ctypes.Structure):   # RM_PROCESS_INFO (with its RM_UNIQUE_PROCESS)
    _fields_ = [("pid", wintypes.DWORD), ("started", wintypes.FILETIME),
                ("name", wintypes.WCHAR * 256), ("service", wintypes.WCHAR * 64),
                ("kind", ctypes.c_int), ("status", wintypes.ULONG),
                ("session", wintypes.DWORD), ("restartable", wintypes.BOOL)]


def holders(path: Path) -> list[str]:
    """"name (pid)" of each program that has `path` open; [] if none, or it can't tell."""
    if sys.platform != "win32":
        return []
    try:
        rm = ctypes.WinDLL("rstrtmgr")
        session = wintypes.DWORD()
        if rm.RmStartSession(ctypes.byref(session), 0, ctypes.create_unicode_buffer(33)):
            return []
        try:
            files = (wintypes.LPCWSTR * 1)(str(path))
            if rm.RmRegisterResources(session, 1, files, 0, None, 0, None):
                return []
            need, n, why = wintypes.UINT(), wintypes.UINT(16), wintypes.DWORD()
            got = (_Process * 16)()
            if rm.RmGetList(session, ctypes.byref(need), ctypes.byref(n), got,
                            ctypes.byref(why)):
                return []
            return [f"{p.name} ({p.pid})" for p in got[:n.value]]
        finally:
            rm.RmEndSession(session)
    except (OSError, AttributeError):
        return []
