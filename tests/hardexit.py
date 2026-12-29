"""A test process that has to go, goes at once. On Windows os._exit still runs every DLL's
clean-up, with the process's other threads stopped wherever they were: one of them in the
middle of loading a DLL or drawing, and the exit waits for a lock nobody will ever let go
of. Both ways a worker is ended had it: pytest's faulthandler_exit_on_timeout printed the
stacks of a test over the limit, then left its worker standing there, so the run waited
for it until CI's own limit cancelled everything. TerminateProcess has no clean-up (the app
quits with it too: core/app.py's end_process)."""
import faulthandler
import os
import sys

AFTER_S = 3.0   # the stacks are printed first

if sys.platform == "win32":   # (now: loading it later can wait for the same lock)
    import ctypes
    _k32 = ctypes.WinDLL("kernel32")
    _k32.TerminateProcess.argtypes = (ctypes.c_void_p, ctypes.c_uint)


def now(code: int) -> None:
    if sys.platform == "win32":
        _k32.TerminateProcess(ctypes.c_void_p(-1), code)   # (-1: this process)
    os._exit(code)


def install() -> None:
    """faulthandler.dump_traceback_later(..., exit=True), what pytest calls for each test,
    ends the process with TerminateProcess AFTER_S after the stacks. By a Windows timer
    whose callback is TerminateProcess itself: a hung test can be holding Python's lock,
    and nothing in Python would get to run."""
    later, cancel = faulthandler.dump_traceback_later, faulthandler.cancel_dump_traceback_later
    if sys.platform != "win32" or getattr(later, "_ends_for_certain", False):
        return
    from ctypes import wintypes
    k32 = _k32
    k32.CreateTimerQueueTimer.argtypes = (
        ctypes.POINTER(wintypes.HANDLE), wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.ULONG)
    k32.DeleteTimerQueueTimer.argtypes = (wintypes.HANDLE,) * 3
    # called as (what we pass, a BOOLEAN 1): TerminateProcess(-1, 1), this process, an exit
    # code that's never 0 (only its lowest byte is set)
    end = ctypes.cast(k32.TerminateProcess, ctypes.c_void_p)
    # WT_EXECUTEINTIMERTHREAD, WT_EXECUTEONLYONCE: on the thread that's there from the first
    # timer on, as a new one can't start while a stuck one holds the loader lock
    this_process, how = ctypes.c_void_p(-1), 0x20 | 0x8
    timers: list = []

    def off() -> None:
        while timers:
            k32.DeleteTimerQueueTimer(None, timers.pop(), None)

    def dump_traceback_later(timeout, repeat=False, file=sys.stderr, exit=False):
        off()
        if exit:
            timer = wintypes.HANDLE()
            if k32.CreateTimerQueueTimer(ctypes.byref(timer), None, end, this_process,
                                         int((timeout + AFTER_S) * 1000), 0, how):
                timers.append(timer)
                exit = False
        later(timeout, repeat=repeat, file=file, exit=exit)

    def cancel_dump_traceback_later():
        off()
        cancel()
    dump_traceback_later._ends_for_certain = True   # pyright: ignore[reportFunctionMemberAccess]
    faulthandler.dump_traceback_later = dump_traceback_later
    faulthandler.cancel_dump_traceback_later = cancel_dump_traceback_later
