"""The mic effect's start log: what one set-up did, and when it failed, why Windows didn't
start the effect, as far as this PC can show it.

The admin step (`--direct-mic install`, Windows' prompt or the mic helper) writes it as it
goes to REPORT, beside the admin logs, started afresh each step: every log line with its
time, the mic's effect settings at each stage, and on a failure what can only be seen as
admin (Code Integrity, audiodg's loaded files). `snapshot()` is the part anyone can read,
for when no admin step ran. What the app does with it: soundboard/online/micreport.py.

Everything here is a look: it never changes anything, and never fails the step.
Audio callbacks never come near it."""
from __future__ import annotations

import calendar
import ctypes
import functools
import hashlib
import logging
import os
import re
import struct
import subprocess
import sys
import time
import uuid
import winreg
from collections import deque
from collections.abc import Callable, Collection, Iterable, Sequence
from pathlib import Path

from engine.mic import micdriver
from engine.mic.micbase import (CAPTURE_KEY, CLSID, DISABLE_SYSFX, EFFECT_SET, EFFECT_SET_NOW,
                                ENDPOINTS_KEY, FX, MODES_KEY, OWN_EFFECTS, RAW_OFFERED,
                                VOICE_CLARITY, _CREATE_NO_WINDOW, bundled_dll, data_dir,
                                install_dir, ring_path)
from engine.mic.micring import MAGIC
from soundboard.win import systools

log = logging.getLogger(__name__)

REPORT = "mic-start.log"   # in data_dir().parent: admins write it, users read it
REPORT_BYTES = 48 * 1024   # the step's own lines stop here; a failure's findings still fit
TOOL_S = 15                # one look at Windows (an event log, PowerShell) gets this long
APO_LOG = "apo.log"        # in data_dir(): the effect's own log (obmic.cpp logv)
EVENT_SOURCE = "Onion Board mic"   # obmic.cpp eventLog
ADMIN_START_FAILED = "the admin step couldn't start"   # micadmin.event (exit code 5)
DLL_MARK = "obmic"         # how a file of ours shows up in Windows' event logs
CLASS_KEY = r"SYSTEM\CurrentControlSet\Control\Class"   # the drivers
# DEVPKEY_Device_InstallDate: a device has it, and a mic's Properties keep the one its
# settings were last made from
DRIVER_PUT_ON = "{83da6326-97a6-4088-9453-a1923f573b29},100"
# the kinds of stream a driver can say it makes (AUDIO_SIGNALPROCESSINGMODE_...)
STREAM_KINDS = {"{C18E2F7E-933D-4965-B7D1-1EEF228D2AF3}": "default",
                "{9E90EA20-B493-4FD1-A1A8-7E1361A956CF}": "raw",
                "{98951333-B9CD-48B1-A0A3-FF40682D73F7}": "calls",
                "{FC1CFC9B-B9D6-4CFA-B5E0-4BB2166878B2}": "speech",
                "{4780004E-7133-41D8-8C74-660DADD2C0EE}": "media",
                "{B26FEB0D-EC94-477C-9494-D1AB8E753F6E}": "movies"}
MOVE_S = 0.5               # ring_moving: this long between its two looks
RING_FRESH_MS = 120_000    # the effect's last block this recent: it ran during the step
LOG_FRESH_S = 900          # the effect's log written this recent: about this set-up
LOG_TAIL = 32 * 1024       # how much of the effect's log is read for what it says
MIC_SHUT_UNDONE = 10       # micadmin's exit code: the effect came off a mic it shut
ALONE = "alone in its effect list"   # micadmin's stage after _alone_in_list

# what the mic check's Windows error means, for the ones worth naming
HRESULTS = {
    0x88890004: "AUDCLNT_E_DEVICE_INVALIDATED",
    0x8889000A: "AUDCLNT_E_DEVICE_IN_USE (another app has the mic to itself)",
    0x88890008: "AUDCLNT_E_UNSUPPORTED_FORMAT",
    0x88890010: "AUDCLNT_E_CPUUSAGE_EXCEEDED",
    0x88890014: "AUDCLNT_E_ENDPOINT_OFFLOAD_NOT_CAPABLE",
    0x8889000F: "AUDCLNT_E_ENDPOINT_CREATE_FAILED",
    0x88890006: "AUDCLNT_E_BUFFER_SIZE_ERROR",
    0x88890026: "AUDCLNT_E_RESOURCES_INVALIDATED",
    0x80070005: "E_ACCESSDENIED (Windows' microphone privacy setting, or a policy)",
    0x80070490: "E_NOTFOUND",
    0x800401F0: "CO_E_NOTINITIALIZED",
    0x8007007E: "a file Windows' audio has to load isn't there (ERROR_MOD_NOT_FOUND)",
    0x8007007F: "a file Windows' audio loaded lacks what it asks for (ERROR_PROC_NOT_FOUND)",
    0x800700C1: "a file Windows' audio has to load is damaged (ERROR_BAD_EXE_FORMAT)",
    0x800700E1: "a virus scanner blocked a file (ERROR_VIRUS_INFECTED)",
    0x800704EC: "a policy blocked a file (ERROR_ACCESS_DISABLED_BY_POLICY)",
    0x80070241: "Windows refused a file's signature (ERROR_INVALID_IMAGE_HASH)",
    0x80070242: "Windows refused a file's signature (ERROR_DRIVER_BLOCKED)",
    0x800711C7: "App Control blocked a file (ERROR_SYSTEM_INTEGRITY_POLICY_VIOLATION)",
}
# ...the ones that say an effect on the mic couldn't be loaded, not that the mic is at fault
LOAD_FAILED = {0x8007007E, 0x8007007F, 0x800700C1, 0x800700E1, 0x800704EC, 0x80070241,
               0x80070242, 0x800711C7}
_RIGHTS_WRITE = 0x2 | 0x4 | 0x10000000 | 0x40000000   # write, append, generic all, generic write
_EFFECT_SIDS = {"LS", "WR", "AU", "BU", "WD", "S-1-5-19", "S-1-5-33", "S-1-5-11", "S-1-1-0",
                "S-1-5-32-545"}   # audiodg's account and the groups it's in


def _quiet(fallback=None):
    """A look that fails says so in the log, and never stops the step it's in."""
    def wrap(fn):
        @functools.wraps(fn)
        def run(*args, **kw):
            try:
                return fn(*args, **kw)
            except Exception as e:  # noqa: BLE001 - only a log: the step goes on
                log.info("mic start log: %s failed: %s: %s", fn.__name__, type(e).__name__, e)
                return fallback
        return run
    return wrap


class _Lines(logging.Handler):
    """Every line the step logs goes in the report too, with its time; the same few lines
    over and over (a mic that won't open is tried hundreds of times) once, with how many."""

    def __init__(self):
        super().__init__()
        self.recent: deque[str] = deque(maxlen=4)
        self.again = 0

    def emit(self, record):
        try:
            line = self.format(record)
            if line in self.recent:
                self.again += 1
                return
            self.flush()
            self.recent.append(line)
            _write(line)
        except Exception:  # noqa: BLE001 - a log handler never raises
            pass

    def flush(self):
        if self.again:
            _write(f"(the same lines {self.again} more times)")
            self.again = 0


_path: Path | None = None    # the report while a step writes it (begin() to end())
_started = 0.0
_written = 0
_handler: _Lines | None = None
_stages: dict[str, dict] = {}   # stage -> the mic's effect values there
_last_seen: dict[str, dict] = {}   # mic -> its values at the stage before
_last_set: dict[str, str] = {}     # mic -> set_line() at the stage before


def report_path() -> Path:
    return data_dir().parent / REPORT


def _write(line: str, *, force: bool = False):
    global _written
    if _path is None or (_written > REPORT_BYTES and not force):
        return
    text = f"+{time.monotonic() - _started:7.2f}s {line}\n"
    with open(_path, "a", encoding="utf-8", errors="replace") as f:
        f.write(text)
    _written += len(text)


@_quiet()
def begin(step: Sequence[str]):
    """An admin step starts: the report is started afresh, with what it is and on what."""
    global _path, _started, _written, _handler
    _path = None   # (until the file is there: a begin that fails leaves nothing open)
    _stages.clear()
    _last_seen.clear()
    _last_set.clear()
    path = report_path()
    path.write_text("", encoding="utf-8")
    _path, _started, _written = path, time.monotonic(), 0
    _write(f"step: {' '.join(step)}")
    for line in _about_this_pc():
        _write(line)
    _handler = _Lines()
    logging.getLogger().addHandler(_handler)


@_quiet()
def end(code: int, guids: Iterable[str] = ()):
    """The step ended with exit code `code`: a failure gets everything that can be found
    out about it (slow: Windows' event logs, PowerShell), a success only its code."""
    global _path, _handler
    if _path is None:
        return
    if _handler is not None:
        _handler.flush()
        logging.getLogger().removeHandler(_handler)
    if code:
        for line in findings(list(guids), code):
            _write(line, force=True)
    _write(f"exit code: {code}", force=True)
    _path, _handler = None, None


@_quiet()
def stage(name: str, guids: Iterable[str] = ()):
    """One stage of the step: the mics' effect settings as they are now, so what Windows or
    a driver changed between two stages shows ("before the write", "after the restart")."""
    if _path is None:
        return
    _write(f"--- {name}")
    for g in dict.fromkeys(g.lower() for g in guids):
        now = fx_dump(g)
        before = _last_seen.get(g)
        _last_seen[g] = now
        _stages.setdefault(name, {})[g] = now
        for line in fx_lines(now) if before is None else fx_changes(before, now):
            _write(f"  {g} {line}")
        effects = set_line(g)
        if effects != _last_set.get(g):
            _write(f"  {g} {effects}")
        _last_set[g] = effects


def active() -> bool:
    return _path is not None


# ------------------------------------------------------------------------- the PC

def _about_this_pc() -> list[str]:
    from soundboard import __version__
    lines = [f"app: {__version__}, {'frozen' if getattr(sys, 'frozen', False) else 'source'}"]
    v = _key_values(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion")
    build = sys.getwindowsversion().build if sys.platform == "win32" else 0
    lines.append(f"windows: build {build}.{v.get('UBR', '?')}, {v.get('EditionID', '?')}, "
                 f"{v.get('DisplayVersion', v.get('ReleaseId', '?'))}, this version put on "
                 f"{_since(v.get('InstallDate'))}")
    lines.append(f"running as: {_account()}, {rights()}")
    return lines + _tried(_copies)[0]


def _since(when) -> str:
    """How long ago a Unix time was ("?": none)."""
    return f"{time.time() - when:.0f} s ago" if isinstance(when, int) and when else "?"


def _copies() -> tuple[list[str], list[str]]:
    """How many copies of the app run (one failure sent five logs at once), how long this
    one has, and whether Windows is shutting down (its answers are odd then)."""
    from engine.capture import appprocs
    exe = Path(sys.executable).name.lower()
    n = sum(name == exe for name in appprocs.running().values())
    began = appprocs.process_started(os.getpid())
    age = f"{time.time() - _unix(began):.0f} s ago" if began else "?"
    down = bool(ctypes.windll.user32.GetSystemMetrics(0x2000))   # SM_SHUTTINGDOWN
    return [f"copies of this app running: {n}, this one started {age}, Windows started "
            f"{_tick() / 1000:.0f} s ago, shutting down: {'yes' if down else 'no'}"], []


def _unix(filetime: int) -> float:
    """Windows' FILETIME (100 ns steps since 1601) as time.time()."""
    return filetime / 1e7 - 11644473600


def _account() -> str:
    """Whose rights this look has (only the kind, never the name)."""
    try:
        admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        admin = False
    system = os.environ.get("USERNAME", "").upper().endswith("$")
    return "SYSTEM (the mic helper)" if system else "admin" if admin else "the signed-in user"


# what the admin step needs, or could use instead (rights())
RIGHTS = ("SeBackupPrivilege", "SeRestorePrivilege", "SeTakeOwnershipPrivilege",
          "SeSecurityPrivilege")


def rights() -> str:
    """Which of RIGHTS this process has, how many rights in all, and what kind of token it
    is (elevation 1: UAC is off or a built-in account, 2: a prompt's, 3: not elevated;
    integrity 12288: high): why an admin step has no backup rights. Never fails."""
    from ctypes import wintypes
    try:
        advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                            ctypes.POINTER(wintypes.HANDLE)]
        advapi.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                               wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        advapi.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR,
                                                 ctypes.c_void_p]
        token = wintypes.HANDLE()
        if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008,
                                       ctypes.byref(token)):
            return f"rights: can't tell (error {ctypes.get_last_error()})"
        try:
            def ask(what: int) -> bytes:
                buf, size = ctypes.create_string_buffer(4096), wintypes.DWORD()
                if not advapi.GetTokenInformation(token, what, buf, len(buf),
                                                  ctypes.byref(size)):
                    raise ctypes.WinError(ctypes.get_last_error())
                if what == 25:   # TokenIntegrityLevel: its SID's last number
                    sid = ctypes.string_at(ctypes.c_void_p.from_buffer(buf).value or 0, 12)
                    return sid[8:12]
                return buf.raw[:size.value]
            held = ask(3)   # TokenPrivileges: a count, then 12 bytes each (LUID, attributes)
            luids = {held[i:i + 8] for i in range(4, len(held) - 11, 12)}
            have = []
            for name in RIGHTS:
                luid = ctypes.create_string_buffer(8)
                there = advapi.LookupPrivilegeValueW(None, name, luid) and luid.raw in luids
                have.append(f"{name[2:-9]} {'yes' if there else 'no'}")
            kind, level = (int.from_bytes(ask(w)[:4], "little") for w in (18, 25))
            return (f"rights: {', '.join(have)}, {len(luids)} in all, elevation {kind}, "
                    f"integrity {level}")
        finally:
            kernel.CloseHandle(token)
    except Exception as e:  # noqa: BLE001
        return f"rights: can't tell ({type(e).__name__})"


def _key_values(root, path: str) -> dict:
    out: dict = {}
    try:
        with winreg.OpenKey(root, path) as k:
            i = 0
            while True:
                try:
                    name, value, _kind = winreg.EnumValue(k, i)
                except OSError:
                    return out
                out[name] = value
                i += 1
    except OSError:
        return out


# ------------------------------------------------------------------- the mic's settings

def fx_dump(guid: str) -> dict:
    """Every value in the mic's FxProperties: {name: what's in it, readable}."""
    values = _key_values(winreg.HKEY_LOCAL_MACHINE, rf"{CAPTURE_KEY}\{guid}\FxProperties")
    return {name: _shown(v) for name, v in sorted(values.items())}


def _shown(v) -> str:
    if isinstance(v, bytes):
        return "bytes:" + v[:48].hex() + ("..." if len(v) > 48 else "")
    if isinstance(v, list):
        return "|".join(map(str, v))
    return str(v)


def _about_effects(name: str) -> bool:
    """One of the values that decide what runs on a mic (a driver can hold hundreds more:
    its tuning, which says nothing here)."""
    low = name.lower()
    return low.startswith((FX.split(",")[0].lower() + ",", MODES_KEY.split(",")[0].lower() + ",")) \
        or low == DISABLE_SYSFX.lower()


def _with_names(name: str, value: str) -> str:
    said = f"{name} = {value}"
    names = [_effect_name(c) or _missing(name, c)
             for c in re.findall(r"\{[0-9a-fA-F-]{36}\}", value)]
    return said + "  (" + ", ".join(n or "?" for n in names) + ")" if any(names) else said


def _missing(name: str, clsid: str) -> str:
    """Says so when the effect `clsid` in the slot `name` isn't registered on this PC:
    Windows then starts nothing in that list. "" for anything else."""
    from engine.mic import micstate
    fx, _, pid = name.lower().partition(",")
    if fx != FX.split(",")[0].lower() or pid == "0" or micstate.effect_registered(clsid):
        return ""   # (0: which kind of mic it's for, not an effect)
    return "NOT ON THIS PC"


def fx_lines(values: dict) -> list[str]:
    """The values that decide which effects run, with the name of what's in each."""
    if not values:
        return ["no FxProperties values"]
    lines = [_with_names(n, v) for n, v in values.items() if _about_effects(n)]
    return [*lines, f"({len(values) - len(lines)} other values, the driver's own)"]


def fx_changes(before: dict, now: dict, shown: int = 20) -> list[str]:
    """What changed from one stage to the next, whichever value it was."""
    lines = []
    for name in sorted(before.keys() | now.keys()):
        if before.get(name) != now.get(name):
            lines.append(f"changed {name}: {before.get(name, '(none)')} -> "
                         + (_with_names(name, now[name]).partition(" = ")[2]
                            if name in now else "(gone)")
                         + ("" if _about_effects(name) else "  (the driver's own value)"))
    return lines[:shown] or ["no change"]


def _effect_name(clsid: str) -> str:
    """What an effect CLSID is: ours, or its registered name and file."""
    if clsid.upper() == CLSID:
        return "Onion Board"
    v = _key_values(winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Classes\CLSID\{clsid}")
    dll = _key_values(winreg.HKEY_LOCAL_MACHINE,
                      rf"SOFTWARE\Classes\CLSID\{clsid}\InprocServer32").get("", "")
    bits = [str(v.get("", "")), Path(str(dll)).name if dll else ""]
    return " ".join(b for b in bits if b)


def enhancements_off(values: dict) -> bool:
    """"Audio enhancements: off" on the mic: Windows starts no effect there."""
    v = values.get(DISABLE_SYSFX, "")
    return bool(v) and v != "0" and not set(v.removeprefix("bytes:")) <= {"0"}


def ours_in(values: dict) -> bool:
    return any(CLSID in v.upper() for k, v in values.items()
               if k.lower().startswith(FX.split(",")[0].lower() + ","))


_SETS = {OWN_EFFECTS: "Device Default Effects", VOICE_CLARITY: "Voice Clarity"}


def set_line(guid: str, props: dict | None = None) -> str:
    """Which set of effects is chosen for the mic and which one Windows uses: it can keep
    Voice Clarity whatever was chosen (micstate.clarity_kept)."""
    if props is None:
        props = _key_values(winreg.HKEY_LOCAL_MACHINE, rf"{CAPTURE_KEY}\{guid}\Properties")
    chosen, now = str(props.get(EFFECT_SET, "")), props.get(EFFECT_SET_NOW, "?")
    used = next((word for clsid, word in _SETS.items() if isinstance(now, bytes)
                 and uuid.UUID(clsid).bytes_le in now), _shown(now))
    return (f"audio enhancements: {_SETS.get(chosen.upper(), chosen) or 'not chosen'}, "
            f"in use: {used}")


# PKEY_AudioEndpoint_Supports_EventDriven_Mode and PKEY_AudioEngine_DeviceFormat (Properties)
EVENT_DRIVEN = "{1da5d803-d492-4edd-8c23-e0c0ffee7f0e},7"
DEVICE_FORMAT = "{f19f064d-082c-4e27-bc73-6882a1bb8e4c},0"


def stream_line(props: dict) -> str:
    """How its driver streams: whether it says it can be driven by events (a test PC's real mic
    does and runs endpoint effects; its virtual mic doesn't, and runs only stream ones), and
    the format Windows opens the device in (not the one apps get)."""
    fmt = props.get(DEVICE_FORMAT)   # (bytes: its kind and size, 8, then a WAVEFORMATEX)
    said = "?"
    if isinstance(fmt, bytes) and len(fmt) >= 24:
        tag, channels, rate, _bytes, _align, bits = struct.unpack_from("<HHIIHH", fmt, 8)
        said = f"{rate} Hz, {channels} ch, {bits} bit, tag {tag:#x}"
    return (f"driven by events: {_shown(props.get(EVENT_DRIVEN, 'does not say'))}, "
            f"device format: {said}")


def device_lines(guid: str) -> list[str]:
    """What kind of device the mic is: its name, how it's connected (the enumerator),
    its hardware ids without the serial part, its driver's name and version."""
    props = _key_values(winreg.HKEY_LOCAL_MACHINE, rf"{CAPTURE_KEY}\{guid}\Properties")
    state = _key_values(winreg.HKEY_LOCAL_MACHINE, rf"{CAPTURE_KEY}\{guid}").get("DeviceState")
    name = props.get("{b3f8fa53-0004-438e-9003-51a46e139bfc},6", "")
    desc = props.get("{a45c254e-df1c-4efd-8020-67d146a850e0},2", "")
    lines = [f"mic {guid}: {desc} ({name}), DeviceState {state}"]
    lines.append(f"  {set_line(guid, props)}")
    raw = props.get(RAW_OFFERED)   # (bytes: its kind, 1, then the flag)
    lines.append("  raw streams (no effects in them): " + (
        "doesn't say" if not isinstance(raw, bytes) else
        "offered" if any(raw[8:10]) else "not offered"))
    lines.append(f"  {stream_line(props)}")
    kinds = micdriver.modes(guid)
    lines.append("  kinds of stream its driver says it makes: " + (
        "can't tell" if kinds is None else ", ".join(STREAM_KINDS.get(k, k) for k in kinds)
        or "doesn't know the question (Windows runs only old-style effects on it)"))
    instance = str(props.get("{b3f8fa53-0004-438e-9003-51a46e139bfc},2", ""))
    instance = re.sub(r"^\{[^}]*\}\.", "", instance)
    if not instance:
        lines.append("  no device id among its properties")
        return lines
    enum = instance.split("\\", 1)[0]
    lines.append(f"  connected by: {enum}, hardware: {_no_serial(instance)}")
    dev = _key_values(winreg.HKEY_LOCAL_MACHINE,
                      rf"SYSTEM\CurrentControlSet\Enum\{instance}")
    driver = dev.get("Driver")
    if driver:
        d = _key_values(winreg.HKEY_LOCAL_MACHINE, rf"{CLASS_KEY}\{driver}")
        lines.append(f"  driver: {d.get('DriverDesc', '?')} by {d.get('ProviderName', '?')}, "
                     f"version {d.get('DriverVersion', '?')} ({d.get('DriverDate', '?')}), "
                     f"{d.get('InfPath', '?')}, service {dev.get('Service', '?')}")
    # (not the driver's own registry key: many drivers write to it at every start of Windows,
    # and a log then read as if the driver was put on again just then)
    settings = _changed(rf"{CAPTURE_KEY}\{guid}\FxProperties")
    notes = _changed(rf"{ENDPOINTS_KEY}\{guid}")
    lines.append(f"  last changed: its effect settings {settings}, our notes on it {notes}, "
                 f"Windows started {_tick() / 1000:.0f} s ago")
    lines.append(f"  driver put on: {_ago(_driver_put_on(instance))}, the one Windows last set "
                 f"this mic up with: {_ago(_filetime(props.get(DRIVER_PUT_ON)))}")
    return lines


def _changed(path: str) -> str:
    """How long ago anything last changed in this registry key: what took the effect off a
    mic was never to be told."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as k:
            return _ago(winreg.QueryInfoKey(k)[2])
    except OSError as e:
        return f"? ({type(e).__name__})"


def _ago(filetime: int | None) -> str:
    return f"{time.time() - _unix(filetime):.0f} s ago" if filetime else "?"


def _filetime(value) -> int | None:
    """The time in one of a mic's Properties (bytes: its kind, 1, then the FILETIME)."""
    return int.from_bytes(value[8:16], "little") or None \
        if isinstance(value, bytes) and len(value) >= 16 else None


def _driver_put_on(instance: str) -> int | None:
    """When the driver a device has now was put on it (a FILETIME), as Device Manager knows
    it: an update counts, a start of Windows doesn't. Windows only tells it through this
    call; the registry's copy is closed to everyone but itself."""
    class Key(ctypes.Structure):
        _fields_ = [("fmtid", ctypes.c_byte * 16), ("pid", ctypes.c_ulong)]
    fmtid, pid = DRIVER_PUT_ON.split(",")
    key = Key((ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(fmtid).bytes_le), int(pid))
    try:
        cfg = ctypes.WinDLL("cfgmgr32")
        node, kind = ctypes.c_ulong(), ctypes.c_ulong()
        when, size = ctypes.c_ulonglong(), ctypes.c_ulong(8)
        if cfg.CM_Locate_DevNodeW(ctypes.byref(node), ctypes.c_wchar_p(instance), 1) \
                or cfg.CM_Get_DevNode_PropertyW(node, ctypes.byref(key), ctypes.byref(kind),
                                                ctypes.byref(when), ctypes.byref(size), 0):
            return None   # (1: also a device that isn't there now)
        return when.value or None
    except (AttributeError, OSError):
        return None


def _no_serial(instance: str) -> str:
    """A device id without its last part, which can be the device's serial number."""
    return "\\".join(instance.split("\\")[:2])


# ------------------------------------------------------------------- the effect's file

def dll_lines() -> tuple[list[str], list[str]]:
    """Whether Windows can load the effect: (lines, causes found)."""
    from engine.mic.micstate import same_dll
    lines, causes = [], []
    reg = _key_values(winreg.HKEY_LOCAL_MACHINE,
                      rf"SOFTWARE\Classes\CLSID\{CLSID}\InprocServer32")
    dll = str(reg.get("", ""))
    lines.append(f"registered: {dll or 'NOT REGISTERED'}, "
                 f"threading {reg.get('ThreadingModel', '?')}")
    if not dll:
        causes.append("effect-not-registered")
        return lines, causes
    path = Path(dll)
    try:
        st = path.stat()
    except OSError as e:
        lines.append(f"effect file: not there ({type(e).__name__}, error {e.winerror})")
        causes.append("effect-file-missing")
        return lines, causes
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        ours = hashlib.sha256(bundled_dll().read_bytes()).hexdigest()[:16] \
            if bundled_dll().is_file() else "?"
        lines.append(f"effect file: {st.st_size} bytes, sha256 {digest}, this app's copy {ours}, "
                     f"attributes {getattr(st, 'st_file_attributes', 0):#x}")
        if ours != "?" and not same_dll(path, bundled_dll()):
            # an older app's effect: this app's set-up puts its own in place
            causes.append("effect-file-old")
    except OSError as e:
        lines.append(f"effect file: there, but this look can't read it (error {e.winerror}): "
                     "something is holding or blocking it")
        causes.append("effect-file-unreadable")
    sddl = _sddl(path)
    lines.append(f"effect file's access: {sddl}")
    if sddl and not _lets(sddl, 0x1 | 0x20 | 0x80000000 | 0x10000000):
        causes.append("effect-file-denied")
    lines.append(f"folder {install_dir().name}'s access: {_sddl(install_dir())}")
    return lines, causes


def log_lines() -> tuple[list[str], list[str]]:
    """Whether the effect can write its log: (lines, causes found). Windows' account for it
    is LOCAL SERVICE; the effect's own word on it (the event log) is in event_lines."""
    lines, causes = [], []
    folder = data_dir()
    file = folder / APO_LOG
    sddl = _sddl(folder)
    lines.append(f"log folder's access: {sddl}")
    if sddl and not _lets(sddl, _RIGHTS_WRITE):
        causes.append("log-folder-denied")
    if not file.exists():
        lines.append("effect's log: no file")
        return lines, causes
    st = file.stat()
    readonly = bool(getattr(st, "st_file_attributes", 0) & 1)
    fsddl = _sddl(file)
    lines.append(f"effect's log: {st.st_size} bytes, last written "
                 f"{time.time() - st.st_mtime:.0f} s ago, read-only {readonly}, access {fsddl}")
    if readonly or (fsddl and not _lets(fsddl, _RIGHTS_WRITE)):
        causes.append("log-file-denied")
    return lines, causes


@_quiet(([], []))
def effect_said() -> tuple[list[str], list[str]]:
    """What the effect's own log says about its last start, when that was recent: the audio
    engine loaded it and asked it for formats, but never ran it (LockForProcess) because
    every format asked was one it doesn't take (it takes 32-bit float and 16, 24 or 32-bit
    integer PCM; older versions took float only): (lines, causes)."""
    file = data_dir() / APO_LOG
    try:
        if time.time() - file.stat().st_mtime > LOG_FRESH_S:
            return [], []
        with open(file, "rb") as f:
            f.seek(max(0, f.seek(0, os.SEEK_END) - LOG_TAIL))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return [], []
    tail = text.splitlines()
    # this start: from the last time a process loaded it
    start = max((i for i, s in enumerate(tail) if "dll loaded" in s), default=0)
    tail = tail[start:]
    asked = list(dict.fromkeys(m.group(1) for s in tail
                               for m in [re.search(r"format asked: (.*?) \(other side", s)] if m))
    if not asked or any(": lock:" in s for s in tail):
        return [], []
    return ([f"the effect was asked for {', '.join(asked)} and never ran (none of them is a "
             "format it takes)"], ["format-refused"])


def _wrote_log(since: float) -> bool:
    """The effect wrote its log at `since` (time.time()) or later."""
    try:
        return (data_dir() / APO_LOG).stat().st_mtime >= since - 1
    except OSError:
        return False


def _heard_from_effect(since: float) -> bool:
    """The effect wrote its log at `since` (time.time()) or later, or ran on a mic lately."""
    return _wrote_log(since) or ring_lines()[1]


def _sddl(path: Path) -> str:
    """`path`'s access list as text; "" if it can't be read."""
    from ctypes import wintypes
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.LPWSTR),
        ctypes.c_void_p]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    sd = ctypes.c_void_p()
    # SE_FILE_OBJECT, DACL_SECURITY_INFORMATION
    if advapi.GetNamedSecurityInfoW(str(path), 1, 4, None, None, None, None, ctypes.byref(sd)):
        return ""
    text = wintypes.LPWSTR()
    try:
        if not advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                sd, 1, 4, ctypes.byref(text), None):
            return ""
        value = text.value or ""
        kernel.LocalFree(text)
        return value
    finally:
        kernel.LocalFree(sd)


_ACE = re.compile(r"\(([AD]);([^;]*);([^;]*);;;([^)]*)\)")
_LETTERS = {"FA": 0x10000000, "GA": 0x10000000, "FW": 0x40000000, "GW": 0x40000000,
            "FR": 0x80000000, "GR": 0x80000000, "GX": 0x20, "FX": 0x20, "RC": 0, "CC": 0x1,
            "DC": 0x2, "LC": 0x4, "SW": 0x8, "RP": 0x10, "WP": 0x20, "DT": 0x40, "LO": 0x80,
            "CR": 0x100, "SD": 0x10000, "WD": 0x40000, "WO": 0x80000}


def _mask(rights: str) -> int:
    if rights.lower().startswith("0x"):
        return int(rights, 16)
    return sum(_LETTERS.get(rights[i:i + 2], 0) for i in range(0, len(rights), 2))


def _lets(sddl: str, wanted: int) -> bool:
    """Whether `sddl` (a file or folder's access list) gives the effect's account any of the
    `wanted` rights: no Deny entry for it naming them, and an Allow that does. Inherit-only
    entries say nothing about the thing itself. Good enough to name a cause, not a proof:
    the effect's own failed write (the event log) is that."""
    allowed = False
    for kind, flags, rights, sid in _ACE.findall(sddl.partition("D:")[2] or sddl):
        if sid not in _EFFECT_SIDS or "IO" in flags:
            continue
        if _mask(rights) & wanted:
            if kind == "D":
                return False
            allowed = True
    return allowed


# ------------------------------------------------------------------ Windows' event logs

def _events(channel: str, query: str, count: int = 200) -> tuple[list[dict], str]:
    """Events from a Windows event log, newest first: ([{id, time, text}], why not)."""
    try:
        r = subprocess.run([systools.tool("wevtutil"), "qe", channel, f"/q:{query}", "/rd:true",
                            f"/c:{count}", "/f:xml"], capture_output=True, text=True,
                           errors="replace", timeout=TOOL_S, creationflags=_CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        return [], type(e).__name__
    if r.returncode:
        return [], f"can't read it (code {r.returncode})"
    out = []
    for xml in re.findall(r"<Event .*?</Event>", r.stdout, re.S):
        m = re.search(r"<EventID[^>]*>(\d+)<", xml)
        t = re.search(r"SystemTime='([^']+)'", xml)
        data = re.findall(r"<Data[^>]*>([^<]*)</Data>", xml)
        out.append({"id": int(m.group(1)) if m else 0, "time": t.group(1)[:19] if t else "?",
                    "text": " | ".join(d for d in data if d)})
    return out, ""


_DAY_MS = 7 * 86400 * 1000
_RECENT = f"TimeCreated[timediff(@SystemTime) <= {_DAY_MS}]"


def event_lines() -> tuple[list[str], list[str]]:
    """What Windows' own logs say about the effect in the last week: (lines, causes)."""
    lines, causes = [], []

    def mentions(events: list[dict], *marks: str) -> list[dict]:
        return [e for e in events if any(m in e["text"].lower() for m in marks)]

    ci, why = _events("Microsoft-Windows-CodeIntegrity/Operational",
                      f"*[System[{_RECENT}]]", 500)
    hits = mentions(ci, DLL_MARK)
    lines.append("Code Integrity log: "
                 + (why or f"{len(ci)} events this week, {len(hits)} about the effect"))
    for e in hits[:8]:
        lines.append(f"  {e['time']} event {e['id']}: {e['text'][:300]}")
    if hits:
        causes.append("blocked-by-code-integrity")
    for channel, name in (("Microsoft-Windows-AppLocker/EXE and DLL", "AppLocker"),
                          ("Microsoft-Windows-Windows Defender/Operational", "Defender")):
        got, why = _events(channel, f"*[System[{_RECENT}]]", 300)
        hits = mentions(got, DLL_MARK, "onion board mic")
        lines.append(f"{name} log: "
                     + (why or f"{len(got)} events this week, {len(hits)} about the effect"))
        for e in hits[:5]:
            lines.append(f"  {e['time']} event {e['id']}: {e['text'][:300]}")
        if hits:
            causes.append(f"blocked-by-{name.lower()}")
    own, why = _events("Application",
                       f"*[System[Provider[@Name='{EVENT_SOURCE}'] and {_RECENT}]]", 30)
    lines.append(f"the effect's own events: {why or len(own)}")
    for e in own[:12]:
        lines.append(f"  {e['time']} event {e['id']}: {e['text'][:300]}")
    fresh, _why = _events("Application", f"*[System[Provider[@Name='{EVENT_SOURCE}'] and "
                                         "TimeCreated[timediff(@SystemTime) <= 900000]]]", 10)
    if any("can't write its log" in e["text"] for e in fresh):   # (now: not last week's)
        causes.append("log-write-failed")
    if any(ADMIN_START_FAILED in e["text"] for e in fresh):   # it says which part, and why
        causes.append("admin-start-failed")
    crashes, why = _events("Application",
                           f"*[System[(EventID=1000 or EventID=1001) and {_RECENT}]]", 100)
    hits = [e for e in mentions(crashes, "audiodg", DLL_MARK) if _is_crash(e)]
    died = _crashes(hits)
    lines.append(f"audio engine crashes this week: {why or len(died)}")
    for e in died[:5]:
        said, cause = _crash_said(e)
        lines += [f"  {e['time']} event {e['id']}: {e['text'][:300]}", *(f"    {x}" for x in said)]
        causes.append(cause)
    return lines, list(dict.fromkeys(causes))


_SAME_CRASH_S = 120   # Windows' own reports of a crash (1001) come this soon after its 1000


def _utc(text: str) -> float:
    """Unix seconds of "2026-12-25T01:40:49" (an event) or with a space (the effect's log),
    both UTC; 0 if it isn't one."""
    try:
        return calendar.timegm(time.strptime(text[:19].replace(" ", "T"), "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0


def _crashes(events: list[dict]) -> list[dict]:
    """One event for each crash in `events`: Windows logs one crash as an event 1000 and up
    to two 1001s, and three events of one crash were counted as three."""
    out = [e for e in events if e["id"] != 1001]
    for e in reversed(events):   # (oldest first: a crash with no 1000 keeps its first 1001)
        if e["id"] == 1001 and not any(-2 <= _utc(e["time"]) - _utc(k["time"]) <= _SAME_CRASH_S
                                       for k in out):
            out.append(e)
    return sorted(out, key=lambda e: e["time"], reverse=True)


def _crash_said(event: dict) -> tuple[list[str], str]:
    """What's known of one crash of the audio engine: (lines, cause). The file Windows names
    is where it was noticed: damaged memory (c0000374) is always noticed in ntdll.dll,
    whoever did it. So this says too whether the effect was in that process, whether it
    was running there, and which other effects were."""
    fields = [f.strip() for f in event["text"].split("|")]
    died = _utc(event["time"])
    lines, cause = [], "audio-engine-crashed"
    if event["id"] == 1000 and len(fields) >= 10:
        try:   # event 1000: ..., module, version, stamp, code, offset, process, its start
            pid, began = int(fields[8], 16), _unix(int(fields[9], 16))
        except ValueError:
            pid, began = 0, 0
        if pid and 0 < began <= died:
            text, word = _effect_in(pid, began, died)
            lines.append(f"{fields[6]} in {fields[3]}, the process ran {(died - began) / 3600:.1f}"
                         f" h; the effect: {text}")
            cause += word
        if DLL_MARK in fields[3].lower():
            cause = "audio-engine-crashed-in-effect"
    files, why = _crash_files(died)
    lines.append(f"loaded in it: {', '.join(files) or why or 'no effects'}")
    return lines, cause


def _effect_in(pid: int, began: float, died: float) -> tuple[str, str]:
    """What the effect's log says of the audio engine's process `pid`, which ran from `began`
    to `died`: (text, the end of the cause's name). Windows uses a process number again, so
    lines outside that time are another process's."""
    try:
        text = (data_dir() / APO_LOG).read_text("utf-8", "replace")
    except OSError as e:
        return f"can't tell ({type(e).__name__})", ""
    first, last, locked = 0.0, 0.0, 0
    for s in text.splitlines():
        m = re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) pid (\d+): (.*)", s)
        if not m or not (t := _utc(m.group(1))):
            continue
        first = first or t   # (the log starts afresh when it's full)
        if int(m.group(2)) != pid or not began - 2 <= t <= died + 2:
            continue
        last = t
        if m.group(3).startswith("lock: "):
            locked += 1
        elif m.group(3).startswith("unlock"):
            locked = max(0, locked - 1)
    if not last:
        if not first or first > began:
            return "can't tell (its log starts later)", ""
        return "never loaded there", "-without-effect"
    ago = f"its last line there {(died - last) / 3600:.1f} h before"
    return (f"running then, {ago}", "-effect-running") if locked else \
        (f"loaded there but stopped, {ago}", "-effect-stopped")


def _crash_files(died: float) -> tuple[list[str], str]:
    """The files in the audio engine that say which effects ran there (_worth_naming), from
    Windows' own report of its crash at `died`: (names, why not). Only an admin may read
    those reports."""
    base = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft" / "Windows" / "WER"
    windows = os.environ.get("SystemRoot", r"C:\Windows").lower()
    why = "Windows kept no report"
    for folder in (base / "ReportArchive", base / "ReportQueue"):
        try:
            for report in folder.glob("AppCrash_audiodg*"):
                if not -60 <= report.stat().st_mtime - died <= 3600:
                    continue
                with open(report / "Report.wer", "rb") as f:
                    text = f.read(1 << 20).decode("utf-16", "replace")
                paths = re.findall(r"^LoadedModule\[\d+\]=(.+?)\s*$", text, re.M)
                return [p.rpartition("\\")[2] for p in paths if _worth_naming(p, windows)][:40], ""
        except OSError as e:
            why = f"can't read Windows' report ({type(e).__name__})"
    return [], why


# Windows Error Reporting's event 1001 is any report it made, not only a crash's: a
# RADAR_PRE_LEAK_64 one (Windows noting a process uses a lot of memory) about audiodg
# was counted as the audio engine crashing, on a PC where it ran fine. A crash's report
# has one of these names (BEX64 too); event 1000 (Application Error) is always a crash
_CRASH_REPORTS = ("appcrash", "bex", "moappcrash")


def _is_crash(event: dict) -> bool:
    """Whether the Application log's event 1000/1001 `event` is a process crashing."""
    if event.get("id") != 1001:
        return True
    # its text: "<bucket> | <type> | <report name> | ..." (_events leaves out empty ones)
    fields = [f.strip().lower() for f in event.get("text", "").split("|")[:4]]
    return any(f.startswith(_CRASH_REPORTS) for f in fields)


def protection_lines() -> list[str]:
    """What on this PC can stop a file loading: Smart App Control, memory integrity,
    App Control policies, virus scanners; and Windows' audio settings that bear on it."""
    lines = []
    ci = _key_values(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\CI\Policy")
    sac = {0: "off", 1: "on", 2: "evaluation"}.get(ci.get("VerifiedAndReputablePolicyState", -1),
                                                   "not set")
    lines.append(f"Smart App Control: {sac}")
    hv = _key_values(winreg.HKEY_LOCAL_MACHINE,
                     r"SYSTEM\CurrentControlSet\Control\DeviceGuard\Scenarios"
                     r"\HypervisorEnforcedCodeIntegrity")
    lines.append(f"memory integrity (HVCI): {'on' if hv.get('Enabled') else 'off'}")
    audio = _key_values(winreg.HKEY_LOCAL_MACHINE,
                        r"SOFTWARE\Microsoft\Windows\CurrentVersion\Audio")
    lines.append(f"Windows' audio settings: {_shown_all(audio)}")
    script = ("$v=Get-CimInstance -Namespace root\\SecurityCenter2 AntiVirusProduct "
              "-ErrorAction SilentlyContinue; foreach($a in $v){'antivirus: '+$a.displayName+"
              "' state '+$a.productState}; "
              "$d=Get-CimInstance -Namespace root\\Microsoft\\Windows\\DeviceGuard "
              "Win32_DeviceGuard "
              "-ErrorAction SilentlyContinue; if($d){'device guard: user policy '+"
              "$d.UsermodeCodeIntegrityPolicyEnforcementStatus+', running '+"
              "($d.SecurityServicesRunning -join ',')}")
    try:
        r = subprocess.run([systools.tool("powershell"), "-NoProfile", "-NonInteractive",
                            "-Command", script], capture_output=True, text=True,
                           errors="replace", timeout=TOOL_S, creationflags=_CREATE_NO_WINDOW)
        found = [s.strip() for s in r.stdout.splitlines() if s.strip()][:10]
        lines += found or [f"antivirus list: nothing came back (code {r.returncode})"]
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        lines.append(f"antivirus list: {type(e).__name__}")
    return lines


def _shown_all(values: dict) -> str:
    return ", ".join(f"{k}={_shown(v)}" for k, v in sorted(values.items())) or "none set"


# ----------------------------------------------------------------- did the effect load?

def _only_mic(f) -> int:
    """The ring's only_mic (micring.HEAD, offset 112): the one mic the board's sounds are
    for, as micring.mic_hash; 0 for any. The effect stands down on every other mic."""
    f.seek(112)
    raw = f.read(4)
    return struct.unpack("<I", raw)[0] if len(raw) == 4 else 0


def clean_mic(guid: str, since: int | None = None) -> tuple[int, bool] | None:
    """The mic `guid` itself, as the effect on it takes it before the board's part goes in:
    (frames so far, whether any of those after frame `since` was a real sample, not an
    exact zero). None when it can't tell: no ring file, or the board isn't on this mic
    (then another mic with the effect may be the one in the ring). Unbuffered, and never
    over the bytes a running board locks (ring_lines)."""
    from engine.mic import micring
    try:
        with open(ring_path(), "rb", buffering=0) as f:
            if _only_mic(f) != micring.mic_hash(guid):
                return None
            f.seek(56)
            frames = struct.unpack("<Q", f.read(8))[0]
            if since is None or frames == since:
                return frames, False
            f.seek(micring.HEADER + micring.CAPACITY * 4)
            mic = f.read(micring.MIC_CAPACITY * 8)
    except (OSError, struct.error):
        return None
    # (a count under `since`: a new ring file, so all of it is new)
    new = min(frames - since if frames > since else frames, micring.MIC_CAPACITY)
    end = frames % micring.MIC_CAPACITY
    late = mic[max(0, end - new) * 8:end * 8]
    if new > end:   # it went round
        late += mic[(end - new) * 8:]
    return frames, any(late)


def ring_only_for_another(guid: str) -> tuple[list[str], list[str]]:
    """Which mic the board told the effect to run on: (lines, causes). Another one than
    `guid` (Windows gave the headset a new ID, and the board still names the old one): the
    effect is loaded here, does nothing and writes no block, which looked like an effect
    that never loads."""
    from engine.mic import micring
    try:
        with open(ring_path(), "rb", buffering=0) as f:
            only = _only_mic(f)
    except OSError as e:
        return [f"  the board's sounds are for: can't tell ({type(e).__name__})"], []
    if not only:
        return ["  the board's sounds are for: any mic"], []
    if only == micring.mic_hash(guid):
        return ["  the board's sounds are for: this mic"], []
    return ["  the board's sounds are for: ANOTHER mic, so the effect stands down here"], \
        ["effect-told-another-mic"]


def runs_now(guid: str, on: Collection[str]) -> bool:
    """ring_says() that the effect runs on the mic `guid`. False when it can't tell."""
    return ring_says(guid, on) is True


def ring_says(guid: str, on: Collection[str]) -> bool | None:
    """Whether the effect runs on the mic `guid` itself, tried right now: the mic is opened
    for a moment, and the effect marks a block in the ring meanwhile (True), or sound came
    and nothing was marked (False). Only told when no other mic's effect could be the one
    marking: the board's sounds are for this mic (ring_only_for_another), or for any and
    it's the only one of `on`, the mics the effect is on. None when it can't tell. An effect
    that can't use the ring marks nothing either: it says that in Windows' event log."""
    from engine.capture import appaudio
    from engine.mic import micring

    def its_ring() -> bool:
        with open(ring_path(), "rb", buffering=0) as f:
            only = _only_mic(f)
        return only == micring.mic_hash(guid) or (not only and {*on} == {guid})
    try:
        if guid not in on or not its_ring():
            return None
        before = ring_last_tick()
        got = appaudio.mic_open_report(guid, wait=1.0)
        after = ring_last_tick()
        if None in (before, after) or not got.get("opens") or not its_ring():
            return None
        return True if after != before else False if got.get("frames") else None
    except (OSError, struct.error):
        return None


def _still_running(guid: str) -> bool:
    """The effect's log says it was started on the mic `guid` and not stopped since, by the
    audio engine that runs now. It writes nothing more then, however often the mic is
    opened: one start serves every app."""
    try:
        with open(data_dir() / APO_LOG, "rb") as f:
            f.seek(max(0, f.seek(0, os.SEEK_END) - LOG_TAIL))
            lines = f.read().decode("utf-8", "replace").lower().splitlines()
    except OSError:
        return False
    pid, mic, locked = "", "", 0   # (of the last process in the log)
    for s in lines:
        m = re.search(r"\bpid (\d+): (.*)", s)
        if not m:
            continue
        if m.group(1) != pid or "dll loaded" in s:
            pid, mic, locked = m.group(1), "", 0
        if at := re.search(r"initialize: endpoint (\S+?),", s):
            mic = at.group(1)
        elif "lock: " in s and "unlock" not in s:
            locked += mic == guid.lower()
        elif m.group(2).endswith("unlock"):
            locked = max(0, locked - 1)   # (which mic's isn't said: counted as this one's)
    return locked > 0 and int(pid) in _audiodg_pids()


def ring_lines() -> tuple[list[str], bool]:
    """What the running effect left in the ring file, which works with no log at all
    (micring's header: offset 80 its version, 72 its last block, 56 frames of clean mic):
    (lines, whether it ran on a mic in the last RING_FRESH_MS). Unbuffered and only up to
    the version: a running board locks the 4 bytes after it (RingWriter.claim), and a
    buffered read (8 KB) or one past them failed with PermissionError while it ran."""
    try:
        with open(ring_path(), "rb", buffering=0) as f:
            head = f.read(84)
    except OSError as e:
        return [f"ring file: can't read it ({type(e).__name__})"], False
    if len(head) < 84:
        return [f"ring file: only {len(head)} bytes"], False
    frames = struct.unpack_from("<Q", head, 56)[0]
    last = struct.unpack_from("<Q", head, 72)[0]
    version = struct.unpack_from("<I", head, 80)[0]
    ago = _tick() - last if last else -1
    ran = 0 <= ago < RING_FRESH_MS
    # (a tick from before the last restart is ahead of the clock, which starts at 0 at boot)
    when = ("no block yet" if not last else f"last block {ago / 1000:.1f} s ago" if ago >= 0
            else "last block before the last restart")
    return [f"ring file: effect version {version}, {frames} clean-mic frames, {when}"], ran


def ring_moving(wait_s: float = MOVE_S) -> tuple[list[str], list[str]]:
    """Whether the effect runs right now, told by its own count of clean mic (it goes up
    with every block) over two looks `wait_s` apart, with no clock of ours in it: (lines,
    causes). Five logs of one failure, a moment apart, each had a higher count, so the
    effect was running, and each still said its last block was 5.9 s old."""
    a = read_ring_head()
    time.sleep(wait_s)
    b, now = read_ring_head(), _tick()
    if a is None or b is None:
        return [], []
    frames, ticks = b[0] - a[0], b[1] - a[1]
    if not frames and not ticks:
        return [f"  {wait_s:g} s later: no new block"], []
    behind = now - b[1]
    return ([f"  {wait_s:g} s later: {frames:+} clean-mic frames, its last block's time "
             f"{ticks:+} ms, {behind} ms behind this app's clock"],
            [] if 0 <= behind < 1000 else ["effect-runs-but-reads-as-stopped"])


def _tick() -> int:
    k = ctypes.windll.kernel32
    k.GetTickCount64.restype = ctypes.c_uint64
    return k.GetTickCount64()


def _worth_naming(path: str, windows: str) -> bool:
    """A file in the audio engine that says which effects run there: anything outside
    Windows' folder (`windows`, lowercase), and in it a driver's files (the driver store) and
    the effects drivers and Windows keep in System32 (named ...APO...)."""
    low = path.lower()
    return (not low.startswith(windows) or "\\driverstore\\" in low
            or "apo" in low.rpartition("\\")[2])


def _audiodg_pids() -> list[int]:
    """The audio engine's processes now."""
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)

    class Entry(ctypes.Structure):   # PROCESSENTRY32W
        _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD),
                    ("pid", wintypes.DWORD), ("heap", ctypes.c_size_t),
                    ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                    ("parent", wintypes.DWORD), ("prio", wintypes.LONG),
                    ("flags", wintypes.DWORD), ("exe", ctypes.c_wchar * 260)]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    snap = kernel.CreateToolhelp32Snapshot(2, 0)   # TH32CS_SNAPPROCESS
    pids = []
    e = Entry()
    e.size = ctypes.sizeof(Entry)
    ok = kernel.Process32FirstW(snap, ctypes.byref(e))
    while ok:
        if e.exe.lower() == "audiodg.exe":
            pids.append(e.pid)
        ok = kernel.Process32NextW(snap, ctypes.byref(e))
    kernel.CloseHandle(snap)
    return pids


def audio_engines() -> list[int]:
    """The processes of Windows' audio engine (audiodg.exe), [] if it can't tell."""
    try:
        return _audiodg_pids()
    except Exception:  # noqa: BLE001
        return []


def _audiodg_files() -> tuple[list[str] | None, str]:
    """The files loaded in the audio engine now, drivers' included but not Windows' own
    (_worth_naming): (paths, why not). Needs admin; audiodg may also not be running with no
    stream open."""
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.OpenProcess.restype = wintypes.HANDLE
    pids = _audiodg_pids()
    if not pids:
        return None, "audiodg isn't running"
    psapi.EnumProcessModulesEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                           ctypes.POINTER(wintypes.DWORD), wintypes.DWORD]
    psapi.GetModuleFileNameExW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.LPWSTR,
                                           wintypes.DWORD]
    found: list[str] = []
    windows = os.environ.get("SystemRoot", r"C:\Windows").lower()
    for pid in pids:
        h = kernel.OpenProcess(0x0410, False, pid)   # query information, read memory
        if not h:
            return None, f"can't look inside it (error {ctypes.get_last_error()})"
        try:
            mods = (ctypes.c_void_p * 1024)()
            need = wintypes.DWORD()
            if not psapi.EnumProcessModulesEx(h, mods, ctypes.sizeof(mods), ctypes.byref(need), 3):
                return None, f"can't list its files (error {ctypes.get_last_error()})"
            buf = ctypes.create_unicode_buffer(520)
            for i in range(min(need.value // ctypes.sizeof(ctypes.c_void_p), 1024)):
                if psapi.GetModuleFileNameExW(h, mods[i], buf, 520) \
                        and _worth_naming(buf.value, windows):
                    found.append(buf.value)
        finally:
            kernel.CloseHandle(h)
    return found, ""


def read_ring_head(path: Path | None = None) -> tuple[int, int, int] | None:
    """Read `(clean_mic_frames, last_block_tick, effect_version)` from `path` (default
    `ring_path()`), or None if missing, truncated or wrong magic. Unbuffered read up to
    byte 84 only: a running board locks bytes past the header version."""
    try:
        with open(path or ring_path(), "rb", buffering=0) as f:
            head = f.read(84)
    except OSError:
        return None
    if len(head) < 84:
        return None
    magic, = struct.unpack_from("<I", head, 0)
    if magic != MAGIC:
        return None
    frames, = struct.unpack_from("<Q", head, 56)
    last, = struct.unpack_from("<Q", head, 72)
    version, = struct.unpack_from("<I", head, 80)
    return int(frames), int(last), int(version)


def ring_last_tick() -> int | None:
    """The effect's last-block tick in ring_path() (0 if valid with no block yet, None if
    unreadable or invalid)."""
    head = read_ring_head()
    return None if head is None else head[1]


def _ran_since(since: float, tick_before: int | None) -> bool:
    """Whether the effect wrote its log or advanced its ring tick after the check began.
    Without a readable ring before the check, falls back to _heard_from_effect(since)."""
    if tick_before is None:
        return _heard_from_effect(since)
    if _wrote_log(since):
        return True
    tick_now = ring_last_tick()
    return tick_now is not None and tick_now != tick_before


def mic_check_lines(guid: str, ours: bool = True) -> tuple[list[str], list[str]]:
    """Open the mic as an app does and say what Windows answered, with what the audio engine
    has loaded while it's open: (lines, causes). `ours`: the effect is in the mic's
    settings (so it should load when the mic opens)."""
    from engine.capture import appaudio
    seen: dict = {}

    def during():
        seen["files"], seen["why"] = _audiodg_files()

    began = time.time()
    tick_before = ring_last_tick()
    got = appaudio.mic_open_report(guid, during)
    tick_after = ring_last_tick()
    lines, causes = [f"mic check on {guid}: {_said(got)}"], []
    if got.get("hr") == 0x8889000A:
        causes.append("mic-held-exclusively")
    elif got.get("hr") in LOAD_FAILED:
        causes.append("effect-failed-to-load")
    elif got.get("opens") is False:
        causes.append("mic-wont-open")
        if got.get("hr") == 0x80070005:
            lines.append(f"  {_tried(access_line)[0]}")
    elif got.get("opens") is None:
        causes.append("mic-not-active")
    if "files" not in seen:   # (it never got as far as started)
        during()
    if got.get("opens") and "frames" in got:   # which part is dead: the mic, or the effect
        ran = "can't tell" if None in (tick_before, tick_after) else \
            "yes" if tick_after != tick_before else "NO"
        lines.append(f"  sound that came: {got['frames']} frames, the effect ran on it: {ran}")
        if not got["frames"]:
            causes.append("mic-gives-no-sound")
        elif ours and ran == "NO" and _still_running(guid):
            causes.append("effect-not-run-on-sound")
    files = seen.get("files")
    if files is None:
        lines.append(f"  audio engine's files: {seen.get('why') or 'not looked at'}")
        if ours and got.get("opens") and _still_running(guid):
            lines.append("  the effect's log: started on this mic and not stopped since")
        elif ours and got.get("opens") and not _ran_since(began, tick_before):
            # (no rights to look inside the audio engine) the mic opened, and the effect
            # wrote nothing and ran on nothing: the engine didn't load it, as the look as
            # SYSTEM says
            lines.append("  the effect wrote nothing while the mic was open: not loaded")
            causes.append("engine-did-not-load-effect")
    else:
        loaded = any(DLL_MARK in Path(f).name.lower() for f in files)
        lines.append(f"  audio engine has the effect loaded: {'yes' if loaded else 'NO'}")
        lines.append(f"  its other files: {', '.join(Path(f).name for f in files) or 'none'}")
        if not loaded and got.get("opens"):
            causes.append("engine-did-not-load-effect")
    return lines, causes


MIC_ACCESS = (r"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager"
              r"\ConsentStore\microphone")


def access_line() -> str:
    """Windows' microphone access settings and how long ago each was changed: with one off,
    or a policy against it, every app's try to open a mic is refused (0x80070005)."""
    said = []
    for whose, root, path in (
            ("this PC", winreg.HKEY_LOCAL_MACHINE, MIC_ACCESS),
            ("this account", winreg.HKEY_CURRENT_USER, MIC_ACCESS),
            ("desktop apps", winreg.HKEY_CURRENT_USER, MIC_ACCESS + r"\NonPackaged")):
        v = _key_values(root, path)
        when = v.get("LastSetTime")
        said.append(f"{whose} {v.get('Value', '?')}" + (
            f" (set {time.time() - _unix(when):.0f} s ago)" if isinstance(when, int) else ""))
    policy = _key_values(winreg.HKEY_LOCAL_MACHINE,
                         r"SOFTWARE\Policies\Microsoft\Windows\AppPrivacy")
    return ("Windows' microphone access: " + ", ".join(said)
            + f", policy {policy.get('LetAppsAccessMicrophone', 'none')}")


def _said(got: dict) -> str:
    if got.get("opens") is None:
        return f"not active ({got.get('why', 'unplugged, off, or the look failed')})"
    fmt = got.get("format", "?")
    if got.get("opens"):
        return f"opens, format {fmt}"
    hr = got.get("hr", 0)
    return (f"REFUSED at {got.get('call', '?')}: 0x{hr:08X} {HRESULTS.get(hr, '')}".rstrip()
            + f", format {fmt}")


@_quiet((["the audio services: can't tell"], []))
def service_lines() -> tuple[list[str], list[str]]:
    from engine.mic import micadmin
    states = micadmin._service_states()
    causes = ["audio-service-down"] if states and any(s != "Running" for s in states.values()) \
        else []
    # (Windows' service manager refused: which error, a locked-down PC or one shutting down)
    said = states if states is not None else f"can't ask (error {ctypes.get_last_error()})"
    return [f"audio services: {said}"], causes


# ---------------------------------------------------------------------- the whole picture

def _tried(fn: Callable, *args) -> tuple[list[str], list[str]]:
    """(lines, causes) of one look; a look that failed is a line too, and the rest go on."""
    try:
        got = fn(*args)
    except Exception as e:  # noqa: BLE001 - only a log
        return [f"{fn.__name__} failed: {type(e).__name__}: {e}"], []
    return got if isinstance(got, tuple) else (got, [])


# what a step that took the effect off a mic it shut (MIC_SHUT_UNDONE) leaves behind on
# purpose: none of them is why it failed
_UNDONE = ("effect-not-registered", "settings-lost", "engine-did-not-load-effect")


def findings(guids: Sequence[str], code: int | None = None) -> list[str]:
    """Everything that can be found out about why the effect doesn't start on `guids`, the
    verdict (fixed words for what was found) first. `code`: the step's exit code, if one
    ran."""
    body, causes = [], []
    for fn, args in ((dll_lines, ()), (log_lines, ()), (effect_said, ()), (ring_lines_causes, ()),
                     (service_lines, ()), (event_lines, ()), (protection_lines, ())):
        lines, found = _tried(fn, *args)
        body += lines
        causes += found
    for g in guids:
        body += _tried(device_lines, g)[0]
        values = fx_dump(g)
        body += [f"  {x}" for x in fx_lines(values)]
        if enhancements_off(values):
            causes.append("enhancements-off")
        if _voice_clarity_on(g):   # (Windows then runs none of the mic's own effects)
            causes.append("voice-clarity-on")
        elif _clarity_kept(g):   # (chosen off, and Windows runs it all the same)
            causes.append("voice-clarity-kept")
        if not ours_in(values) and not _run_by_eapo(g):
            causes.append("settings-lost")
            if any("equalizerapo" in _effect_name(c).lower().replace(" ", "")
                   for v in values.values()
                   for c in re.findall(r"\{[0-9a-fA-F-]{36}\}", v)):
                causes.append("equalizer-apo-on-mic")   # its Configurator rewrites the slots
        if _modes_gone(g):   # (ours is in the slot, and Windows has no streams to run it on)
            causes.append("stream-list-gone")
        if _changed_by_restart(g, values):
            causes.append("settings-rewritten")
        lines, found = _tried(mic_check_lines, g, ours_in(values) or _run_by_eapo(g))
        body += lines
        causes += found
        lines, found = _tried(ring_only_for_another, g)
        body += lines
        if len(guids) == 1:   # (of several, all but one are meant to stand down)
            causes += found
    if code == MIC_SHUT_UNDONE:
        causes = ["mic-wont-open-with-effect", *(c for c in causes if c not in _UNDONE)]
    causes = list(dict.fromkeys(causes)) or ["nothing-found"]
    return ["=== why", f"verdict: {' '.join(causes)}", *body]


def _voice_clarity_on(guid: str) -> bool:
    from engine.mic import micstate
    return micstate.voice_clarity_on(guid)


def _modes_gone(guid: str) -> bool:
    from engine.mic import micstate
    return micstate.modes_gone(guid)


def _clarity_kept(guid: str) -> bool:
    from engine.mic import micstate
    return micstate.clarity_kept(guid)


def _run_by_eapo(guid: str) -> bool:
    from engine.mic import micstate
    try:
        return bool(micstate.eapo_runs_us(guid))
    except Exception:  # noqa: BLE001 - a look
        return False


def _changed_by_restart(guid: str, now: dict) -> bool:
    """The mic's settings differ from what the step wrote: a driver or Windows rewrote them
    across the audio restart (only stages this step noted, the last write first)."""
    written = _stages.get("after the write", {}).get(guid)
    if written is None or _moved_slot():
        return False
    return any(written.get(k) != now.get(k) for k in written.keys() | now.keys()
               if _about_effects(k))


def _moved_slot() -> bool:
    """The step itself moved the effect to the stream slot, or left the others out of its
    list, after that stage."""
    return "moved to the stream slot" in _stages or ALONE in _stages


def ring_lines_causes() -> tuple[list[str], list[str]]:
    lines, ran = ring_lines()
    try:
        logged = time.time() - (data_dir() / APO_LOG).stat().st_mtime < RING_FRESH_MS / 1000
    except OSError:
        logged = False
    causes = ["effect-ran-but-logged-nothing"] if ran and not logged else []
    more, moving = _tried(ring_moving)
    return lines + more, moving + causes


def snapshot(guid: str | None) -> list[str]:
    """What anyone can look at, for a failure with no admin step behind it (or on top of
    one): the file, the log, the mic's settings and Windows' logs a user may read."""
    out = ["=== now, as the signed-in user", *_tried(_about_this_pc)[0]]
    out += findings([guid] if guid else [])
    return out
