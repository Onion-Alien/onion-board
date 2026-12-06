"""Is another program's window over all of ours?

Qt calls a window "visible" while a maximised program or a full-screen game sits over it,
so the main window's meters went on moving 24 times a second behind a game nobody could
see them under. `covered` asks Windows: the window in front is another program's, an
ordinary one (not see-through, not the desktop or the taskbar, not hidden by Windows), and
its frame takes in all of ours. Anything it can't tell counts as not covered, so a window
someone can see is never slowed down.

ctypes only (no Qt): the caller hands over its window's handle (winId)."""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes as wt

DWMWA_EXTENDED_FRAME_BOUNDS = 9   # the frame as drawn (no invisible resize border)
DWMWA_CLOAKED = 14                # Windows keeps it hidden (another desktop, a suspended app)
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x8
WS_EX_LAYERED = 0x80000           # can be see-through (Chrome and Electron set it opaque)
LWA_COLORKEY, LWA_ALPHA = 0x1, 0x2
# in front when clicked, but under every window: the desktop and the taskbars
UNDER_ALL = frozenset({"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"})

_api = None


def _load():
    """user32 and dwmapi with their own prototypes (own WinDLL objects: other modules'
    ctypes.windll.user32 prototypes are left as they are)."""
    global _api
    if _api is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        d = ctypes.WinDLL("dwmapi")
        u.GetForegroundWindow.restype = wt.HWND
        u.GetWindowThreadProcessId.argtypes = (wt.HWND, ctypes.POINTER(wt.DWORD))
        u.GetWindowThreadProcessId.restype = wt.DWORD
        u.IsIconic.argtypes = (wt.HWND,)
        u.IsWindowVisible.argtypes = (wt.HWND,)
        u.GetClassNameW.argtypes = (wt.HWND, wt.LPWSTR, ctypes.c_int)
        u.GetWindowRect.argtypes = (wt.HWND, ctypes.POINTER(wt.RECT))
        u.GetLayeredWindowAttributes.argtypes = (wt.HWND, ctypes.POINTER(wt.DWORD),
                                                 ctypes.POINTER(ctypes.c_ubyte),
                                                 ctypes.POINTER(wt.DWORD))
        get_long = getattr(u, "GetWindowLongPtrW", None) or u.GetWindowLongW
        get_long.argtypes = (wt.HWND, ctypes.c_int)
        get_long.restype = ctypes.c_ssize_t
        d.DwmGetWindowAttribute.argtypes = (wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD)
        d.DwmGetWindowAttribute.restype = ctypes.c_long
        _api = (u, d, get_long)
    return _api


def _frame(u, d, hwnd) -> tuple[int, int, int, int] | None:
    r = wt.RECT()
    if (d.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r),
                                ctypes.sizeof(r)) != 0
            and not u.GetWindowRect(hwnd, ctypes.byref(r))):
        return None
    return r.left, r.top, r.right, r.bottom


def _opaque(u, get_long, hwnd) -> bool:
    """Not see-through: not layered, or layered at full alpha with no colour key (a
    window drawn with per-pixel alpha can't be asked: it counts as see-through)."""
    if not get_long(hwnd, GWL_EXSTYLE) & WS_EX_LAYERED:
        return True
    key, alpha, flags = wt.DWORD(), ctypes.c_ubyte(), wt.DWORD()
    if not u.GetLayeredWindowAttributes(hwnd, ctypes.byref(key), ctypes.byref(alpha),
                                        ctypes.byref(flags)):
        return False
    return not flags.value & LWA_COLORKEY and (not flags.value & LWA_ALPHA or alpha.value == 255)


def covered(hwnd: int) -> bool:
    """Another program's window is in front and over all of the window `hwnd` (a
    maximised program, a full-screen game on the same screen). False when unsure."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        u, d, get_long = _load()
        mine = wt.HWND(hwnd)
        front = u.GetForegroundWindow()
        if not front or front == hwnd:
            return False
        pid = wt.DWORD()
        u.GetWindowThreadProcessId(front, ctypes.byref(pid))
        if pid.value == os.getpid():   # one of ours (a dialog, the overlay)
            return False
        if u.IsIconic(front) or not u.IsWindowVisible(front):
            return False
        if get_long(mine, GWL_EXSTYLE) & WS_EX_TOPMOST:   # ours stays on top of it
            return False
        if not _opaque(u, get_long, front):
            return False
        name = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(front, name, 64)
        if name.value in UNDER_ALL:
            return False
        cloaked = wt.DWORD()
        if (d.DwmGetWindowAttribute(front, DWMWA_CLOAKED, ctypes.byref(cloaked),
                                    ctypes.sizeof(cloaked)) == 0 and cloaked.value):
            return False
        f, m = _frame(u, d, front), _frame(u, d, mine)
        if f is None or m is None or m[0] >= m[2] or m[1] >= m[3]:
            return False
        return f[0] <= m[0] and f[1] <= m[1] and f[2] >= m[2] and f[3] >= m[3]
    except (OSError, AttributeError, ValueError):
        return False
