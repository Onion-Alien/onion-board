"""Keeps Qt's screens while Windows has none (every monitor off, unplugged, or changing
for a moment; a remote session going away).

Qt drops all its screens then. The next window anything makes (a toast, a tooltip, a
menu) ends the app with "Cannot create window: no screens available", and windows that
are already there have no screen to ask. Qt calls handleScreenChanges() from two places:
WM_DISPLAYCHANGE on its hidden ScreenChangeObserver window, and WM_SETTINGCHANGE on any
top-level Qt window. Both are held back while Windows lists no monitor, so Qt keeps the
screens it had, and WM_DISPLAYCHANGE is passed on once there is one again.

That check runs a moment before Qt counts the monitors itself, and the monitors can go
in between (Python's lock taken back after the check, monitors still going off one by
one): Qt then dropped every screen all the same. So Qt's own count is answered too: its
plugin's EnumDisplayMonitors goes through `_enum`, which, when Windows lists no monitor,
gives Qt the stand-in Windows itself shows while every display is off ("WinDisc"). Qt
keeps every screen it had for that one (QTBUG-33062) and drops it once a real monitor is
back."""
from __future__ import annotations

import atexit
import contextlib
import ctypes
import logging
import sys
import threading
import time
from typing import Any

log = logging.getLogger(__name__)

WM_SETTINGCHANGE, WM_DISPLAYCHANGE = 0x001A, 0x007E
GWLP_WNDPROC = -4
CLASS_PART = "ScreenChangeObserver"   # Qt's own hidden window ("Qt6112ScreenChange...")
LOOK_MS = 1000   # how often to look for a monitor while there's none
QT_PLUGIN = "qwindows.dll"   # Qt's Windows plugin: its own calls are answered (_enum)
STAND_IN = 0x7FFF0F0F   # the stand-in monitor's handle: never one Windows gives out
STAND_IN_NAME = "WinDisc"   # what Windows calls its monitor while every display is off
STAND_IN_RECT = (0, 0, 1024, 768)

_kept: dict[str, Any] = {}   # the window, Qt's own procedure, ours (kept alive), the timer
_slot_lock = threading.Lock()
_pinned_cbs: list[Any] = []   # ctypes trampolines kept alive past uninstall() for in-flight calls
# for crash reports: the spells without monitors it held Qt's screens through, those Qt's
# own count got the stand-in for, and when Windows last said the displays changed
# (time.monotonic(); 0: not this run)
_seen = {"held": 0, "stood_in": 0, "changed": 0.0, "standing_in": False}
_changes: list[float] = []   # when the screens last changed (time.monotonic(); CHANGES at most)
CHANGES = 200
_ready: dict[str, Any] = {}   # made once: the MONITORINFO struct, status()'s own user32


def status() -> dict:
    """What a crash report says about the screens (exitwatch): whether this runs, how
    many spells without monitors it held Qt's screens through, how many monitors Windows
    lists now and how long ago it last said the displays changed. Counts and seconds
    only: never a monitor's name, size or ID. Any thread."""
    out: dict[str, Any] = {"keep": "yes" if _kept else "no", "held": _seen["held"],
                           "stood_in": _seen["stood_in"]}
    if sys.platform == "win32":
        try:
            if "user32" not in _kept and "status_user32" not in _ready:
                _ready["status_user32"] = _user32()   # once: this runs every heartbeat
            out["monitors"] = _monitors(_kept.get("user32") or _ready["status_user32"])
        except Exception:  # noqa: BLE001 - a report goes without it
            pass
    if _seen["changed"]:
        out["change_s"] = max(0, round(time.monotonic() - _seen["changed"]))
    return out


def changes_within(seconds: float) -> int:
    """How often Windows said the screens changed in the last `seconds`, for a freeze report:
    screens that keep changing hold every window up, as long as they do. Any thread."""
    since = time.monotonic() - seconds
    return sum(at >= since for at in list(_changes))


def _user32():
    from ctypes import wintypes as wt
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.SetWindowLongPtrW.argtypes = (wt.HWND, ctypes.c_int, ctypes.c_void_p)
    u.SetWindowLongPtrW.restype = ctypes.c_void_p
    u.CallWindowProcW.argtypes = (ctypes.c_void_p, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    u.CallWindowProcW.restype = ctypes.c_ssize_t
    u.GetClassNameW.argtypes = (wt.HWND, wt.LPWSTR, ctypes.c_int)
    u.IsWindow.argtypes = (wt.HWND,)
    u.GetMonitorInfoW.argtypes = (wt.HMONITOR, ctypes.c_void_p)
    return u


def _monitor_info() -> type:
    """MONITORINFO, made once: _monitors runs on every crash-watch heartbeat (30 s), and
    a struct class made on each call was garbage left for the app's full collections."""
    if "info" not in _ready:
        from ctypes import wintypes as wt

        class Info(ctypes.Structure):
            _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT),
                        ("dwFlags", wt.DWORD)]
        _ready["info"] = Info
    return _ready["info"]


def _monitors(u) -> int:
    """How many monitors Windows lists and can describe (the ones Qt would take)."""
    from ctypes import wintypes as wt
    Info = _monitor_info()
    found = []
    proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.c_void_p, wt.LPARAM)

    def one(mon, _dc, _rect, _data):
        info = Info(cbSize=ctypes.sizeof(Info))
        if u.GetMonitorInfoW(mon, ctypes.byref(info)):
            found.append(mon)
        return True
    u.EnumDisplayMonitors(None, None, proc(one), 0)
    return len(found)


def _observer(u) -> int:
    """Qt's hidden screen-change window on this thread (0: not found)."""
    from ctypes import wintypes as wt
    found = []
    proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def one(hwnd, _data):
        name = ctypes.create_unicode_buffer(128)
        u.GetClassNameW(hwnd, name, 128)
        if CLASS_PART in name.value:
            found.append(hwnd)
        return True
    u.EnumThreadWindows(ctypes.windll.kernel32.GetCurrentThreadId(), proc(one), 0)
    return found[0] if found else 0


def _import_slot(module: str, dll: bytes, name: bytes) -> int:
    """The address of `module`'s import of `dll`!`name` (0: not loaded, not imported,
    or not a 64-bit module)."""
    base = ctypes.windll.kernel32.GetModuleHandleW
    base.restype = ctypes.c_void_p
    at = base(module)
    if not at:
        return 0

    def u32(off: int) -> int:
        return ctypes.c_uint32.from_address(at + off).value

    pe = u32(0x3C)
    if ctypes.c_uint16.from_address(at + pe + 24).value != 0x20B:   # PE32+ only
        return 0
    imports = u32(pe + 24 + 112 + 8)   # the import directory
    for i in range(4096):
        entry = imports + i * 20
        names, dll_name, slots = u32(entry), u32(entry + 12), u32(entry + 16)
        if not dll_name:
            return 0
        if ctypes.string_at(at + dll_name).lower() != dll:
            continue
        for j in range(4096):
            thunk = ctypes.c_uint64.from_address(at + (names or slots) + j * 8).value
            if not thunk:
                break
            if not thunk >> 63 and ctypes.string_at(at + thunk + 2) == name:
                return at + slots + j * 8
    return 0


def _address(fn) -> int:
    """Where a ctypes function pointer points."""
    return ctypes.cast(fn, ctypes.c_void_p).value or 0


def _set_slot(slot: int, value: int) -> None:
    from ctypes import wintypes as wt
    protect = ctypes.windll.kernel32.VirtualProtect
    protect.argtypes = (ctypes.c_void_p, ctypes.c_size_t, wt.DWORD, ctypes.c_void_p)
    old = wt.DWORD()
    if not protect(slot, 8, 0x04, ctypes.byref(old)):   # PAGE_READWRITE
        raise OSError("VirtualProtect failed")
    ctypes.c_uint64.from_address(slot).value = value
    protect(slot, 8, old.value, ctypes.byref(old))


def _guard_qts_count() -> bool:
    """Qt's plugin counts the monitors through `_enum` (see the module's docstring).
    GetMonitorInfoW is only answered while the stand-in is out, so Qt's frequent
    calls of it never wait on Python otherwise."""
    from ctypes import wintypes as wt
    enum_slot = _import_slot(QT_PLUGIN, b"user32.dll", b"EnumDisplayMonitors")
    info_slot = _import_slot(QT_PLUGIN, b"user32.dll", b"GetMonitorInfoW")
    if not enum_slot or not info_slot:
        log.info("Qt's monitor count couldn't be reached")
        return False
    each_type = ctypes.WINFUNCTYPE(wt.BOOL, ctypes.c_void_p, ctypes.c_void_p,
                                   ctypes.POINTER(wt.RECT), wt.LPARAM)
    enum_type = ctypes.WINFUNCTYPE(wt.BOOL, ctypes.c_void_p, ctypes.c_void_p,
                                   ctypes.c_void_p, wt.LPARAM)
    info_type = ctypes.WINFUNCTYPE(wt.BOOL, ctypes.c_void_p, ctypes.c_void_p)
    real_enum = enum_type(ctypes.c_uint64.from_address(enum_slot).value)
    real_info_at = ctypes.c_uint64.from_address(info_slot).value
    real_info = info_type(real_info_at)

    class Info(ctypes.Structure):   # MONITORINFOEXW
        _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT),
                    ("dwFlags", wt.DWORD), ("szDevice", wt.WCHAR * 32)]

    def info(mon, out):
        if mon == STAND_IN and out:
            size = ctypes.c_uint32.from_address(out).value
            fill = Info(cbSize=size, rcMonitor=wt.RECT(*STAND_IN_RECT),
                        rcWork=wt.RECT(*STAND_IN_RECT), szDevice=STAND_IN_NAME)
            ctypes.memmove(out, ctypes.byref(fill), min(size, ctypes.sizeof(Info)))
            return True
        return real_info(mon, out)

    ours_info = info_type(info)

    def stand_in(on: bool) -> None:
        with _slot_lock:   # (a count still running as uninstall() puts Qt's back: left be)
            if "enum_slot" in _kept and on != _seen["standing_in"]:
                _set_slot(info_slot, _address(ours_info) if on else real_info_at)
                _seen["standing_in"] = on

    def enum(dc, clip, each, data):
        if dc:   # a monitor's DC is only good inside Windows' own call: never Qt's way
            return real_enum(dc, clip, each, data)
        try:
            found = []

            def one(mon, _dc, rect, _data):
                if rect:
                    found.append((mon, wt.RECT.from_buffer_copy(rect.contents)))
                return True
            ok = real_enum(None, clip, each_type(one), 0)
            probe = Info(cbSize=ctypes.sizeof(Info))
            real = [(m, r) for m, r in found if real_info(m, ctypes.addressof(probe))]
            if not real and clip is None:   # no monitor: the stand-in
                if not _seen["standing_in"]:
                    _seen["stood_in"] += 1
                    log.info("Windows has no monitor right now: Qt keeps its screens")
                stand_in(True)
                real, ok = [(STAND_IN, wt.RECT(*STAND_IN_RECT))], True
            else:
                stand_in(False)
            call = each_type(each)
            for mon, rect in real:
                if not call(mon, None, ctypes.byref(rect), data):
                    break
            return ok
        except Exception:  # noqa: BLE001 - never break Qt's count: Qt's own way then
            log.debug("Qt's monitor count went its own way", exc_info=True)
            return real_enum(dc, clip, each, data)

    ours_enum = enum_type(enum)
    _pinned_cbs.extend((ours_enum, ours_info))
    with _slot_lock:   # (listed first: Qt can count on another thread straight away)
        _kept.update(enum_slot=enum_slot, enum_old=_address(real_enum),
                     info_slot=info_slot, info_old=real_info_at, enum_ours=ours_enum,
                     info_ours=ours_info)
        _set_slot(enum_slot, _address(ours_enum))
    return True


def install() -> bool:
    """Call once on the UI thread, after the QApplication is made."""
    if sys.platform != "win32" or _kept:
        return False
    try:
        return _install()
    except Exception:  # noqa: BLE001 - without it the app works as Qt does
        log.warning("couldn't look after Qt's screens", exc_info=True)
        return False


def _install() -> bool:
    from ctypes import wintypes as wt

    from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QTimer
    u = _user32()
    hwnd = _observer(u)
    if not hwnd:   # offscreen tests, or a Qt that does it another way
        log.info("Qt's screen-change window wasn't found")
        return False
    timer = QTimer()
    timer.setInterval(LOOK_MS)
    proc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    qts = {"proc": None}   # Qt's own procedure

    def hold_back(msg: int) -> bool:
        if not _kept:
            return False
        try:
            if msg == WM_DISPLAYCHANGE:
                _seen["changed"] = time.monotonic()
            if msg in (WM_DISPLAYCHANGE, WM_SETTINGCHANGE) and not _monitors(u):
                if not timer.isActive():   # (a spell without monitors: counted once)
                    _seen["held"] += 1
                    log.info("Windows has no monitor right now: keeping the screens as they are")
                    timer.start()
                return True
        except Exception:  # noqa: BLE001 - the message still reaches Qt
            log.debug("the monitor check failed", exc_info=True)
        return False

    def proc(h, msg, wp, lp):
        if msg == WM_DISPLAYCHANGE:   # (here and not in hold_back: each change once)
            _changes.append(time.monotonic())
            del _changes[:-CHANGES]
        if hold_back(msg):
            return 0
        return u.CallWindowProcW(qts["proc"], h, msg, wp, lp)

    class _Filter(QAbstractNativeEventFilter):
        def nativeEventFilter(self, event_type, message):   # noqa: N802 - Qt API
            if not _kept:
                return False, 0
            try:
                if event_type == b"windows_generic_MSG":
                    ptr = int(message)
                    if ptr and hold_back(wt.MSG.from_address(ptr).message):
                        return True, 0
            except Exception:  # noqa: BLE001 - never break Qt's message loop
                log.debug("the monitor check failed", exc_info=True)
            return False, 0

    def look():
        if not _kept or not u.IsWindow(hwnd):
            with contextlib.suppress(RuntimeError):
                timer.stop()
            return
        if _monitors(u):
            timer.stop()
            _seen["changed"] = time.monotonic()
            log.info("a monitor is back")
            u.CallWindowProcW(qts["proc"], hwnd, WM_DISPLAYCHANGE, 32, 0)   # Qt asks for the rest

    timer.timeout.connect(look)
    ours = proc_type(proc)
    _pinned_cbs.append(ours)
    get = u.GetWindowLongPtrW
    get.argtypes, get.restype = (wt.HWND, ctypes.c_int), ctypes.c_void_p
    qts["proc"] = get(hwnd, GWLP_WNDPROC)   # known before the first message can come
    if not qts["proc"]:
        log.info("Qt's screen-change window couldn't be taken over")
        return False
    filt = _Filter()
    _kept.update(user32=u, hwnd=hwnd, old=qts["proc"], proc=ours, timer=timer, filter=filt)
    u.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, ctypes.cast(ours, ctypes.c_void_p))
    app = QCoreApplication.instance()
    if app is not None:
        app.installNativeEventFilter(filt)
        app.aboutToQuit.connect(uninstall)
    atexit.register(uninstall)   # Qt destroys the window after Python could answer it
    try:
        _guard_qts_count()
    except Exception:  # noqa: BLE001 - the held messages still keep the screens
        log.warning("couldn't answer Qt's monitor count", exc_info=True)
    return True


def uninstall() -> None:
    """Qt's window is its own again (the app is quitting)."""
    if not _kept:
        return
    u, hwnd, old, timer = _kept["user32"], _kept["hwnd"], _kept["old"], _kept["timer"]
    filt = _kept.get("filter")
    if filt is not None:
        from PySide6.QtCore import QCoreApplication
        app = QCoreApplication.instance()
        if app is not None:
            with contextlib.suppress(RuntimeError):   # Qt's side is gone already
                app.removeNativeEventFilter(filt)
    if u.IsWindow(hwnd):
        u.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, old)
    if "enum_slot" in _kept:   # Qt counts the monitors its own way again
        with _slot_lock:
            _set_slot(_kept["enum_slot"], _kept["enum_old"])
            _set_slot(_kept.pop("info_slot"), _kept["info_old"])
            _kept.pop("enum_slot")   # a count still running sets no slot now
            _seen["standing_in"] = False
    with contextlib.suppress(RuntimeError):   # Qt's side is gone already
        timer.stop()
    _kept.clear()
