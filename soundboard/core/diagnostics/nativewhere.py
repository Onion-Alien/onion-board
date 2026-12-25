"""Which Windows or Qt files a stuck thread is in, for a freeze report: Python's own stack
ends at app.exec() when the window is stuck in a driver, Explorer or Qt.

The thread is stopped for well under a millisecond while the top of its stack is copied;
only then is the copy looked through for return addresses (a value that points right after
a call instruction in a loaded file). Old ones left on the stack can be among them, so it
says where the thread likely is, not a full stack. File names only."""
from __future__ import annotations

import re
import sys

STACK_BYTES = 32 * 1024
MAX_MODULES = 6
THREAD_ACCESS = 0x0002 | 0x0008 | 0x0040   # suspend, get context, query
CONTEXT_CONTROL_INTEGER = 0x100003         # (x64)
CONTEXT_SIZE, FLAGS_AT, RSP_AT, RIP_AT = 1232, 0x30, 0x98, 0xF8
# at the end of nearly every wait: they say nothing
PLUMBING = {"ntdll.dll", "kernelbase.dll", "kernel32.dll", "win32u.dll"}
_NAME = re.compile(r"^[a-z0-9_.\-]{1,40}\.(?:dll|pyd|exe|drv|ax)$")
OTHER = "other"   # a file of another program inside the app: its name isn't said


def _calls(before: bytes) -> bool:
    """The 7 bytes before an address end in a call instruction."""
    return (before[2] == 0xE8                                       # call rel32
            or (before[1] == 0xFF and before[2] == 0x15)            # call [rip+rel32]
            or (before[1] == 0xFF and before[2] & 0x38 == 0x10)     # call [reg+disp32]
            or (before[4] == 0xFF and before[5] & 0x38 == 0x10)     # call [reg+disp8]
            or (before[5] == 0xFF and before[6] & 0x38 == 0x10))    # call reg / [reg]


def modules_of(native_id: int, limit: int = MAX_MODULES) -> list[str]:
    """The files thread `native_id` (not the calling one) is in, the innermost first,
    each once; [] where it can't be told (not 64-bit Intel Windows)."""
    if sys.platform != "win32" or sys.maxsize < 2 ** 32:
        return []
    import platform
    if platform.machine().upper() not in ("AMD64", "X86_64"):
        return []
    try:
        return _modules_of(native_id, limit)
    except (OSError, AttributeError, ValueError, MemoryError):
        return []


def _modules_of(native_id: int, limit: int) -> list[str]:
    import ctypes
    import struct
    from bisect import bisect_right
    from ctypes import c_size_t, c_void_p, wintypes
    # PyDLL: Python's lock is kept, so no other thread of ours runs (and waits for
    # something the stopped one holds) in between. Everything is made before the stop,
    # and nothing is asked of Windows' heap or its list of files until it's over.
    k32 = ctypes.PyDLL("kernel32")
    k32.OpenThread.restype = k32.GetCurrentProcess.restype = c_void_p
    k32.OpenThread.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    for f in (k32.SuspendThread, k32.ResumeThread, k32.CloseHandle):
        f.argtypes = (c_void_p,)
    k32.SuspendThread.restype = wintypes.DWORD
    k32.GetThreadContext.argtypes = (c_void_p, c_void_p)
    k32.VirtualQuery.argtypes, k32.VirtualQuery.restype = (c_void_p, c_void_p, c_size_t), c_size_t
    read = k32.ReadProcessMemory
    read.argtypes = (c_void_p, c_void_p, c_void_p, c_size_t, c_void_p)
    me = k32.GetCurrentProcess()
    room = ctypes.create_string_buffer(CONTEXT_SIZE + 16)
    ctx = (ctypes.addressof(room) + 15) & ~15   # (Windows wants it on 16 bytes)
    ctypes.c_uint32.from_address(ctx + FLAGS_AT).value = CONTEXT_CONTROL_INTEGER
    rsp = ctypes.c_uint64.from_address(ctx + RSP_AT)
    rip = ctypes.c_uint64.from_address(ctx + RIP_AT)
    region = (c_size_t * 8)()   # MEMORY_BASIC_INFORMATION: [0] base, [3] size
    stack = ctypes.create_string_buffer(STACK_BYTES)
    size = 0
    h = k32.OpenThread(THREAD_ACCESS, False, native_id)
    if not h:
        return []
    try:
        if k32.SuspendThread(h) == 0xFFFFFFFF:
            return []
        try:
            if (k32.GetThreadContext(h, ctx)
                    and k32.VirtualQuery(rsp.value, region, ctypes.sizeof(region))):
                size = min(STACK_BYTES, region[0] + region[3] - rsp.value)
                if not read(me, rsp.value, stack, size, None):
                    size = 0
        finally:
            k32.ResumeThread(h)
    finally:
        k32.CloseHandle(h)
    if not size:
        return []
    loaded = _loaded()
    starts = [m[0] for m in loaded]

    def name(address: int) -> str:
        i = bisect_right(starts, address) - 1
        return loaded[i][2] if i >= 0 and address < loaded[i][0] + loaded[i][1] else ""
    out = [n for n in (name(rip.value),) if n]
    before = ctypes.create_string_buffer(7)
    for (value,) in struct.iter_unpack("<Q", stack.raw[:size // 8 * 8]):
        n = name(value)
        # (read through Windows: a file unloaded meanwhile is an error, not a crash)
        if n and n not in out and read(me, value - 7, before, 7, None) and _calls(before.raw):
            out.append(n)
            if len(out) >= limit + len(PLUMBING):
                break
    said = [n for n in out if n not in PLUMBING] or out
    return list(dict.fromkeys(said))[:limit]


def _loaded() -> list[tuple[int, int, str]]:
    """(address, size, name to say) of every file loaded in the app, by address."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32")
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    k32.K32EnumProcessModules.argtypes = (ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                          ctypes.c_void_p)
    k32.K32GetModuleInformation.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                            wintypes.DWORD)
    k32.K32GetModuleFileNameExW.argtypes = (ctypes.c_void_p, ctypes.c_void_p, wintypes.LPWSTR,
                                            wintypes.DWORD)
    me, need = k32.GetCurrentProcess(), wintypes.DWORD()
    handles = (ctypes.c_void_p * 2048)()
    if not k32.K32EnumProcessModules(me, handles, ctypes.sizeof(handles), ctypes.byref(need)):
        return []
    info = (ctypes.c_size_t * 3)()   # MODULEINFO: base, size (a DWORD), entry point
    path = ctypes.create_unicode_buffer(1024)
    ours, out = _our_folders(), []
    for h in handles[:min(2048, need.value // ctypes.sizeof(ctypes.c_void_p))]:
        if (k32.K32GetModuleInformation(me, h, info, ctypes.sizeof(info))
                and k32.K32GetModuleFileNameExW(me, h, path, 1024)):
            out.append((info[0], info[1] & 0xFFFFFFFF, said_name(path.value, ours)))
    return sorted(out)


def _our_folders() -> tuple[str, ...]:
    """Where the app's own files are, and Windows' (a graphics driver's are there too)."""
    import os
    from pathlib import Path
    here = [sys.base_prefix, sys.prefix, getattr(sys, "_MEIPASS", ""),
            str(Path(__file__).resolve().parents[3]), os.environ.get("SystemRoot", "")]
    return tuple(p.replace("/", "\\").rstrip("\\").lower() + "\\" for p in here if p)


def said_name(path: str, folders: tuple[str, ...]) -> str:
    """A loaded file as the report says it: the name of one of the app's or Windows' own,
    else only OTHER (which other program is on the PC is nobody's business)."""
    path = path.replace("/", "\\").removeprefix("\\\\?\\").lower()
    name = path.rsplit("\\", 1)[-1]
    return name if path.startswith(folders) and _NAME.match(name) else OTHER
