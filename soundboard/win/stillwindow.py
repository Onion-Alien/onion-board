"""A still picture of a window, over the window itself: a plain Windows window, not a Qt
one (that paints only once the event loop runs: too late to hide anything behind it).

Used for changing the main window's size unseen (ui/window/appearance/sizeswap.py). UI
thread only: GDI and window handles belong to the thread that made them."""
from __future__ import annotations

import ctypes
from ctypes import wintypes

from soundboard.win import winshot

FRAME_BOUNDS = 9      # DWMWA_EXTENDED_FRAME_BOUNDS: the frame as drawn (no resize border)
NO_TRANSITIONS = 3    # DWMWA_TRANSITIONS_FORCEDISABLED
CLOAK = 13            # DWMWA_CLOAK
_EX_STYLE = 0x00080000 | 0x08000000 | 0x80 | 0x20 | 0x8
# (layered, never activated, not on the taskbar, clicks go through, on top)
_WS_POPUP = 0x80000000
_SW_SHOWNOACTIVATE = 4
_ULW_OPAQUE = 4


def next_frame() -> None:
    """Wait until Windows has put the frame it's on together (16 ms at most at 60 Hz)."""
    ctypes.WinDLL("dwmapi").DwmFlush()


def set_attribute(hwnd: int, attribute: int, on: bool) -> None:
    v = wintypes.BOOL(on)
    ctypes.WinDLL("dwmapi").DwmSetWindowAttribute(wintypes.HWND(hwnd), attribute,
                                                  ctypes.byref(v), ctypes.sizeof(v))


class StillWindow:
    """What's on the screen where `hwnd` is drawn (its title bar and anything over it too),
    kept there until close(). In real pixels, so exact at any scale. OSError if it can't."""

    def __init__(self, hwnd: int):
        u, g, d = winshot._win()
        r = wintypes.RECT()
        if d is None or d.DwmGetWindowAttribute(hwnd, FRAME_BOUNDS, ctypes.byref(r),
                                                ctypes.sizeof(r)):
            raise OSError("no telling where the window is")
        user = ctypes.WinDLL("user32")
        user.CreateWindowExW.restype = wintypes.HWND
        user.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            *[ctypes.c_int] * 4, wintypes.HWND, wintypes.HANDLE, wintypes.HANDLE,
            ctypes.c_void_p]
        user.UpdateLayeredWindow.argtypes = [
            wintypes.HWND, wintypes.HDC, ctypes.c_void_p, ctypes.c_void_p, wintypes.HDC,
            ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        gdi = ctypes.WinDLL("gdi32")
        gdi.BitBlt.argtypes = [wintypes.HDC, *[ctypes.c_int] * 4, wintypes.HDC,
                               ctypes.c_int, ctypes.c_int, wintypes.DWORD]
        self._user = user
        self.hwnd = 0
        w, h = r.right - r.left, r.bottom - r.top
        screen, pic = u.GetDC(None), None
        try:
            pic = winshot._Bitmap(g, screen, w, h)
            if not gdi.BitBlt(pic.dc, 0, 0, w, h, screen, r.left, r.top, winshot.SRCCOPY):
                raise OSError("couldn't copy the screen")
            self.hwnd = user.CreateWindowExW(_EX_STYLE, "Static", None, _WS_POPUP,
                                             r.left, r.top, w, h, None, None, None, None) or 0
            at, size, src = (wintypes.POINT(r.left, r.top), wintypes.SIZE(w, h),
                             wintypes.POINT(0, 0))
            # the place, the size and the whole picture in one call: never seen half done
            if not self.hwnd or not user.UpdateLayeredWindow(
                    self.hwnd, screen, ctypes.byref(at), ctypes.byref(size), pic.dc,
                    ctypes.byref(src), 0, None, _ULW_OPAQUE):
                raise OSError("couldn't show the picture")
            user.ShowWindow(wintypes.HWND(self.hwnd), _SW_SHOWNOACTIVATE)
        except OSError:
            self.close()
            raise
        finally:
            if pic is not None:
                pic.close()
            u.ReleaseDC(None, screen)

    def close(self) -> None:
        hwnd, self.hwnd = self.hwnd, 0
        if hwnd:
            set_attribute(hwnd, CLOAK, True)   # (gone at once, no fading)
            self._user.DestroyWindow(wintypes.HWND(hwnd))
