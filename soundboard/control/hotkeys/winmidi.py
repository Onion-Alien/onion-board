"""Windows' own MIDI input (winmm, over ctypes: no extra packages), for midi.py.

Windows gives each program one session with its MIDI service, made at the program's first
MIDI call and never made again. Setting up the mic restarts Windows' audio, and the MIDI
service with it. The program's session is then gone for good: Windows still lists its pads,
but midiInOpen says error 1 for every one of them until the program is started again. So once
the service has restarted, the pads are opened by a small helper process of our own, which
has a session of its own (`Helper`), a line at a time:

    app ── "OPEN <id> <which> <name>" (base64) / "CLOSE <id>" ──> helper
        <── "OPENED <id>" / "FAILED <id> <error>", then "MSG <id> <message>", "GONE <id>"

Never started otherwise. It quits when the app closes its input.
"""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import logging
import subprocess
import sys
import threading
from collections.abc import Callable

from soundboard.core.runtime.pollthread import PollThread, start

log = logging.getLogger(__name__)

ARG = "--midi-helper"
SERVICE = "midisrv"        # Windows MIDI Service (newer Windows 11; others have none)
NO_HELPER = -1             # the helper didn't start, or quit
HELPER_IDLE_S = 30.0       # with no pad open for this long, it goes


class Busy(OSError):
    """The device is open in another program."""


class Pending(OSError):
    """The device is being opened: `on_ready` says when to ask again."""


def _error(err: int) -> OSError:
    if err == MMSYSERR_ALLOCATED:
        return Busy(err, "in use by another program")
    if err == NO_HELPER:
        return OSError(err, "the MIDI helper didn't start")
    return OSError(err, f"midiInOpen failed ({err})")


def service_pid() -> int:
    """The process Windows' MIDI service runs in, or 0: stopped, not on this Windows, or
    it can't tell. Another one than before: the service restarted."""
    class STATUS(ctypes.Structure):   # SERVICE_STATUS_PROCESS
        _fields_ = [(n, wt.DWORD) for n in ("type", "state", "accepted", "exit",
                                            "service_exit", "check", "wait", "pid", "flags")]
    try:
        advapi = ctypes.WinDLL("advapi32")
        advapi.OpenSCManagerW.restype = advapi.OpenServiceW.restype = wt.HANDLE
        advapi.OpenSCManagerW.argtypes = (wt.LPCWSTR, wt.LPCWSTR, wt.DWORD)
        advapi.OpenServiceW.argtypes = (wt.HANDLE, wt.LPCWSTR, wt.DWORD)
        advapi.QueryServiceStatusEx.argtypes = (wt.HANDLE, wt.DWORD, ctypes.c_void_p, wt.DWORD,
                                                ctypes.POINTER(wt.DWORD))
        advapi.CloseServiceHandle.argtypes = (wt.HANDLE,)
        scm = advapi.OpenSCManagerW(None, None, 0x0001)   # SC_MANAGER_CONNECT
        if not scm:
            return 0
        try:
            h = advapi.OpenServiceW(scm, SERVICE, 0x0004)   # SERVICE_QUERY_STATUS
            if not h:
                return 0
            try:
                st, need = STATUS(), wt.DWORD()
                ok = advapi.QueryServiceStatusEx(h, 0, ctypes.byref(st), ctypes.sizeof(st),
                                                 ctypes.byref(need))
                return st.pid if ok and st.state == 4 else 0   # SERVICE_RUNNING
            finally:
                advapi.CloseServiceHandle(h)
        finally:
            advapi.CloseServiceHandle(scm)
    except (AttributeError, OSError):
        return 0


# ---------------------------------------------------------------------- winmm
MIM_OPEN, MIM_CLOSE, MIM_DATA = 0x3C1, 0x3C2, 0x3C3
CALLBACK_FUNCTION = 0x30000
MMSYSERR_ALLOCATED = 4

_Proc = ctypes.WINFUNCTYPE(None, wt.HANDLE, wt.UINT, ctypes.c_size_t, ctypes.c_size_t,
                           ctypes.c_size_t)


class _MIDIINCAPSW(ctypes.Structure):
    _fields_ = [("wMid", wt.WORD), ("wPid", wt.WORD), ("vDriverVersion", wt.UINT),
                ("szPname", wt.WCHAR * 32), ("dwSupport", wt.DWORD)]


class WinMM:
    """The real devices. `open(index, key)` starts one; its messages go to
    `on_message(key, msg)` and `on_closed(key)` on another thread. Once Windows' MIDI service
    has restarted, open() goes through the helper: it raises Pending, and `on_ready()` comes
    (on another thread too) when the same call will have the answer."""
    slow = True   # MidiIn lists its devices on a thread

    def __init__(self, helper: bool = True):
        self.on_message: Callable[[int, int], None] = lambda key, msg: None
        self.on_closed: Callable[[int], None] = lambda key: None
        self.on_ready: Callable[[], None] = lambda: None
        self._dll = None
        self._proc = _Proc(self._callback)   # kept alive as long as we are
        self._names: list[str] = []     # as last listed: what open()'s index means
        self._service = 0               # the MIDI service's process our session is with
        self._helper = Helper(self) if helper else None

    @property
    def dll(self):
        if self._dll is None:
            d = ctypes.WinDLL("winmm")
            d.midiInGetNumDevs.restype = wt.UINT
            d.midiInGetDevCapsW.argtypes = (ctypes.c_size_t, ctypes.POINTER(_MIDIINCAPSW),
                                            wt.UINT)
            d.midiInOpen.argtypes = (ctypes.POINTER(wt.HANDLE), wt.UINT, ctypes.c_size_t,
                                     ctypes.c_size_t, wt.DWORD)
            for fn in ("midiInStart", "midiInStop", "midiInReset", "midiInClose"):
                getattr(d, fn).argtypes = (wt.HANDLE,)
            self._dll = d
        return self._dll

    def devices(self) -> list[str]:
        """Input device names, in winmm's order (the index is what open() takes)."""
        try:
            n = self.dll.midiInGetNumDevs()
        except OSError:
            return []
        if not self._service and self._helper is not None:
            self._service = service_pid()
        names = []
        for i in range(n):
            caps = _MIDIINCAPSW()
            ok = self.dll.midiInGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == 0
            names.append(caps.szPname.strip() if ok else "")
        self._names = names
        return names

    def open(self, index: int, key: int):
        helper, names = self._helper, self._names
        if helper is not None and helper.on and index < len(names):
            return helper.open(names[index], names[:index].count(names[index]), key)
        h = wt.HANDLE()
        err = self.dll.midiInOpen(ctypes.byref(h), index,
                                  ctypes.cast(self._proc, ctypes.c_void_p).value, key,
                                  CALLBACK_FUNCTION)
        if err and err != MMSYSERR_ALLOCATED and helper is not None and self._service:
            now = service_pid()
            if now and now != self._service:
                log.info("Windows' MIDI service restarted: pads go through the helper")
                helper.on = True
                return self.open(index, key)
        if err:
            raise _error(err)
        self.dll.midiInStart(h)
        return h

    def close(self, handle):
        if isinstance(handle, Port):
            if self._helper is not None:
                self._helper.close(handle)
            return
        self.dll.midiInStop(handle)
        self.dll.midiInReset(handle)
        self.dll.midiInClose(handle)

    def tidy(self):
        """After a round of open()s: devices nobody asked for again are let go."""
        if self._helper is not None:
            self._helper.tidy()

    def quit(self):
        """The app is closing."""
        if self._helper is not None:
            self._helper.quit()

    def _callback(self, _h, msg, key, p1, _p2):
        try:
            if msg == MIM_DATA:
                self.on_message(key, p1)
            elif msg == MIM_CLOSE:
                self.on_closed(key)
        except Exception:  # noqa: BLE001 - never let an exception into winmm's thread
            log.exception("MIDI callback failed")


# ---------------------------------------------------------------------- the helper, our side
class Port:
    """A device the helper opens. `key`: who gets its messages (0: nobody has it yet)."""

    def __init__(self, ident: int, name: str, which: int):
        self.id, self.name, self.which = ident, name, which
        self.key = 0
        self.state: int | None = None   # None: being opened, 0: open, else the error
        self.asked = True
        self.proc: subprocess.Popen | None = None   # the helper that was asked


class Helper:
    """The process that opens the pads once our own session with Windows is gone. Its pipe is
    only written on one thread of ours, and read on another: nothing here waits."""

    def __init__(self, mm: WinMM):
        self.on = False                  # the pads go through it
        self._mm = mm
        self._ports: dict[int, Port] = {}
        self._next = 1
        self._lock = threading.Lock()    # over _ports
        self._work = PollThread("midi-helper")
        self._proc: subprocess.Popen | None = None   # (both: the work thread's)
        self._service = 0
        self._idle: threading.Timer | None = None

    # -- the UI thread
    def open(self, name: str, which: int, key: int) -> Port:
        with self._lock:
            port = next((p for p in self._ports.values()
                         if not p.key and (p.name, p.which) == (name, which)), None)
            if port is None:
                port = Port(self._next, name, which)
                self._next += 1
                self._ports[port.id] = port
                self._work.run(lambda p=port: self._open(p))
            port.asked = True
            if port.state is None:
                raise Pending(0, "being opened")
            if port.state == 0:
                port.key = key
                return port
            del self._ports[port.id]
            raise _error(port.state)

    def close(self, port: Port):
        with self._lock:
            self._ports.pop(port.id, None)
        self._work.run(lambda: self._send(f"CLOSE {port.id}"))
        self._maybe_idle()

    def tidy(self):
        with self._lock:
            left = [p for p in self._ports.values() if not p.key and not p.asked]
            for p in self._ports.values():
                p.asked = False
        for p in left:
            self.close(p)

    def quit(self):
        self._work.run(self._stop)

    def _maybe_idle(self):
        if self._idle is not None:
            self._idle.cancel()
        self._idle = t = threading.Timer(HELPER_IDLE_S, lambda: self._work.run(self._end_idle))
        t.daemon = True
        t.start()

    # -- the work thread
    def _open(self, port: Port):
        service = service_pid()
        if self._proc is None or self._proc.poll() is not None or service != self._service:
            self._stop()   # (its session went with the service it was made with)
            self._start(service)
        port.proc = self._proc
        name = base64.b64encode(port.name.encode()).decode()
        if not self._send(f"OPEN {port.id} {port.which} {name}"):
            self._answer(port.id, NO_HELPER)

    def _start(self, service: int):
        from soundboard.core.runtime import helperexe
        try:
            proc = subprocess.Popen(
                helperexe.command(ARG), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                bufsize=1, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as e:
            log.warning("the MIDI helper couldn't start (%s)", type(e).__name__)
            return
        self._proc, self._service = proc, service
        start(lambda: self._read(proc), "midi-helper-read")

    def _send(self, line: str) -> bool:
        proc = self._proc
        if proc is None or proc.stdin is None:
            return False
        try:
            proc.stdin.write(line + "\n")
            proc.stdin.flush()
        except (OSError, ValueError):   # it quit
            return False
        return True

    def _end_idle(self):
        with self._lock:
            used = bool(self._ports)
        if not used:
            self._stop()

    def _stop(self):
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(2)
        except subprocess.TimeoutExpired:
            proc.kill()

    # -- the read thread
    def _read(self, proc: subprocess.Popen):
        assert proc.stdout is not None
        with proc.stdout:
            for line in proc.stdout:
                try:
                    what, ident, *rest = line.split()
                    port = int(ident)
                    if what == "MSG":
                        self._message(port, int(rest[0]))
                    elif what in ("OPENED", "FAILED"):
                        self._answer(port, int(rest[0]) if rest else 0)
                    elif what == "GONE":
                        self._gone(port)
                except (ValueError, IndexError):
                    continue
        with self._lock:   # it ended: what it had open is closed, what it was asked isn't
            left = [i for i, p in self._ports.items() if p.proc is proc]
        for port in left:
            self._gone(port)
            self._answer(port, NO_HELPER)

    def _message(self, ident: int, msg: int):
        port = self._ports.get(ident)
        if port is not None and port.key:
            self._mm.on_message(port.key, msg)

    def _answer(self, ident: int, err: int):
        with self._lock:
            port = self._ports.get(ident)
            if port is None or port.state is not None:
                return
            port.state = err
        self._mm.on_ready()

    def _gone(self, ident: int):
        with self._lock:
            port = self._ports.get(ident)
            if port is None or port.state != 0:
                return
            if not port.key:   # opened and gone again before anyone had it
                del self._ports[ident]
        if port.key:
            self._mm.on_closed(port.key)


# ---------------------------------------------------------------------- the helper process
def serve(mm: WinMM, lines, say: Callable[[str], None]) -> None:
    """Do what the app's `lines` ask until they end."""
    handles: dict[int, object] = {}

    def message(ident: int, msg: int):
        if msg & 0xF0 in (0x80, 0x90, 0xB0, 0xC0):   # pads only: not the clock, 24 a beat
            say(f"MSG {ident} {msg}")
    mm.on_message = message
    mm.on_closed = lambda ident: say(f"GONE {ident}")
    for line in lines:
        what, ident, *rest = line.split()
        port = int(ident)
        if what == "OPEN":
            name = base64.b64decode(rest[1]).decode()
            found = [i for i, n in enumerate(mm.devices()) if n == name]
            which = int(rest[0])
            try:
                if which >= len(found):
                    raise OSError(2, "not there")   # MMSYSERR_BADDEVICEID
                handles[port] = mm.open(found[which], port)
            except OSError as e:
                say(f"FAILED {port} {e.errno or 1}")
            else:
                say(f"OPENED {port}")
        elif what == "CLOSE" and port in handles:
            mm.close(handles.pop(port))


def child_main() -> int:
    """The helper process (main.py ARG)."""
    if sys.platform != "win32":
        return 2
    from soundboard.speech.voices.sapidirect import _pipe
    lines, out = _pipe(-10, "r"), _pipe(-11, "w")
    lock = threading.Lock()   # (winmm's own threads answer too)

    def say(text: str):
        with lock:
            try:
                out.write(text + "\n")
                out.flush()
            except (OSError, ValueError):   # the app went away
                pass
    serve(WinMM(helper=False), lines, say)
    return 0
