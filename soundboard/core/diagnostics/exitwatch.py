"""Why the last run ended without closing itself.

usage.py only learns *that* a run never reached a clean quit (`running.txt` left
behind). This keeps a small black box while the app runs, so the next start can say
why, in the usage count (`unclean-exit/<version>/<why>`) and in a report saved beside
the crash reports:

- `last-run.json`: when this run started, a heartbeat every HEARTBEAT_S, whether the
  window was frozen at that moment, whether a quit had started, how much memory Windows
  had left for the app (Qt crashes when there's none), and the run's random ID for the
  usage count (gone with the file at a clean quit or the next start).
- `native-crash.txt`: Python's faulthandler writes the crashing thread's stack here if
  the process dies in native code (an access violation in Qt, PortAudio, a DLL) -- the
  kind of crash that never reaches applog's Python hooks. Emptied at a clean quit.
- `qt-fatal.txt`: Qt's last words when it ends the app itself (a `qFatal`, such as a
  QThread freed while it still runs). On Windows Qt then calls `__fastfail`, which
  Windows logs as `fast-fail` in Qt6Core.dll and faulthandler never sees, and the log
  line about it is still in the log writer's queue. Written straight to disk by
  applog's Qt message handler (`note_qt_fatal`); gone at a clean quit or the next start.
- `python-fatal.txt`: Python's last words when it ends the app itself (a "Fatal Python
  error"). It switches faulthandler off first, writes them to an error stream a windowed
  app doesn't have and aborts, with nothing in Windows' log: `_c_stderr` gives it one.
- Windows' own Application log: an "Application Error" (the exception code and the
  DLL it happened in) or "Application Hang" (Windows closed it as Not Responding)
  for this run's process ID. Read with wevtutil, on this PC only.

The kinds, most certain first: `native-crash`, `windows-error`, `not-responding`,
`while-closing` (a quit started but never finished), `frozen` (the window was stuck
at the last heartbeat: probably ended in Task Manager), `pc-restarted` (the PC
started again since the last heartbeat, or the user signed in again: a power cut, a
forced restart, a blue screen, a sign-out or a shutdown that came before the app could
be asked to close), `ended` (none of those). `ended` isn't proof of Task Manager, so it
goes with what is known: how it was opened and by what (`opened`, `opened_by`:
openedby.py) and how soon after signing in, how soon it was opened again and by what;
`crash_log`, whether Windows would have logged a crash (`crash_log`);
`exited`, Python ended by itself without a quit; `box`, last-run.json was gone. A power cut
does that to it (its last write comes back as zeros), so then the files' own times say
whether the PC started again since.

Two of them aren't the app's problem and are neither counted nor reported (NOT_PROBLEMS):
`windows-closed` (Windows logging off / restarting, or an installer, asked the app to
close and then ended it before its quit finished, with or without logging that as an
Application Hang) and `pc-restarted`.
"""
from __future__ import annotations

import atexit
import ctypes
import faulthandler
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from soundboard import __version__
from soundboard.core.diagnostics import openedby
from soundboard.core.reports import usageevents, usagetrace
from soundboard.core.reports.usagetrace import SOURCE_FILE, SOURCE_PATH
from soundboard.win import systools

log = logging.getLogger(__name__)

STATE = "last-run.json"
NATIVE = "native-crash.txt"
QT_FATAL = "qt-fatal.txt"
QT_FATAL_MAX = 4000     # characters of it kept
PY_FATAL = "python-fatal.txt"
TOLD = "last-told.txt"   # the ID of the last run check_last explained
PY_FATAL_MAX = 64_000   # other libraries print there too: started afresh past this
HEARTBEAT_S = 30.0
QUITTING_BEAT_S = 1.0   # faster check-in while shutting down, to capture a hung step
SAVE_TRIES, SAVE_AGAIN_S = 25, 0.02   # _save: a virus scan has the file open for a moment
SLOW_STEP_S = 0.3       # a quit's step that took this long is kept with its time...
SLOW_STEPS_MAX = 5      # ...the slowest this many
FROZEN_S = 5.0          # the window stuck this long at a heartbeat counts as frozen
EVENTS_MAX_AGE_MS = 14 * 24 * 3600 * 1000
WEVTUTIL_TIMEOUT_S = 30   # (never waited for on the UI thread)
CRASH_SEEN_S = 90.0     # Windows writes a crash this long after the last heartbeat, at most
OTHERS_EVERY = 10       # heartbeats between two counts of other programs' files
PC_EVENTS = 200         # of other programs' crashes, and of the PC's own errors, counted
# Windows' WHEA-Logger errors that name the processor (18 to 21) or the memory (the others);
# the rest are a PCIe device's (17: common on PCs that are fine) or no error at all
HW_ERRORS = (18, 19, 20, 21, 22, 23, 46, 47, 48, 49)
LOOK_AGAIN_S = 5        # Windows can log a crash a second or two after the app is gone...
JUST_NOW_S = 90         # ...so a run last seen this recently is looked up twice
LOG_LINES = 40          # of the last run's log, in the report
# Off: all_threads=True walks every other thread's frames with those threads still
# running. Windows' harmless 0x8001010d (a window message during a COM call, as when a
# screen reader or UI Automation tool reads the window) sets faulthandler off on the UI
# thread with Python's lock released, and a frame freed mid-walk is an access violation
# in python313.dll: a code Windows would have handled ended the app.
ALL_THREADS = False

_KINDS = ("native-crash", "windows-error", "not-responding", "windows-closed",
          "while-closing", "frozen", "pc-restarted", "ended")
NOT_PROBLEMS = {"windows-closed", "pc-restarted"}
# Windows exception codes worth a name; anything else is sent as its hex code
_CODES = {0xC0000005: "access-violation", 0xC0000409: "fast-fail",
          0xC00000FD: "stack-overflow", 0xC0000374: "heap-corruption",
          0x80000003: "breakpoint", 0xC000001D: "illegal-instruction",
          0xC0000094: "divide-by-zero", 0xE06D7363: "cpp-exception",
          0xC0000420: "assertion", 0x40000015: "abort"}
# Codes COM and RPC raise to tell a caller "not now / not here" and catch themselves.
# faulthandler still writes stacks for them (0x8001010d came from a Qt window message
# while a COM call was in flight), but they never end the app. Any call to another program
# or thread that fails is raised once inside COM, which catches it and hands the caller
# the same code as the call's answer; on COM's own threads there is no Python stack.
_HARMLESS = {0x8001010D,   # RPC_E_CANTCALLOUT_ININPUTSYNCCALL
             0x8001010E,   # RPC_E_WRONG_THREAD
             0x800706BA,   # RPC_S_SERVER_UNAVAILABLE
             0x800706BE,   # RPC_S_CALL_FAILED
             0x80010108,   # RPC_E_DISCONNECTED: the other side let go of the object
             0x80010012,   # RPC_E_SERVER_DIED_DNE: ...or was gone before the call ran
             0x80010002,   # RPC_E_CALL_CANCELED
             0x80040155}   # REGDB_E_IIDNOTREG: an interface Windows can't pass on
# Not tied to a line's start: a dump cut off by a crash has the next one mid-line
# ("  File Windows fatal exception: access violation")
_FAULT = re.compile(r"(?:Windows )?[Ff]atal (?:exception|Python error): ([^\n]+)")
_FAULT_CODE = re.compile(r"Windows fatal exception: code (0x[0-9a-f]+)", re.I)
_FAULT_OTHER = re.compile(r"Fatal Python error|Windows fatal exception: (?!code )")
# The crashing thread's stack, newest first: "Stack" with all_threads off, "Current
# thread" with it on (a dump an older version left behind, and fatal Python errors)
_CRASHED_STACK = re.compile(r"^(?:Current thread|Stack)[^\n]*\n((?:[ \t]+[^\n]*\n?)*)", re.M)
# a line of one: `  File "threading.py", line 359 in wait`
_DUMP_FRAME = re.compile(r'^[ \t]+File "([^"\n]*)", line (\d+) in ([^\n]+?)[ \t]*$', re.M)
_DLL = re.compile(r"^[A-Za-z0-9_.\-]{1,40}\.(?:dll|exe|pyd)$", re.I)
# Windows writes it as 16 hex digits with no 0x (`0000000000157469`)
_OFFSET = re.compile(r"^(?:0x)?[0-9a-f]{1,16}$", re.I)
_STUCK_WHERE = re.compile("^" + SOURCE_PATH + r":\d{1,6}$")
_STUCK_FRAME = re.compile("^" + SOURCE_PATH + r":\d{1,6}:[\w<>]{1,60}$")   # ...and its function
# What Windows says the window hung on (an Application Hang's HangType), as we count it
_HANG_TYPES = {"unknown", "cross-thread", "cross-process", "quiesce",
               "top-level-window-is-idle"}
_QUIT_STEP = re.compile(r"^[A-Za-z0-9_.\-]{1,40}$")


# -- while running ----------------------------------------------------------------

_early_native = None   # the file faulthandler writes to before ExitWatch takes over
_stderr_ours = False   # the C library's error stream is python-fatal.txt


def _c_stderr(path: Path | str) -> None:
    """Send the C library's error stream, where Python's own fatal errors go, to `path`.
    Only when there is none (a windowed app): a console or a pipe keeps it."""
    global _stderr_ours
    if sys.platform != "win32":
        return
    try:
        crt = ctypes.CDLL("ucrtbase")
        crt.__acrt_iob_func.restype = ctypes.c_void_p
        crt._fileno.argtypes = (ctypes.c_void_p,)
        crt._wfreopen.argtypes = (ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_void_p)
        crt._wfreopen.restype = ctypes.c_void_p
        err = crt.__acrt_iob_func(2)
        if _stderr_ours or crt._fileno(err) < 0:   # N: no program the app starts gets it
            _stderr_ours = bool(crt._wfreopen(str(path), "wN", err))
    except (OSError, AttributeError):
        log.debug("no error stream for Python's fatal errors", exc_info=True)


def arm_early(app_dir: Path) -> None:
    """Arm faulthandler before the window is built (app.py, right after applog.setup),
    so a native crash while Qt and the sound library load -- before ExitWatch exists --
    is written to native-crash.txt for the next start to read. `read_last` must run
    first: this opens the file afresh. ExitWatch re-arms with its own handle at start()."""
    global _early_native
    _c_stderr(Path(app_dir) / PY_FATAL)
    try:
        _early_native = open(Path(app_dir) / NATIVE, "w", encoding="utf-8")
        faulthandler.enable(_early_native, all_threads=ALL_THREADS)
    except (OSError, RuntimeError, ValueError):
        log.debug("faulthandler not on (early)", exc_info=True)


def _disarm_early() -> None:
    global _early_native
    if _early_native is not None:
        try:
            _early_native.close()
        except OSError:
            pass
        _early_native = None


class ExitWatch:
    """The black box for this run. `ui_stuck()` says how many seconds the window has
    been stuck (hangwatch), read on the heartbeat thread."""

    def __init__(self, app_dir: Path, ui_stuck=lambda: 0.0):
        self.dir = Path(app_dir)
        self.ui_stuck = ui_stuck
        from soundboard.core.reports.usageevents import RUN
        # `run`: so a report this run saves but never gets to count (ended while frozen)
        # is counted by the next start as this run's (usagereports.set_last_run)
        self.state = {"version": __version__, "pid": os.getpid(), "started": time.time(),
                      "alive": time.time(), "stuck_s": 0.0, "quitting": False, "run": RUN,
                      "opened": openedby.how(sys.argv), "opened_by": openedby.by()}
        self._stop = threading.Event()
        self._wake = threading.Event()
        # the UI thread, the heartbeat and hangwatch's thread all write it: one at a
        # time, or two on the one .tmp file lose each other's write
        self._writing = threading.Lock()
        self._done = False
        self._quit_step = ""
        self._beats = 0   # (_note_others)
        self._step_at = 0.0   # when it began (time.monotonic)
        self._slow: dict[str, float] = {}   # the quit's slow steps so far -> seconds
        self._native = None
        self._arm()
        try:   # read_last has taken it: this run starts with none
            (self.dir / QT_FATAL).unlink(missing_ok=True)
        except OSError:
            pass
        self._write()
        threading.Thread(target=self._beat, daemon=True, name="exitwatch").start()

    def _arm(self):
        """A fresh, empty native-crash.txt for faulthandler to write into."""
        old, self._native = self._native, None
        try:
            self._native = open(self.dir / NATIVE, "w", encoding="utf-8")
            faulthandler.enable(self._native, all_threads=ALL_THREADS)
        except (OSError, RuntimeError, ValueError):
            log.debug("faulthandler not on", exc_info=True)
        _disarm_early()   # arm_early's handle is replaced by the one above
        if old is not None:
            try:
                old.close()
            except OSError:
                pass

    def _survived(self):
        """Windows tells faulthandler about a native error before anyone gets to catch
        it, so a caught one (ctypes turns a bad read into an OSError) writes stacks
        too. Still running at a heartbeat: it was survived. Log it, start afresh."""
        try:
            if _stderr_ours and (self.dir / PY_FATAL).stat().st_size > PY_FATAL_MAX:
                _c_stderr(self.dir / PY_FATAL)
        except OSError:
            pass
        with self._writing:   # stopped() closes the file: not while it's read here
            if self._done or self._native is None:
                return
            try:
                if os.fstat(self._native.fileno()).st_size == 0:
                    return
                text = (self.dir / NATIVE).read_text(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                return
            self._arm()
        if only_harmless(text):   # Windows' own, handled by Windows: not worth a warning
            log.debug("a harmless Windows error code was caught: %s",
                      ", ".join(_FAULT_CODE.findall(text)))
        else:
            from soundboard.core.diagnostics import applog
            log.warning("a native error was caught and survived:\n%s",
                        applog.scrub(text[:4000].strip()), extra=caught_attrs(text))

    def _save(self):
        """_write on the heartbeat thread, tried again while something else has the file
        open: Windows won't replace it then, and the app may not live to the next check-in."""
        for _ in range(SAVE_TRIES):
            if self._write() or self._stop.wait(SAVE_AGAIN_S):
                return

    def _write(self) -> bool:
        """The state saved now (False: it couldn't be)."""
        with self._writing:
            if self._done:   # the quit finished (stopped): a late note mustn't bring it back
                return True
            try:
                tmp = self.dir / (STATE + ".tmp")
                tmp.write_text(json.dumps(self.state), encoding="utf-8")
                os.replace(tmp, self.dir / STATE)
            except OSError:
                return False
        return True

    def _note_memory(self):
        """What `memory_now` says and the least memory Windows had this run, for the next
        write (the heartbeat thread)."""
        now = memory_now()
        if "left" in now:
            now["low"] = min(now["left"], self.state.get("memory", {}).get("low", now["left"]))
        if now:
            self.state["memory"] = now

    def _note_others(self):
        """How many files of other programs are inside the app, for the next write (the
        heartbeat thread): at the start, at the first heartbeat (an overlay comes in with
        the window) and every OTHERS_EVERY after. It takes 20 ms, so not at each."""
        self._beats += 1
        if (self._beats != 2 and self._beats % OTHERS_EVERY != 1) or self.state.get("quitting"):
            return
        from soundboard.core.diagnostics import nativewhere
        if (others := nativewhere.others(self.dir)) is not None:
            self.state["other_dlls"] = others

    def _beat(self):
        self._note_memory()   # (a crash before the first heartbeat: with the next write)
        self._note_others()
        while not self._stop.is_set():
            interval = QUITTING_BEAT_S if self.state.get("quitting") else HEARTBEAT_S
            woke = self._wake.wait(interval)
            self._wake.clear()
            if self._stop.is_set():
                break
            if woke:   # a new quit step: saved now (End task stops the app in ~0.4 s)
                if self.state.get("quitting") and self._quit_step:
                    self._note_step()
                    self.state["alive"] = time.time()   # (the wait began again: checked in)
                    self._save()
                continue
            try:
                self.state["stuck_s"] = round(float(self.ui_stuck()), 1)
            except Exception:  # noqa: BLE001 - the black box must never take the app down
                pass
            if self._quit_step:
                self._note_step()
            if screens := screen_status():
                self.state["screens"] = screens
            self._note_memory()
            self._note_others()
            self._survived()
            self.state["alive"] = time.time()
            self._save()

    def _note_step(self):
        """The quit's step, how long it has run and the slow ones before it, for the
        next write (the heartbeat thread)."""
        self.state["quit_step"] = self._quit_step
        self.state["quit_step_s"] = round(time.monotonic() - self._step_at, 1)
        if slow := self._slow:   # (quitting_step makes a new dict: never changed here)
            self.state["quit_slow"] = slow

    def reading_table(self, size: int):
        """One of Discord's tables (discordcfg) is about to be decoded: PCs crashed in
        there. Counted, with the biggest one's size; a new biggest is saved at once (the
        crash may come before the next heartbeat), which few tables are."""
        was = self.state.get("discord", {})
        kb = size >> 10
        self.state["discord"] = {**was, "tables": was.get("tables", 0) + 1,
                                 "kb": max(kb, was.get("kb", 0))}
        if kb > was.get("kb", -1):
            self._write()

    def bad_table(self):
        """That table couldn't be decoded."""
        was = self.state.get("discord", {})
        self.state["discord"] = {**was, "bad": was.get("bad", 0) + 1}

    def quitting(self):
        """A real quit has started (MainWindow.shutdown)."""
        self.state["quitting"] = True
        self.state["alive"] = self.state["quit_at"] = time.time()
        self._write()
        self._wake.set()

    def quitting_step(self, name: str):
        """Record the shutdown step currently running in memory (no UI-thread disk I/O)
        and wake the heartbeat thread to save it: Task Manager's End task stops the app
        about half a second after it asks, before the next check-in (QUITTING_BEAT_S)."""
        if _QUIT_STEP.fullmatch(name):
            now = time.monotonic()
            took = round(now - self._step_at, 1)
            if self._quit_step and took >= SLOW_STEP_S:
                slow = {**self._slow, self._quit_step: took}
                self._slow = dict(sorted(slow.items(), key=lambda x: -x[1])[:SLOW_STEPS_MAX])
            self._quit_step, self._step_at = name, now
            if self.state.get("quitting"):
                self._wake.set()

    def note_stuck(self, where: str, stuck_s: float, stack: Sequence[str] = ()):
        """Called from hangwatch's background thread when the UI thread freezes, so a
        Not Responding kill before the next 30 s heartbeat still records where it hung
        (`stack`: our own frames that led there, outermost first)."""
        self.state["stuck_s"] = round(float(stuck_s), 1)
        if _STUCK_WHERE.fullmatch(where):
            self.state["stuck_where"] = where
            self.state["stuck_stack"] = list(stack)[-usageevents.MAX_STACK:]
        self.state["alive"] = time.time()
        self._write()

    def note_unstuck(self):
        """Called from hangwatch's background thread once the UI thread responds again."""
        self.state.pop("stuck_stack", None)
        changed = self.state.pop("stuck_where", None) is not None or self.state.get("stuck_s", 0.0)
        self.state["stuck_s"] = 0.0
        if changed:
            self.state["alive"] = time.time()
            self._write()

    def task_manager(self):
        """Task Manager's End task asked the app to close: Windows logs an app still
        there a moment later as hung (an Application Hang) and ends it."""
        self.state["task_manager"] = True
        self._write()

    def exited(self):
        """Python is ending with no quit (atexit): nothing outside ended the app."""
        self.state["exited"] = True
        self._write()

    def closed_by_windows(self):
        """Windows (log-off, restart) or an installer asked the app to close: it may
        end the app before the quit finishes, and that's not a crash."""
        self.state["closed_by_windows"] = True
        self.state["alive"] = time.time()
        self._write()

    def staying(self):
        """closed_by_windows taken back: the installer didn't start after all."""
        self.state.pop("closed_by_windows", None)
        self.state["alive"] = time.time()
        self._write()

    def stopped(self):
        """The quit finished: nothing to explain next time."""
        self._stop.set()
        self._wake.set()
        with self._writing:
            self._done = True
            try:
                faulthandler.disable()
            except RuntimeError:
                pass
            if self._native is not None:
                try:
                    self._native.close()
                except OSError:
                    pass
                self._native = None
            if _stderr_ours:   # (an open file can't be deleted)
                _c_stderr("NUL")
            for name in (NATIVE, QT_FATAL, PY_FATAL, STATE, TOLD):
                try:
                    (self.dir / name).unlink(missing_ok=True)
                except OSError:
                    if name == STATE:   # (still held: TOLD says whose it is)
                        break


_current: list[ExitWatch] = []


def start(app_dir: Path, ui_stuck=lambda: 0.0) -> ExitWatch:
    """Start this run's black box (after read_last)."""
    w = ExitWatch(app_dir, ui_stuck)
    _current[:] = [w]
    atexit.unregister(_exited)
    atexit.register(_exited)   # (stopped() empties _current: nothing to say after a quit)
    return w


def _exited():
    for w in _current:
        w.exited()


def reading_table(size: int):
    for w in _current:
        w.reading_table(size)


def bad_table():
    for w in _current:
        w.bad_table()


def quitting():
    for w in _current:
        w.quitting()


def quitting_step(name: str):
    for w in _current:
        w.quitting_step(name)


def note_stuck(where: str, stuck_s: float, stack: Sequence[str] = ()):
    for w in _current:
        w.note_stuck(where, stuck_s, stack)


def note_unstuck():
    for w in _current:
        w.note_unstuck()


def task_manager():
    for w in _current:
        w.task_manager()


def closed_by_windows():
    for w in _current:
        w.closed_by_windows()


def staying():
    for w in _current:
        w.staying()


def stopped():
    for w in _current:
        w.stopped()
    _current.clear()
    _disarm_early()   # arm_early ran but ExitWatch never started (an early exit)


# the built app names its files from the bundle's root (`soundboard\core\app.py`), with
# no folder in front: the separator before `soundboard` is optional
_OWN_FILE = re.compile(r"(?:^|[\\/])(" + SOURCE_FILE + r")$")
_NATIVE_FRAME = re.compile(r'File "(?:[^"]*[\\/])?(' + SOURCE_FILE + r')", line (\d+)')
_HANDLER_FILES = ("soundboard/core/diagnostics/applog.py",
                  "soundboard/core/diagnostics/exitwatch.py")


def _own_frames() -> list[str]:
    """This thread's frames in our own code, outermost first (`soundboard/x.py:12:f`),
    without the message handler's own (applog, this file)."""
    import traceback
    return [f for f in own_frames(traceback.extract_stack())
            if f.split(":", 1)[0] not in _HANDLER_FILES]


def own_frames(stack) -> list[str]:
    """The frames in our own code of `stack` (a StackSummary), in its order, as
    `soundboard/x.py:12:play`."""
    out = []
    for fr in stack:
        if m := _OWN_FILE.search(fr.filename or ""):
            out.append(f"{m.group(1).replace(chr(92), '/')}:{fr.lineno}:{fr.name}")
    return out


def memory_now() -> dict:
    """What Windows still has for the app and what the app itself uses, in MB (`left`,
    `app`), and its open GDI and USER objects (`gdi`, `user`: Windows gives a program
    10,000 of each). Without one of these Qt can't draw a window and ends the app. What
    can't be told is left out. Any thread."""
    out = {}
    try:
        from soundboard.core.diagnostics import hangwatch, procdetail
        if (left := hangwatch.memory_left()) is not None:
            out["left"] = left >> 20
        if (own := hangwatch.own_memory()) is not None:
            out["app"] = own.private >> 20
        if (objects := procdetail.gui_objects()) is not None:
            out["gdi"], out["user"] = objects
    except Exception:  # noqa: BLE001 - the black box must never take the app down
        pass
    return out


def note_qt_fatal(app_dir: Path, msg: str, category: str = "") -> None:
    """Qt is about to end the app (QtFatalMsg reached applog's handler): keep what it
    said, on which thread and from which of our lines, for the next start. Written and
    closed here, before Qt aborts: the log writer's thread never gets to it."""
    try:
        frames = _own_frames()
    except Exception:  # noqa: BLE001 - the message matters more than the frames
        frames = []
    thread = threading.current_thread().name
    lines = [f"message: {' '.join(str(msg).split())}", f"category: {category or '?'}",
             f"thread: {thread}"]
    if screens := screen_status():   # as they were the moment Qt gave up
        lines.append(f"screens: {json.dumps(screens)}")
    if memory := memory_now():   # (the last heartbeat's can be 30 s old)
        lines.append(f"memory: {json.dumps(memory)}")
    lines += [f"frame: {f}" for f in frames[-12:]]
    try:
        with open(Path(app_dir) / QT_FATAL, "w", encoding="utf-8") as f:
            f.write("\n".join(lines)[:QT_FATAL_MAX] + "\n")
    except OSError:
        pass


def read_qt_fatal(text: str) -> dict:
    """qt-fatal.txt read back: {"message", "category", "thread", "frames"}, and
    "screens" and "memory" when it says ({} for none)."""
    out: dict = {}
    frames = []
    for line in text.splitlines():
        key, _, val = line.partition(": ")
        if key == "frame":
            frames.append(val.strip())
        elif key in ("screens", "memory") and key not in out:
            try:
                said = json.loads(val)
            except ValueError:
                continue
            if isinstance(said, dict):
                out[key] = said
        elif key in ("message", "category", "thread") and key not in out:
            out[key] = val.strip()
    if out or frames:
        out["frames"] = frames
    return out


def qt_fatal_key(msg: str) -> str:
    """What Qt said, safe to count: its fixed words only, as `qthread-destroyed-while-
    thread-is-still-running`. Quoted parts (object and thread names), paths, numbers and
    anything else that could be the user's are dropped."""
    text = re.sub(r"'[^']*'|\"[^\"]*\"|\([^)]*\)", " ", msg or "")
    words = [w for w in re.split(r"[\s:,;.!?=]+", text.lower())
             if re.fullmatch(r"[a-z][a-z_-]{0,30}", w)]
    return "-".join(words)[:60].strip("-")


def _buffer_size(msg: str) -> dict:
    """How big a drawing buffer Qt couldn't get ("createDIB: CreateDIBSection failed
    (1900x1000, format: 6)"), to the nearest 100 pixels: a size far past any screen is a
    window gone wrong, an ordinary one means Windows had nothing left to give. {} when
    that isn't what Qt said."""
    m = re.search(r"CreateDIBSection failed \((\d{1,9})x(\d{1,9}), format", msg)
    if not m:
        return {}
    return {name: (int(n) + 50) // 100 * 100
            for name, n in zip(("buffer_w", "buffer_h"), m.groups(), strict=True)}


def qt_fatal_attrs(state: dict) -> dict:
    """For the usage event, when Qt ended the last run: what it said (qt_fatal_key), on
    which kind of thread, our deepest line on it (`soundboard/x.py:12`), and the size of
    a drawing buffer it couldn't get (_buffer_size)."""
    qt = state.get("qt_fatal")
    if not isinstance(qt, dict):
        return {}
    thread = str(qt.get("thread") or "")
    out = {"qt_fatal": qt_fatal_key(str(qt.get("message") or "")) or "unknown",
           # our threads have names; Qt's own (and audio drivers') show up as Dummy-N
           "qt_thread": re.sub(r"-\d+$", "-N", thread)[:30]}
    frames = [f for f in qt.get("frames") or [] if isinstance(f, str)]
    if frames:
        file, line = (frames[-1].split(":") + [""])[:2]
        out["qt_where"] = f"{file}:{line}"
    return {**{k: v for k, v in out.items() if v}, **_buffer_size(str(qt.get("message") or ""))}


def screen_status() -> dict:
    """win/screenkeep's counts for the black box ({} if it can't tell). Any thread."""
    try:
        from soundboard.win import screenkeep
        return screenkeep.status()
    except Exception:  # noqa: BLE001 - the black box must never take the app down
        return {}


def screen_attrs(state: dict) -> dict:
    """For the usage event: whether win/screenkeep ran, the spells without monitors it
    held Qt's screens through, how many monitors Windows listed and how many seconds
    since it last said the displays changed, at the last heartbeat or when Qt ended the
    app. Counts, seconds and yes/no only."""
    screens = state.get("screens")
    if not isinstance(screens, dict):
        return {}
    out: dict = {}
    if screens.get("keep") in ("yes", "no"):
        out["screen_keep"] = screens["keep"]
    for key in ("held", "stood_in", "monitors", "change_s"):
        val = screens.get(key)
        if isinstance(val, int) and not isinstance(val, bool) and 0 <= val < 10**9:
            out[f"screen_{key}"] = val
    return out


def discord_attrs(state: dict) -> dict:
    """For a native crash's usage event: how many of Discord's tables that run decoded
    (`discord_tables`), how many it couldn't (`discord_bad`) and the biggest one's size
    (`discord_kb`). Five crashes on one PC were all in that reader, on tables that
    didn't decode in two of them."""
    seen = state.get("discord")
    if not isinstance(seen, dict):
        return {}
    out = {}
    for key, name in (("tables", "discord_tables"), ("bad", "discord_bad"), ("kb", "discord_kb")):
        val = seen.get(key, 0)
        if isinstance(val, int) and not isinstance(val, bool) and 0 <= val < 10**9:
            out[name] = val
    return out


def other_dlls_attrs(state: dict) -> dict:
    """For a native crash's usage event: how many files of other programs were inside the
    app at the last heartbeat (`other_dlls`, nativewhere.others)."""
    val = state.get("other_dlls")
    ok = isinstance(val, int) and not isinstance(val, bool) and 0 <= val < 10**4
    return {"other_dlls": val} if ok else {}


def memory_attrs(state: dict) -> dict:
    """For the usage event, at the last heartbeat or when Qt ended the app: how much memory
    Windows still had for it (`left_mb`), the least it had that run (`left_low_mb`), what
    the app itself used (`app_mb`) and its GDI and USER objects (`gdi_objects`,
    `user_objects`). With no memory left Qt ends the app: an access violation in
    Qt6Gui.dll when it paints, a `cpp-exception`, or "CreateDIBSection failed", which it
    also says at 10,000 GDI objects."""
    memory = state.get("memory")
    if not isinstance(memory, dict):
        return {}
    out = {}
    for key, name in (("left", "left_mb"), ("low", "left_low_mb"), ("app", "app_mb"),
                      ("gdi", "gdi_objects"), ("user", "user_objects")):
        val = memory.get(key)
        if isinstance(val, int) and not isinstance(val, bool) and 0 <= val < 10**9:
            out[name] = val
    return out


# -- at the next start --------------------------------------------------------------

def read_last(app_dir: Path) -> tuple[dict, str]:
    """The last run's black box: its state (with `qt_fatal` when Qt ended it, see
    note_qt_fatal) and native-crash stacks ("" for none). Call before ExitWatch()
    starts this run's (it empties them)."""
    state, native = {}, ""
    try:
        state = json.loads((Path(app_dir) / STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    if not isinstance(state, dict) or not state:
        state = _lost_box(Path(app_dir))
    elif _told(Path(app_dir), state.get("run")):
        # not the last run's: that one couldn't replace the file (something held it), and
        # the run in it was explained at an earlier start
        state = _lost_box(Path(app_dir), old=True)
    try:
        qt = read_qt_fatal((Path(app_dir) / QT_FATAL).read_text(
            encoding="utf-8", errors="replace")[:QT_FATAL_MAX])
        if qt:
            if "screens" in qt:   # the moment Qt gave up, not the last heartbeat's
                state["screens"] = qt.pop("screens")
            if memory := qt.pop("memory", None):
                was = state.get("memory")
                was = {**(was if isinstance(was, dict) else {}), **memory}
                if isinstance(low := was.get("low"), int) and isinstance(was.get("left"), int):
                    was["low"] = min(low, was["left"])
                state["memory"] = was
            state["qt_fatal"] = qt
    except OSError:
        pass
    try:
        native = (Path(app_dir) / NATIVE).read_text(encoding="utf-8",
                                                    errors="replace")[:64_000].strip()
    except OSError:
        pass
    try:
        said = (Path(app_dir) / PY_FATAL).read_text(encoding="utf-8", errors="replace")
        if (at := said.find("Fatal Python error")) >= 0:   # (not what else was printed)
            native = f"{native}\n\n{said[at:at + PY_FATAL_MAX]}".strip()
    except OSError:
        pass
    return state, native


def _told(app_dir: Path, run) -> bool:
    """check_last has explained `run` before."""
    try:
        return bool(run) and (app_dir / TOLD).read_text(encoding="utf-8").strip() == run
    except (OSError, ValueError):
        return False


def _note_told(app_dir: Path, run) -> None:
    if isinstance(run, str) and run:
        try:
            (app_dir / TOLD).write_text(run, encoding="utf-8")
        except (OSError, ValueError):
            log.debug("couldn't note which run was explained", exc_info=True)


def _lost_box(app_dir: Path, old: bool = False) -> dict:
    """For a run that left running.txt but no readable last-run.json: what is wrong with
    it (`box`), and from the files' own times when it began and was last seen, which a
    power cut leaves right when it takes what was in them. {} when there was no such run.
    `old`: last-run.json is there, but an earlier run's, so only running.txt says anything."""
    from soundboard.core.reports.usagereports import RUNNING
    try:
        out: dict = {"box": "missing", "started": (app_dir / RUNNING).stat().st_mtime}
    except OSError:
        return {}
    if old:
        return {**out, "box": "old"}
    try:
        out["alive"] = (app_dir / STATE).stat().st_mtime
        out["box"] = "unreadable"
        blank = not (app_dir / STATE).read_bytes().strip(b"\0")
        out["box"] = "blank" if blank else "damaged"
    except OSError:
        pass
    return out


def boot_time() -> float:
    """When Windows last started (time.time() scale), or 0."""
    try:
        k32 = ctypes.windll.kernel32
        k32.GetTickCount64.restype = ctypes.c_ulonglong
        return time.time() - k32.GetTickCount64() / 1000
    except (AttributeError, OSError):
        return 0.0


def logon_time() -> float:
    """When this user signed in to Windows (time.time() scale), or 0. Newer than boot_time
    after a sign-out, and after a normal shutdown with Fast Startup, where Windows' clock
    goes on as if the PC had never been off."""
    if sys.platform != "win32":
        return 0.0
    from ctypes import wintypes as wt

    class Info(ctypes.Structure):   # WTSINFOW; only the sign-in time is read
        _fields_ = [("state", ctypes.c_int), ("session", wt.DWORD), ("traffic", wt.DWORD * 6),
                    ("names", wt.WCHAR * (32 + 17 + 21)), ("connect", ctypes.c_longlong),
                    ("disconnect", ctypes.c_longlong), ("last_input", ctypes.c_longlong),
                    ("logon", ctypes.c_longlong), ("now", ctypes.c_longlong)]
    try:
        wts = ctypes.WinDLL("wtsapi32")
        wts.WTSQuerySessionInformationW.argtypes = (
            wt.HANDLE, wt.DWORD, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(wt.DWORD))
        wts.WTSFreeMemory.argtypes = (ctypes.c_void_p,)
        buf, size = ctypes.c_void_p(), wt.DWORD()
        # no server handle: this PC; -1: this session; 24: WTSSessionInfo
        if not wts.WTSQuerySessionInformationW(None, 0xFFFFFFFF, 24, ctypes.byref(buf),
                                               ctypes.byref(size)):
            return 0.0
        try:
            if size.value < ctypes.sizeof(Info):
                return 0.0
            logon = ctypes.cast(buf, ctypes.POINTER(Info)).contents.logon
        finally:
            wts.WTSFreeMemory(buf)
        return logon / 1e7 - 11644473600 if logon > 0 else 0.0   # (100 ns since 1601)
    except (AttributeError, OSError):
        return 0.0


def session_start() -> float:
    """When Windows started or this user signed in, whichever was last: no run from before
    it can still have been going."""
    return max(boot_time(), logon_time())


_log_read = True   # windows_events got an answer the last time it asked


def crash_log() -> str:
    """Whether Windows would have said if the last run crashed: "on", "off" (its error
    reporting service is disabled, as "debloat" tools do: then it logs no crash at all) or
    "unread" (the log didn't answer)."""
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"SYSTEM\CurrentControlSet\Services\WerSvc") as key:
                if winreg.QueryValueEx(key, "Start")[0] == 4:   # disabled
                    return "off"
        except OSError:   # taken out altogether
            return "off"
    return "on" if _log_read else "unread"


def _event_log(log_name: str, which: str, most: int) -> str | None:
    """Windows' newest events in `log_name` of the last two weeks that match `which` (at
    most `most`), as XML; None when the log didn't answer."""
    query = (f"*[System[({which}) and "
             f"TimeCreated[timediff(@SystemTime) <= {EVENTS_MAX_AGE_MS}]]]")
    try:
        out = subprocess.run([systools.tool("wevtutil"), "qe", log_name, f"/q:{query}",
                              f"/c:{most}", "/rd:true", "/f:xml"], capture_output=True,
                             timeout=WEVTUTIL_TIMEOUT_S,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.decode("utf-8", "replace") if out.returncode == 0 else None


def windows_events(pid: int) -> list[dict]:
    """Windows' "Application Error" / "Application Hang" events for process `pid` of
    Onion Board in the last two weeks: [{"kind", "code", "module", "offset"}], newest
    first (`offset`: where in the module, `0x157469`; beside the count, never in its tag)."""
    global _log_read
    if not pid or sys.platform != "win32":
        return []
    text = _event_log("Application", "Provider[@Name='Application Error'] or "
                      "Provider[@Name='Application Hang']", 30)
    _log_read = text is not None
    if text is None:
        return []
    return parse_events(text, pid)


def pc_attrs() -> dict:
    """For a native crash's usage event: is it only this app? How many times other
    programs crashed on this PC in the last two weeks (`pc_crashes`, at most PC_EVENTS)
    and how many different ones (`pc_crashed_apps`), how many blue screens it had
    (`pc_blue_screens`) and how many errors Windows logged from the processor or the
    memory itself (`pc_hw_errors`). Numbers only: never which programs. Bad memory
    crashes everything on a PC, a bug of ours only this app. A log that didn't
    answer adds nothing."""
    if sys.platform != "win32":
        return {}
    out: dict = {}
    text = _event_log("Application", "Provider[@Name='Application Error'] and EventID=1000",
                      PC_EVENTS)
    if text is not None:
        apps = [name for name, _id in _events_seen(text) if not name.startswith("onionboard")]
        out.update(pc_crashes=len(apps), pc_crashed_apps=len(set(apps)))
    text = _event_log("System", "(Provider[@Name='Microsoft-Windows-WHEA-Logger'] and ("
                      + " or ".join(f"EventID={n}" for n in HW_ERRORS) + ")) or "
                      "(Provider[@Name='Microsoft-Windows-WER-SystemErrorReporting'] and "
                      "EventID=1001)", PC_EVENTS)
    if text is not None:
        ids = [number for _name, number in _events_seen(text)]
        out.update(pc_blue_screens=ids.count(1001), pc_hw_errors=len(ids) - ids.count(1001))
    return out


def _events_seen(xml_text: str) -> list[tuple[str, int]]:
    """(its first data field in small letters, its number) of each event in wevtutil's output."""
    out = []
    for chunk in re.findall(r"<Event[ >].*?</Event>", xml_text, re.S):
        try:
            ev = ET.fromstring(re.sub(r"""\sxmlns=(['"])[^'"]*\1""", "", chunk, count=1))
            number = int(ev.findtext("System/EventID") or 0)
        except (ET.ParseError, ValueError):
            continue
        out.append((next(((d.text or "").strip().lower() for d in ev.iter("Data")), ""), number))
    return out


def parse_events(xml_text: str, pid: int) -> list[dict]:
    """The events in wevtutil's output that are about process `pid` (any of its data
    fields equal to the pid: hex, as an Application Hang's bare "1f40", or decimal) of
    OnionBoard.exe."""
    found = []
    pids = {f"0x{pid:x}", f"{pid:x}", str(pid)}
    for chunk in re.findall(r"<Event[ >].*?</Event>", xml_text, re.S):
        try:
            ev = ET.fromstring(re.sub(r"""\sxmlns=(['"])[^'"]*\1""", "", chunk, count=1))
        except ET.ParseError:
            continue
        data = [(d.text or "").strip() for d in ev.iter("Data")]
        if not data or "onionboard" not in data[0].lower():
            continue
        if not pids & {d.lower() for d in data}:
            continue
        provider = ev.find("System/Provider")
        name = provider.get("Name", "") if provider is not None else ""
        if name == "Application Hang":
            found.append({"kind": "not-responding", "code": "", "module": "", "offset": "",
                          **_hang_details(ev)})
            continue
        # Application Error: app, version, stamp, module, module version, stamp, code,
        # offset…
        module = data[3] if len(data) > 3 and _DLL.match(data[3]) else ""
        code = data[6] if len(data) > 6 else ""
        offset = (f"0x{int(data[7], 16):x}" if module and len(data) > 7
                  and _OFFSET.match(data[7]) else "")
        found.append({"kind": "windows-error", "code": code_name(code), "module": module,
                      "offset": offset, **_event_time(ev)})
    return found


def _hang_details(ev: ET.Element) -> dict:
    """What an Application Hang says besides its process, as far as it does: `hang_type`,
    its HangType (what the window waited for) as one of our own words, never Windows'
    text; `at`, when Windows wrote it (epoch seconds)."""
    out: dict = {}
    said = next(((d.text or "").strip() for d in ev.iter("Data")
                 if d.get("Name") == "HangType"), "")
    if slug := re.sub(r"[^a-z0-9]+", "-", said.lower()).strip("-"):
        out["hang_type"] = slug if slug in _HANG_TYPES else "other"
    return {**out, **_event_time(ev)}


def _event_time(ev: ET.Element) -> dict:
    """`at`, when Windows wrote the event (epoch seconds); {} when it doesn't say."""
    made = ev.find("System/TimeCreated")
    try:
        return ({} if made is None else
                {"at": datetime.fromisoformat(made.get("SystemTime", "")).timestamp()})
    except ValueError:
        return {}


def _lasted_s(state: dict, events: list[dict]) -> int:
    """How long the run lasted: to the crash when Windows says when that was, else to the
    last heartbeat. One only by heartbeats said "0 s" of a crash 29 s in, with every part
    of the app long running. Raises what a state without its times does."""
    started, end = float(state["started"]), float(state["alive"])
    at = next((ev["at"] for ev in events if ev["kind"] == "windows-error" and ev.get("at")), 0)
    if end <= at <= end + CRASH_SEEN_S:   # (later than that: not this check-in's)
        end = at
    return max(0, round(end - started))


def hang_attrs(state: dict, events: list[dict]) -> dict:
    """What Windows' hang event adds: what the window hung on (`hang_type`), how long
    the app hadn't checked in by then (`silent_s`), and how long ago its quit had begun
    (`closing_s`, when it was closing). Windows pauses the app to write the event,
    often for seconds, so both are longer than the app really ran (quit_attrs).
    The check-in is a thread of its own: well over HEARTBEAT_S means the whole app stood
    still (Python's lock was kept, or the PC slept), less that only the window did."""
    ev = next((e for e in events if e["kind"] == "not-responding"), None)
    if ev is None:
        return {}
    out: dict = {}
    if ev.get("hang_type"):
        out["hang_type"] = ev["hang_type"]
    for key, since in (("silent_s", "alive"), ("closing_s", "quit_at")):
        try:
            if ev.get("at") and float(state[since]) > 0:
                out[key] = max(0, round(ev["at"] - float(state[since])))
        except (KeyError, TypeError, ValueError):
            pass
    return out


def _pc_restarted(state: dict) -> bool:
    """The PC started again, or the user signed in again, since the run was last seen: a
    quit that never finished, or a frozen window, may have been cut off by that."""
    try:
        alive = float(state.get("alive") or 0)
    except (TypeError, ValueError):
        return False
    return alive > 0 and session_start() > alive


def frozen_attrs(state: dict) -> dict:
    """How long the window had been stuck at the last check-in (`stuck_s`: one as the freeze
    is noticed, then every HEARTBEAT_S), and whether the PC went down since. A run ended
    seconds after a freeze began and one stuck for minutes are both only "frozen"."""
    out: dict = {}
    try:
        out["stuck_s"] = max(0, round(float(state["stuck_s"])))
    except (KeyError, TypeError, ValueError):
        pass
    if _pc_restarted(state):
        out["pc_restarted"] = "yes"
    return out


def ended_attrs(state: dict) -> dict:
    """What is known of a run that just "ended": fixed words only (see the top)."""
    out: dict[str, str | int] = {"crash_log": crash_log()}
    if state.get("box") in ("missing", "unreadable", "blank", "damaged", "old"):
        out["box"] = state["box"]
    if state.get("exited") is True:
        out["exited"] = "yes"
    if state.get("opened") in openedby.HOW:
        out["opened"] = state["opened"]
    if state.get("opened_by") in openedby.BY:
        out["opened_by"] = state["opened_by"]
    if again := openedby.by():
        out["again_by"] = again
    now = time.time() - usageevents.since_start()   # (this copy's start)
    for key, since, to in (("again_s", state.get("alive"), now),
                           ("signed_in_s", session_start(), state.get("started"))):
        if (isinstance(since, (int, float)) and isinstance(to, (int, float))
                and 0 < since <= to):
            out[key] = min(int(to - since), 86400)
    return out


def code_name(code: str) -> str:
    """`access-violation` for "0xc0000005" / "c0000005", else the tidy hex, else ""."""
    try:
        n = int(code, 16) & 0xFFFFFFFF
    except (TypeError, ValueError):
        return ""
    return _CODES.get(n, f"0x{n:08x}")


def only_harmless(native: str) -> bool:
    """faulthandler's output holds only codes Windows raises and handles itself
    (_HARMLESS): no crash, nothing to report."""
    codes = _FAULT_CODE.findall(native)
    return (bool(codes) and not _FAULT_OTHER.search(native)
            and all(int(c, 16) & 0xFFFFFFFF in _HARMLESS for c in codes))


def _names_harmless(what: str) -> bool:
    """`what`, a fault's text from _FAULT, is a code in _HARMLESS."""
    code = re.search(r"code (0x[0-9a-f]+)", what, re.I)
    return bool(code) and int(code.group(1), 16) & 0xFFFFFFFF in _HARMLESS


def native_tag(native: str, events: list[dict]) -> str:
    """What to count for a native crash ("" when it isn't one): the error, our own line
    on the crashing thread, and the DLL Windows says it happened in. Both, when both are
    known: the line is often only where Python was (the event loop, a sum) when Qt or a
    driver crashed under it, and the DLL is what says whose code it was."""
    if only_harmless(native):
        return ""
    err, where = native_summary(native)
    if not err and not where:
        return ""
    module = next((ev["module"] for ev in events if ev["kind"] == "windows-error"), "")
    return "@".join(p for p in (err, where, module) if p)


def _fault_stack(native: str) -> tuple[str, str]:
    """From faulthandler's output: the error it names, in small letters, and the stack of
    the thread it happened on, newest first ("" for either it doesn't say)."""
    faults = list(_FAULT.finditer(native))
    # a harmless code's dump can be cut off by a real crash: the real one is the name
    i = next((i for i, f in enumerate(faults) if not _names_harmless(f.group(1))), 0)
    start, end, what = 0, len(native), ""
    if faults:
        what = faults[i].group(1).strip().lower()
        # the stack written for that fault, never the one of a harmless code before
        # it (another thread, still running): it sits between it and the next fault
        start = faults[i].end()
        end = faults[i + 1].start() if i + 1 < len(faults) else end
    cur = _CRASHED_STACK.search(native, start, end)
    return what, cur.group(1) if cur else ""


def native_summary(native: str) -> tuple[str, str]:
    """From faulthandler's output: the error (`access-violation`) and the deepest of
    our own lines on the crashing thread (`engine/playback/engine.py:1090`). No stack
    for that thread, no line: it crashed on a thread Python doesn't know (an audio
    driver's, Qt's) or the dump was cut short, and any other thread listed was only
    running at the time, never the cause."""
    if not native:
        return "", ""
    err = ""
    what, stack = _fault_stack(native)
    if what:
        code = re.search(r"code (0x[0-9a-f]+)", what)
        err = (code_name(code.group(1)) if code
               else re.sub(r"[^a-z0-9]+", "-", what).strip("-")[:30])
    where = ""
    for f, line in _NATIVE_FRAME.findall(stack):
        where = f"{f.replace(chr(92), '/')}:{line}"
        break   # newest first: the first of ours is the deepest
    return err, where


def caught_attrs(native: str) -> dict:
    """For the log line about an error that was caught (_survived): what it was (`native`,
    `access-violation` or Windows' code) and the stack it came from, ours and the
    libraries' (`native_trace`, usagetrace's words, outermost first; empty for a thread
    Python doesn't know). usagelog counts both, never the text."""
    fault, stack = _fault_stack(native)
    code = re.search(r"code (0x[0-9a-f]+)", fault, re.I)
    name = code_name(code.group(1)) if code else re.sub(r"[^a-z]+", "-", fault.lower())
    return {"native": name.strip("-"),
            "native_trace": usagetrace.cut([usagetrace.text_frame(*f) for f in
                                            reversed(_DUMP_FRAME.findall(stack))])}


def _safe_stuck_where(state: dict) -> str:
    val = state.get("stuck_where")
    return val if isinstance(val, str) and _STUCK_WHERE.fullmatch(val) else ""


def _safe_stuck_stack(state: dict) -> list[str]:
    """How the window got to where it was stuck: our own frames, outermost first ([] when
    there's no more to say than _safe_stuck_where)."""
    val = state.get("stuck_stack")
    if not _safe_stuck_where(state) or not isinstance(val, list):
        return []
    out = [f for f in val if isinstance(f, str) and _STUCK_FRAME.fullmatch(f)]
    return out[-usageevents.MAX_STACK:] if len(out) > 1 else []


def _safe_quit_step(state: dict) -> str:
    val = state.get("quit_step")
    return val if isinstance(val, str) and _QUIT_STEP.fullmatch(val) else ""


def _seconds(val) -> float | None:
    """`val` from last-run.json as seconds, None if it can't be."""
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not 0 <= val < 10**6:
        return None
    return round(float(val), 1)


def quit_attrs(state: dict) -> dict:
    """How a quit that never finished spent its time, by the app's own clock: how long it
    is known to have run (`closing_ran_s`), how long its last step had by then
    (`closing_step_s`), and each slow step before that (`closing_slow`, `step:seconds`).
    Not hang_attrs' `closing_s`: that runs to when Windows wrote its log, and with Task
    Manager's End task the app stands still for that from about 0.4 s on, for seconds."""
    out: dict = {}
    try:
        ran = _seconds(float(state["alive"]) - float(state["quit_at"]))
    except (KeyError, TypeError, ValueError):
        ran = None
    if ran is not None:
        out["closing_ran_s"] = ran
    if _safe_quit_step(state) and (took := _seconds(state.get("quit_step_s"))) is not None:
        out["closing_step_s"] = took
    slow = state.get("quit_slow")
    if isinstance(slow, dict):
        steps = [f"{k}:{s}" for k, v in slow.items()
                 if _QUIT_STEP.fullmatch(k) and (s := _seconds(v)) is not None]
        if steps:
            out["closing_slow"] = steps[:SLOW_STEPS_MAX]
    return out


def diagnose(state: dict, native: str, events: list[dict], booted: float) -> tuple[str, str]:
    """(kind, detail tag) for a run that ended without closing itself; the tag is short
    and safe to count (an error name, a DLL name, our own file:line), or ""."""
    tag = native_tag(native, events)
    if tag:
        return "native-crash", tag
    for ev in events:
        if ev["kind"] == "windows-error":
            return "windows-error", "@".join(p for p in (ev["code"], ev["module"]) if p)
    if isinstance(state.get("qt_fatal"), dict):   # Qt ended it, and Windows didn't log that
        where = qt_fatal_attrs(state).get("qt_where", "")
        return "native-crash", "@".join(p for p in ("qt-fatal", where) if p)
    # Windows asked the app to close (log-off, restart, an installer), so the window
    # was answering then: a hang it logs after that is Windows ending the quit early
    if state.get("closed_by_windows"):
        return "windows-closed", ""
    if any(ev["kind"] == "not-responding" for ev in events):
        # mid-quit the window's hang watch is off (MainWindow.shutdown): the quit's step
        # is where it was
        where = _safe_stuck_where(state)
        if not where and state.get("quitting"):
            where = _safe_quit_step(state)
        return "not-responding", where
    if state.get("quitting"):
        return "while-closing", _safe_quit_step(state)
    if float(state.get("stuck_s") or 0) >= FROZEN_S:
        return "frozen", _safe_stuck_where(state)
    alive = float(state.get("alive") or state.get("started") or 0)
    if alive and booted and booted > alive:
        return "pc-restarted", ""
    return "ended", ""


def _plain(kind: str) -> str:
    return {
        "native-crash": "It crashed inside native code (Qt, audio, a DLL). The stack "
                        "below is the crashing thread's, if Python knew that thread.",
        "windows-error": "Windows recorded it as crashed (Application Error).",
        "not-responding": "It stopped responding and Windows closed it.",
        "while-closing": "It was closing, but never finished (it hung or crashed while "
                         "closing, or Windows ended it while logging off).",
        "frozen": "The window was frozen at the last check-in: probably ended in Task "
                  "Manager. See the freeze report from the same time.",
        "pc-restarted": "The PC started again, or the user signed in again, since it was "
                        "last seen running: a power cut, a forced restart, a blue screen "
                        "or a sign-out.",
        "ended": "No crash was recorded. If Windows' crash log is on, it was most likely "
                 "ended from outside (Task Manager, another program).",
    }.get(kind, "")


def _prev_log(app_dir: Path) -> str:
    """The last LOG_LINES lines of the previous run in onionboard.log (before this
    run's "starting" line), or ""."""
    from soundboard.core.diagnostics import applog
    try:
        with open(Path(app_dir) / applog.LOG_NAME, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 200_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    starts = [i for i, ln in enumerate(lines) if re.search(r"Onion Board \S+ starting", ln)]
    if len(starts) >= 1:
        lines = lines[:starts[-1]]
    return "\n".join(lines[-LOG_LINES:])


def report_text(state: dict, native: str, events: list[dict], kind: str, tag: str,
                prev_log: str) -> str:
    def when(t):
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) if t else "?"
    lines = ["Onion Board ended without closing itself",
             f"Version:  {state.get('version') or '?'}",
             f"Time:     {time.strftime('%Y-%m-%d %H:%M:%S')}",
             f"Why:      {kind}" + (f" ({tag})" if tag else ""),
             f"Started:  {when(state.get('started'))}",
             f"Last seen running: {when(state.get('alive'))}",
             f"Window stuck then: {state.get('stuck_s', '?')} s",
             f"Closing:  {'yes' if state.get('quitting') else 'no'}"
             + (" (Task Manager's End task)" if state.get("task_manager") else "")]
    if screens := screen_attrs(state):
        lines.append("Screens:  " + ", ".join(f"{k.removeprefix('screen_')} {v}"
                                              for k, v in screens.items()))
    if memory := memory_attrs(state):
        lines.append("Memory:   " + ", ".join(f"{k} {v}" for k, v in memory.items()))
    if tables := discord_attrs(state):
        lines.append("Discord:  " + ", ".join(f"{k.removeprefix('discord_')} {v}"
                                              for k, v in tables.items()))
    if others := other_dlls_attrs(state):
        lines.append(f"Other programs' files inside it: {others['other_dlls']}")
    if where := _safe_stuck_where(state):
        lines.append(f"Window stuck at: {where}")
        lines += [f"  {f}" for f in reversed(_safe_stuck_stack(state))]
    if step := _safe_quit_step(state):
        lines.append(f"Closing step: {step}")
    if kind == "ended":
        lines.append("Known:    " + ", ".join(f"{k} {v}" for k, v in ended_attrs(state).items()))
    if state.get("quitting") and (spent := quit_attrs(state)):
        lines.append("Closing took: " + ", ".join(
            f"{k.removeprefix('closing_')} {' '.join(v) if isinstance(v, list) else v}"
            for k, v in spent.items()))
    if hang := hang_attrs(state, events):
        lines.append("Hang:     " + ", ".join(f"{k} {v}" for k, v in hang.items()))
    lines += ["", _plain(kind)]
    for ev in events:
        at = f"+{ev['offset']}" if ev.get("offset") else ""
        lines.append(f"Windows log: {ev['kind']} {ev['code']} {ev['module']}{at}".rstrip())
    qt = state.get("qt_fatal")
    if isinstance(qt, dict):
        lines += ["", "Qt ended it (qFatal)", "--------------------",
                  f"Message:  {qt.get('message', '?')}",
                  f"Category: {qt.get('category', '?')}",
                  f"Thread:   {qt.get('thread', '?')}"]
        lines += [f"  {f}" for f in reversed(qt.get("frames") or [])]
    if native:
        lines += ["", "Native crash (faulthandler)", "---------------------------", native]
    if prev_log:
        lines += ["", f"Last {LOG_LINES} log lines", "-------------------", prev_log]
    return "\n".join(lines)


def check_last(app_dir: Path, state: dict, native: str, unclean_event: dict):
    """After an unclean exit (usage.mark_running's `unclean_event`): work out why, add
    it to the usage event, and save a report beside the crash reports. Runs off the UI
    thread (wevtutil takes a moment). Returns (event, report path); (None, None) when it
    wasn't the app's problem (NOT_PROBLEMS)."""
    from soundboard.core.diagnostics import applog
    _note_told(Path(app_dir), state.get("run"))
    events = windows_events(int(state.get("pid") or 0))
    kind, tag = diagnose(state, native, events, session_start())
    if kind == "ended" and time.time() - float(state.get("alive") or 0) < JUST_NOW_S:
        time.sleep(LOOK_AGAIN_S)   # opened again at once: Windows may still be writing it
        events = windows_events(int(state.get("pid") or 0))
        kind, tag = diagnose(state, native, events, session_start())
    if kind in NOT_PROBLEMS:   # Windows or the power ended it: nothing to count or report
        log.info("the last run was ended from outside: %s", kind)
        return None, None
    log.warning("the last run ended without closing itself: %s%s", kind,
                f" ({tag})" if tag else "", extra=applog.COUNTED)   # as unclean_exit
    rep = applog.Report(title="ended without closing",
                        text=applog.scrub(report_text(state, native, events, kind, tag,
                                                      _prev_log(app_dir))))
    path = applog._save(rep)
    attrs = {**unclean_event.get("attrs", {}), "why": kind, **({"detail": tag} if tag else {})}
    # End task is saved before the tray icon is hidden. Windows can end the
    # process in that gap, before shutdown records its first step.
    if state.get("task_manager") is True:
        attrs["closed_by"] = "task-manager"
    if state.get("quitting"):   # a windows-error says nothing about closing by itself
        attrs["closing"] = "yes"
        if kind != "while-closing" and (step := _safe_quit_step(state)):
            attrs["closing_step"] = step
        attrs.update(quit_attrs(state))
        if kind == "while-closing" and _pc_restarted(state):
            attrs["pc_restarted"] = "yes"
    if kind in ("native-crash", "windows-error"):
        offset = next((ev.get("offset", "") for ev in events
                       if ev["kind"] == "windows-error" and ev.get("offset")), "")
        if offset and _OFFSET.match(offset):
            attrs["offset"] = offset
    if kind == "native-crash":
        attrs.update(discord_attrs(state))
        if trace := caught_attrs(native)["native_trace"]:
            attrs["trace"] = trace   # `detail` has our deepest line only: not what it called
        attrs.update(other_dlls_attrs(state))
        attrs.update(pc_attrs())
    if kind == "ended":
        attrs.update(ended_attrs(state))
    if kind == "frozen":
        attrs.update(frozen_attrs(state))
    if kind in ("frozen", "not-responding") and (stack := _safe_stuck_stack(state)):
        attrs["stack"] = stack   # who led to `detail`: the freeze's own report can be missing
    attrs.update(hang_attrs(state, events))
    attrs.update(qt_fatal_attrs(state))
    attrs.update(screen_attrs(state))
    attrs.update(memory_attrs(state))
    try:   # crashed on start, or hours in?
        attrs["lasted_s"] = _lasted_s(state, events)
    except (KeyError, TypeError, ValueError):
        pass
    out = {**unclean_event, "attrs": attrs}
    run = state.get("run")
    if isinstance(run, str) and run:
        # the run that ended, so its own events (what the user did, where) read with it;
        # not this run's place and screen (a fresh start's, which say nothing about it)
        out = {k: v for k, v in out.items() if k not in ("seq", "since_start_s", "ctx")}
        out["from_run"] = run
    return out, path
