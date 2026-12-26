"""What uses this app's CPU and RAM, in detail: every thread (by name), the helper
programs it started, its loaded DLLs, disk use and handle counts. Only a debug run's
resource monitor asks (debugrun.ON); nothing here runs otherwise.

Windows only: elsewhere `snapshot()` gives what Python itself knows (thread names, no
times). Every call is from a worker thread, never the UI or an audio thread, and each
part fails on its own (a missing reading is left out, never an error)."""
from __future__ import annotations

import os
import sys
import threading
import time
from dataclasses import dataclass, field

from soundboard.core.diagnostics import hangwatch

TH32CS_SNAPPROCESS = 0x2
TH32CS_SNAPTHREAD = 0x4
TH32CS_SNAPMODULE = 0x8
TH32CS_SNAPMODULE32 = 0x10
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
THREAD_QUERY_INFORMATION = 0x0040
THREAD_QUERY_LIMITED_INFORMATION = 0x0800
THREAD_START_ADDRESS = 9   # ThreadQuerySetWin32StartAddress
MODULE_FROM_ADDRESS = 0x4 | 0x2   # ..._FROM_ADDRESS | ..._UNCHANGED_REFCOUNT
INVALID_HANDLE = -1
MAX_DEPTH = 6   # helpers of helpers: deeper than this is a loop of reused process ids


@dataclass
class Thread:
    tid: int
    name: str
    cpu_s: float | None   # CPU seconds used so far (user + kernel)


@dataclass
class Helper:
    pid: int
    name: str
    ram: int | None       # private working set (Task Manager's Memory column)
    cpu_s: float | None
    threads: int


@dataclass
class Snapshot:
    when: float                       # time.monotonic()
    threads: list[Thread] = field(default_factory=list)
    helpers: list[Helper] = field(default_factory=list)
    modules: list[tuple[str, int]] = field(default_factory=list)   # (DLL, image bytes)
    io: tuple[int, int] | None = None          # bytes read, written so far
    handles: int | None = None
    gdi: int | None = None
    user: int | None = None
    committed: int | None = None               # private bytes (commit charge)
    working_set: int | None = None             # incl. shared DLL pages
    python_blocks: int = 0


_api = None    # the Windows calls, False where missing
_names: dict[int, str] = {}   # native thread id -> a name worked out from its start


def _win():
    global _api
    if _api is not None:
        return _api or None
    if sys.platform != "win32":
        _api = False
        return None
    # (nothing is noted until it's done: a second thread asking meanwhile, as when Qt ends
    # the app, looks the calls up itself and isn't told there are none)
    try:
        import ctypes
        from ctypes import wintypes as w

        class ProcessEntry(ctypes.Structure):   # PROCESSENTRY32W
            _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD),
                        ("heap", ctypes.c_size_t), ("module", w.DWORD), ("threads", w.DWORD),
                        ("parent", w.DWORD), ("priority", w.LONG), ("flags", w.DWORD),
                        ("exe", w.WCHAR * 260)]

        class ThreadEntry(ctypes.Structure):   # THREADENTRY32
            _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("tid", w.DWORD),
                        ("owner", w.DWORD), ("base", w.LONG), ("delta", w.LONG),
                        ("flags", w.DWORD)]

        class ModuleEntry(ctypes.Structure):   # MODULEENTRY32W
            _fields_ = [("size", w.DWORD), ("module", w.DWORD), ("pid", w.DWORD),
                        ("glbl", w.DWORD), ("proc", w.DWORD), ("base", ctypes.c_void_p),
                        ("bytes", w.DWORD), ("handle", w.HMODULE),
                        ("name", w.WCHAR * 256), ("path", w.WCHAR * 260)]

        class Io(ctypes.Structure):   # IO_COUNTERS
            _fields_ = [(n, ctypes.c_ulonglong) for n in (
                "reads", "writes", "others", "read_bytes", "write_bytes", "other_bytes")]

        class Counters(ctypes.Structure):   # PROCESS_MEMORY_COUNTERS_EX2
            _fields_ = [("cb", w.DWORD), ("faults", w.DWORD),
                        *((n, ctypes.c_size_t) for n in (
                            "peak_ws", "ws", "peak_paged", "paged", "peak_nonpaged",
                            "nonpaged", "pagefile", "peak_pagefile", "private",
                            "private_ws")),
                        ("shared_commit", ctypes.c_ulonglong)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi")
        u32 = ctypes.WinDLL("user32")
        ntdll = ctypes.WinDLL("ntdll")
        k32.CreateToolhelp32Snapshot.restype = w.HANDLE
        k32.CreateToolhelp32Snapshot.argtypes = (w.DWORD, w.DWORD)
        for f, t in (("Process32FirstW", ProcessEntry), ("Process32NextW", ProcessEntry),
                     ("Thread32First", ThreadEntry), ("Thread32Next", ThreadEntry),
                     ("Module32FirstW", ModuleEntry), ("Module32NextW", ModuleEntry)):
            getattr(k32, f).argtypes = (w.HANDLE, ctypes.POINTER(t))
            getattr(k32, f).restype = w.BOOL
        k32.CloseHandle.argtypes, k32.CloseHandle.restype = (w.HANDLE,), w.BOOL
        k32.OpenProcess.argtypes, k32.OpenProcess.restype = (w.DWORD, w.BOOL, w.DWORD), w.HANDLE
        k32.OpenThread.argtypes, k32.OpenThread.restype = (w.DWORD, w.BOOL, w.DWORD), w.HANDLE
        k32.GetCurrentProcess.restype = w.HANDLE
        k32.GetProcessTimes.argtypes = (w.HANDLE, *[ctypes.POINTER(w.FILETIME)] * 4)
        k32.GetProcessIoCounters.argtypes = (w.HANDLE, ctypes.POINTER(Io))
        k32.GetProcessHandleCount.argtypes = (w.HANDLE, ctypes.POINTER(w.DWORD))
        k32.GetModuleHandleExW.argtypes = (w.DWORD, ctypes.c_void_p,
                                           ctypes.POINTER(w.HMODULE))
        k32.GetModuleFileNameW.argtypes = (w.HMODULE, w.LPWSTR, w.DWORD)
        describe = getattr(k32, "GetThreadDescription", None)   # Windows 10 1607 and later
        if describe is not None:
            describe.argtypes = (w.HANDLE, ctypes.POINTER(ctypes.c_wchar_p))
            describe.restype = ctypes.c_long
        k32.LocalFree.argtypes = (ctypes.c_void_p,)
        ntdll.NtQueryInformationThread.argtypes = (w.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                   w.ULONG, ctypes.c_void_p)
        ntdll.NtQueryInformationThread.restype = ctypes.c_long
        psapi.GetProcessMemoryInfo.argtypes = (w.HANDLE, ctypes.c_void_p, w.DWORD)
        u32.GetGuiResources.argtypes, u32.GetGuiResources.restype = (w.HANDLE, w.DWORD), w.DWORD
        _api = {"ct": ctypes, "w": w, "k32": k32, "psapi": psapi, "u32": u32, "nt": ntdll,
                "describe": describe, "me": k32.GetCurrentProcess(), "pid": os.getpid(),
                "Process": ProcessEntry, "Thread": ThreadEntry, "Module": ModuleEntry,
                "Io": Io, "Counters": Counters}
    except (OSError, AttributeError):
        _api = False
        return None
    return _api


def _walk(api, what: int, entry, first: str, after: str, pid: int = 0):
    """Every entry of one Toolhelp snapshot (processes, threads or modules)."""
    ct, k32 = api["ct"], api["k32"]
    snap = k32.CreateToolhelp32Snapshot(what, pid)
    if not snap or snap == ct.c_void_p(INVALID_HANDLE).value:
        return []
    out = []
    try:
        e = entry()
        e.size = ct.sizeof(entry)
        ok = getattr(k32, first)(snap, ct.byref(e))
        while ok:
            out.append(e)
            e = entry()
            e.size = ct.sizeof(entry)
            ok = getattr(k32, after)(snap, ct.byref(e))
    finally:
        k32.CloseHandle(snap)
    return out


def _filetime_s(ft) -> float:
    return ((ft.dwHighDateTime << 32) | ft.dwLowDateTime) / 1e7


def _process_times(api, handle) -> tuple[float, float] | None:
    """(created, CPU seconds) of a process."""
    w, ct = api["w"], api["ct"]
    c, e, k, u = (w.FILETIME() for _ in range(4))
    if not api["k32"].GetProcessTimes(handle, ct.byref(c), ct.byref(e), ct.byref(k),
                                      ct.byref(u)):
        return None
    return _filetime_s(c), _filetime_s(k) + _filetime_s(u)


def _counters(api, handle):
    c = api["Counters"]()
    c.cb = api["ct"].sizeof(c)
    return c if api["psapi"].GetProcessMemoryInfo(handle, api["ct"].byref(c), c.cb) else None


def _module_of(api, address: int) -> str | None:
    """The DLL (or exe) that `address` is in, by its file name."""
    if not address:
        return None
    w, ct = api["w"], api["ct"]
    mod = w.HMODULE()
    if not api["k32"].GetModuleHandleExW(MODULE_FROM_ADDRESS, ct.c_void_p(address),
                                         ct.byref(mod)):
        return None
    buf = ct.create_unicode_buffer(260)
    if not api["k32"].GetModuleFileNameW(mod, buf, 260):
        return None
    return os.path.basename(buf.value)


def _native_name(api, tid: int) -> str:
    """A thread Python doesn't know: the name its code gave it (Qt names its threads),
    else the DLL its code starts in ("portaudio.dll"), else its id."""
    if tid in _names:
        return _names[tid]
    ct, k32 = api["ct"], api["k32"]
    name = ""
    h = k32.OpenThread(THREAD_QUERY_INFORMATION | THREAD_QUERY_LIMITED_INFORMATION, False,
                       tid)
    if h:
        try:
            if api["describe"] is not None:
                text = ct.c_wchar_p()
                if api["describe"](h, ct.byref(text)) >= 0 and text.value is not None:
                    name = text.value.strip()
                    k32.LocalFree(ct.cast(text, ct.c_void_p))
            start = ct.c_void_p()
            module = None
            if api["nt"].NtQueryInformationThread(h, THREAD_START_ADDRESS, ct.byref(start),
                                                  ct.sizeof(start), None) >= 0:
                module = _module_of(api, start.value or 0)
            if module and module.lower() == "ntdll.dll" and not name:
                name = "Windows thread pool"   # its workers start in ntdll, for any DLL
            elif module and name:
                name = f"{name} ({module})"
            elif module:
                name = module
        finally:
            k32.CloseHandle(h)
    name = name or f"thread {tid}"
    _names[tid] = name
    return name


def _python_threads() -> dict[int, str]:
    out = {}
    for t in threading.enumerate():
        nid = getattr(t, "native_id", None)
        if nid is not None:
            out[nid] = "UI (main)" if t is threading.main_thread() else t.name
    return out


def thread_count() -> int | None:
    """How many threads this app has, Qt's, the audio's and Windows' own too (Python only
    knows its own); None where unknown."""
    api = _win()
    if api is None:
        return None
    try:
        return sum(e.owner == api["pid"] for e in _walk(
            api, TH32CS_SNAPTHREAD, api["Thread"], "Thread32First", "Thread32Next")) or None
    except OSError:
        return None


def gui_objects() -> tuple[int, int] | None:
    """(GDI objects, USER objects) this app has open; None where unknown. Windows gives a
    program 10,000 of each: Qt ends the app when it can't get one more for a window."""
    api = _win()
    if api is None:
        return None
    count, me = api["u32"].GetGuiResources, api["me"]
    return int(count(me, 0)), int(count(me, 1))


def snapshot() -> Snapshot:
    """Everything above, now. Call from a worker thread (a few ms on Windows)."""
    snap = Snapshot(when=time.monotonic(), python_blocks=sys.getallocatedblocks())
    named = _python_threads()
    api = _win()
    if api is None:
        snap.threads = [Thread(tid, name, None) for tid, name in named.items()]
        return snap
    ct, k32, me, pid = api["ct"], api["k32"], api["me"], api["pid"]
    try:
        tids = [e.tid for e in _walk(api, TH32CS_SNAPTHREAD, api["Thread"],
                                     "Thread32First", "Thread32Next") if e.owner == pid]
    except OSError:
        tids = list(named)
    for gone in set(_names) - set(tids):
        del _names[gone]   # a new thread may get its id: work its name out again
    times = hangwatch.cpu_times({t: t for t in tids})
    snap.threads = [Thread(t, named.get(t) or _native_name(api, t), times.get(t))
                    for t in tids]
    try:
        snap.helpers = _helpers(api)
    except OSError:
        pass
    try:
        mods = _walk(api, TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, api["Module"],
                     "Module32FirstW", "Module32NextW", pid)
        snap.modules = sorted(((m.name, int(m.bytes)) for m in mods), key=lambda m: -m[1])
    except OSError:
        pass
    io = api["Io"]()
    if k32.GetProcessIoCounters(me, ct.byref(io)):
        snap.io = (int(io.read_bytes), int(io.write_bytes))
    n = api["w"].DWORD()
    if k32.GetProcessHandleCount(me, ct.byref(n)):
        snap.handles = int(n.value)
    snap.gdi = int(api["u32"].GetGuiResources(me, 0))
    snap.user = int(api["u32"].GetGuiResources(me, 1))
    c = _counters(api, me)
    if c is not None:
        snap.committed, snap.working_set = int(c.private), int(c.ws)
    return snap


def _helpers(api) -> list[Helper]:
    """The programs this app started, and the ones they started (AI voice, Tor,
    downloads, text to speech...), each with its RAM and CPU."""
    k32, pid = api["k32"], api["pid"]
    procs = _walk(api, TH32CS_SNAPPROCESS, api["Process"], "Process32FirstW",
                  "Process32NextW")
    children: dict[int, list] = {}
    for p in procs:
        if p.pid != p.parent:
            children.setdefault(p.parent, []).append(p)
    mine = _process_times(api, api["me"])
    out, todo = [], [(pid, mine[0] if mine else 0.0, 0)]
    while todo:
        parent, parent_born, depth = todo.pop()
        if depth >= MAX_DEPTH:
            continue
        for p in children.get(parent, ()):
            h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, p.pid)
            if not h:
                continue
            try:
                times = _process_times(api, h)
                # a process id is reused: one older than its "parent" isn't its child
                if times is None or times[0] < parent_born:
                    continue
                c = _counters(api, h)
                ram = int(c.private_ws or c.ws) if c is not None else None
                out.append(Helper(p.pid, p.exe, ram, times[1], int(p.threads)))
                todo.append((p.pid, times[0], depth + 1))
            finally:
                k32.CloseHandle(h)
    return out


def cpu_share(seconds: float, elapsed: float) -> float:
    """CPU seconds over `elapsed` wall seconds as Task Manager's percent (of all cores)."""
    if elapsed <= 0:
        return 0.
    return max(0., min(100., 100 * seconds / elapsed / (os.cpu_count() or 1)))
