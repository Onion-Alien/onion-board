"""What every Python thread's start goes through: its name in Windows, and no wait for it
on the window's thread.

The name (SetThreadDescription) is there so a
profiler, a crash dump or Task Manager-style tools tell the app's threads apart.
Python 3.13 doesn't do it itself: every thread shows up as an unnamed ucrtbase thread,
and the only way to find the Who's listening worker among 30 others was its wake rate.

`install()` wraps threading.Thread.start once: a thread started after it gives
itself its Python name ("voicesdk-listeners", "tts-speaker"...) as it begins to
run. It never fails a start: off Windows, on an old Windows without the call, or if
anything goes wrong, the thread just runs unnamed as before.

The wait: Thread.start returns once the new thread runs, however long that takes. Windows
lets no new thread run while any other thread of the app is loading a DLL, and a DLL takes
as long as its file does: with a slow or busy disk, or a virus scan of it, the window
stood still for 10 s and more in every kind of small background job (freeze reports from
26 PCs). Started from the window's thread, a thread is now left to come up by itself:
is_alive() and join() work at once, only `ident` and `native_id` are None until it runs.
It covers every Thread.start in the app and its libraries, so there's nothing to remember
in new code, except: a thread that must have answered within a time may not be running
yet. Other threads wait as before."""
from __future__ import annotations

import sys
import threading

THREAD_SET_LIMITED_INFORMATION = 0x0400

_api = None   # (OpenThread, SetThreadDescription, CloseHandle), False if missing


def _calls():
    global _api
    if _api is None:
        _api = False
        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import c_int, c_long, c_ulong, c_void_p, c_wchar_p
                k32 = ctypes.WinDLL("kernel32")
                k32.OpenThread.restype, k32.OpenThread.argtypes = c_void_p, (c_ulong, c_int,
                                                                             c_ulong)
                k32.SetThreadDescription.restype = c_long   # HRESULT (Windows 10 1607+)
                k32.SetThreadDescription.argtypes = (c_void_p, c_wchar_p)
                k32.CloseHandle.restype, k32.CloseHandle.argtypes = c_int, (c_void_p,)
                _api = (k32.OpenThread, k32.SetThreadDescription, k32.CloseHandle)
            except (OSError, AttributeError):
                pass
    return _api


def name_native(native_id: int | None, name: str) -> bool:
    """Name the OS thread `native_id` (threading.Thread.native_id). True if it worked."""
    api = _calls()
    if not isinstance(api, tuple) or not native_id or not name:   # None / False: not there
        return False
    open_thread, describe, close = api
    try:
        h = open_thread(THREAD_SET_LIMITED_INFORMATION, False, native_id)
        if not h:
            return False
        try:
            return describe(h, name[:120]) >= 0
        finally:
            close(h)
    except Exception:  # noqa: BLE001 - only a nicety
        return False


def over() -> None:
    """The last thing a thread from ``_thread.start_new_thread`` does. Asked for its name,
    Python made a stand-in Thread for it, and 3.12 (run from source) keeps that for good,
    with a Windows handle: one for every sound played. 3.13 lets go of it by itself."""
    if sys.version_info < (3, 13):
        with threading._active_limbo_lock:   # pyright: ignore[reportAttributeAccessIssue]
            threading._active.pop(   # pyright: ignore[reportAttributeAccessIssue]
                threading.get_ident(), None)


def install():
    """Name every thread started from now on (from inside it, as it begins to run),
    and the ones already running; and the window's thread (the one main.py runs on)
    never waits for one it starts."""
    start = threading.Thread.start
    if getattr(start, "_names_native", False):
        return

    def named_start(self, *args, **kwargs):
        run = self.run

        def named_run():
            name_native(threading.get_native_id(), self.name)
            run()
        self.run = named_run   # (the instance's: Thread._bootstrap_inner calls self.run)
        if threading.current_thread() is not threading.main_thread():
            start(self, *args, **kwargs)
            return
        # Thread.start ends in self._started.wait(). Setting it there instead says
        # "started" now; the thread sets it again as it comes up, which changes nothing.
        going = self._started   # pyright: ignore[reportAttributeAccessIssue]
        going.wait = going.set   # pyright: ignore[reportAttributeAccessIssue]
        try:
            start(self, *args, **kwargs)
        finally:
            del going.wait
    named_start._names_native = True
    named_start.__doc__ = start.__doc__
    threading.Thread.start = named_start
    for t in threading.enumerate():
        name_native(t.native_id, "ui" if t is threading.main_thread() else t.name)
