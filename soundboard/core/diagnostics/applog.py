"""Logging and crash reporting.

The app runs under pythonw.exe, so there is no console: without this, every
traceback, Qt warning and swallowed error simply vanishes. Everything goes to a
small rotating log in the app folder, unless "Keep an app log" is off (Settings >
Connection, config app_log): then the lines are kept in memory only, for a crash
report's log excerpt, and gone when the app closes (see keep()).

Any unhandled exception — on the UI thread, in a worker thread, or reported by
code that caught something it didn't expect (`report()`) — is logged and saved as a
crash report (`crash-reports\\`, personal paths scrubbed). No window pops up for it:
the anonymous usage count (usage.py) tells the developer its type and line soon after
(`on_problem()`), and Settings > Connection lists this run's reports for anyone who
wants to send one (`recent()`). Only an error that closes the app shows its dialog,
or the app would just vanish. The report itself is never sent automatically: the
dialog copies it and opens the issue page, and the user decides what to post.

A debug run (ONIONBOARD_DEBUG=1, debugrun.py) adds its own, bigger log beside this one;
this one stays at INFO either way.
"""
from __future__ import annotations

import collections
import errno
import json
import logging
import logging.handlers
import os
import platform
import queue
import re
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from soundboard.i18n import unmarked

LOG_NAME = "onionboard.log"
REPORTS_DIR = "crash-reports"
KEEP_REPORTS = 10
LOG_TAIL_LINES = 60
MAX_EXTRA = 20    # other errors listed on a report shown from Settings
REPEAT_LOG_S = 60.0   # the same bug again: one short log line a minute at most
FORMAT = "%(asctime)s %(levelname)-7s %(threadName)s %(name)s: %(message)s"

log = logging.getLogger("crash")
# on a log line whose problem the usage count already has another way (usagelog.py)
COUNTED = {"counted": True}

_state = {"log_path": None, "version": "?", "bridge": None, "saved": set(), "repeats": {},
          "recent": [], "on_problem": None}


@dataclass
class Report:
    title: str                  # "ValueError: bad thing"
    text: str                   # the full, scrubbed report
    fatal: bool = False
    path: Path | None = None    # where it was saved, if it was
    extra: list[str] = field(default_factory=list)   # other errors this run


class _Memory(logging.Handler):
    """The last LOG_TAIL_LINES lines, in memory only: the log while "Keep an app log"
    is off, so a crash report still says what led up to it."""

    def __init__(self):
        super().__init__()
        self.lines: collections.deque[str] = collections.deque(maxlen=LOG_TAIL_LINES)

    def emit(self, record):
        try:
            self.lines.append(self.format(record))
        except Exception:  # noqa: BLE001 - logging must never raise
            self.handleError(record)


def wanted(app_dir: Path) -> bool:
    """Is "Keep an app log" on in app_dir's config.json? (On unless it says false:
    setup() runs before the config is loaded, and for the installer's helper runs.)"""
    try:
        cfg = json.loads((app_dir / "config.json").read_text(encoding="utf-8"))
        return cfg.get("app_log", True) is not False
    except (OSError, ValueError, AttributeError):
        return True


def setup(app_dir: Path, keep_log: bool | None = None) -> Path:
    """Send all logging to app_dir/onionboard.log (3 x 1 MB), or to memory only while
    "Keep an app log" is off (keep_log; None: as config.json says). Returns the log
    path, written or not."""
    app_dir.mkdir(parents=True, exist_ok=True)
    path = app_dir / LOG_NAME
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()
    _state["log_path"] = path
    root.addHandler(_handler(path, wanted(app_dir) if keep_log is None else keep_log))
    if sys.stderr is not None:   # a console is attached (python.exe): mirror there too
        mirror = logging.StreamHandler(sys.stderr)
        mirror.setLevel(logging.INFO)   # (a debug run's DEBUG lines go to its own log)
        root.addHandler(mirror)
    return path


class _Background(logging.handlers.QueueHandler):
    """onionboard.log, written on its own thread. A log line from the UI thread used to
    wait for the disk: a slow one (or an antivirus scan of the log) froze the window
    for 5 s in a warning's flush. The line is formatted here, on the caller's thread
    (a traceback needs its frames), and only the writing is handed over."""

    FLUSH_S = 2.0   # flush() waits at most this long for the writer to catch up

    def __init__(self, path: Path, max_bytes: int = 1_000_000, backups: int = 2):
        super().__init__(queue.Queue())
        self.file = logging.handlers.RotatingFileHandler(
            path, maxBytes=max_bytes, backupCount=backups, encoding="utf-8")
        self.file.setFormatter(logging.Formatter("%(message)s"))   # already formatted
        self.listener = logging.handlers.QueueListener(self.queue, self.file)
        self.listener.start()

    def flush(self):
        """Wait (a little) until every line so far is in the file: a crash report
        reads the log's tail, and a test reads the file."""
        q, end = self.queue, time.monotonic() + self.FLUSH_S
        assert isinstance(q, queue.Queue)   # made in __init__
        with q.all_tasks_done:
            while q.unfinished_tasks and time.monotonic() < end:
                q.all_tasks_done.wait(0.05)
        self.file.flush()

    def close(self):
        if self.listener is not None:
            self.listener.stop()   # writes what's queued, then the thread ends
            self.listener = None
        self.file.close()
        super().close()


class Lines(logging.Formatter):
    """A log line, without the marks a right-to-left language puts around names."""

    def format(self, record):
        return unmarked(super().format(record))


def _handler(path: Path, keep_log: bool) -> logging.Handler:
    h = _Background(path) if keep_log else _Memory()
    h.setFormatter(Lines(FORMAT))
    h.setLevel(logging.INFO)   # (a debug run's DEBUG lines go to its own log)
    return h


def flush():
    """Everything logged so far is in onionboard.log (or as far as FLUSH_S allows)."""
    for h in logging.getLogger().handlers:
        h.flush()


def keeping() -> bool:
    return not any(isinstance(h, _Memory) for h in logging.getLogger().handlers)


def keep(on: bool) -> None:
    """Settings' "Keep an app log": switch between onionboard.log and memory only.
    Switching off deletes the log and its older copies; this run's lines so far stay
    in memory, for a crash report."""
    path = _state["log_path"]
    if path is None or on == keeping():
        return
    root = logging.getLogger()
    old = next(h for h in root.handlers
               if isinstance(h, (_Memory, _Background)) and not getattr(h, "debug_run", False))
    new = _handler(Path(path), on)
    if not on:
        assert isinstance(new, _Memory)
        new.lines.extend(_log_tail(path, LOG_TAIL_LINES).splitlines())
    root.addHandler(new)
    root.removeHandler(old)
    old.close()
    if not on:   # (the add-ons' logs too: speech.service, module-<id>.log)
        for f in (Path(path), *Path(path).parent.glob(LOG_NAME + ".*"),
                  *Path(path).parent.glob("module-*.log")):
            try:
                f.unlink(missing_ok=True)
            except OSError:
                log.warning("couldn't delete %s", f.name)
    log.info("app log %s", "kept in onionboard.log" if on else "in memory only")


def _qt_level(kind, said: str) -> int:
    """How one of Qt's messages is logged: a warning known to be harmless is only info."""
    from PySide6.QtCore import QtMsgType

    from soundboard.core.diagnostics import qtsaid
    if kind == QtMsgType.QtWarningMsg and said in qtsaid.FINE:
        return logging.INFO
    return {QtMsgType.QtDebugMsg: logging.DEBUG, QtMsgType.QtInfoMsg: logging.DEBUG,
            QtMsgType.QtCriticalMsg: logging.ERROR,
            QtMsgType.QtFatalMsg: logging.CRITICAL}.get(kind, logging.WARNING)


def install_hooks(log_path: Path, version: str):
    """Route unhandled exceptions (main thread, worker threads, `__del__`s) and Qt's
    own messages into the log; offer a crash report for the first two kinds."""
    _state["log_path"], _state["version"] = log_path, version
    log.info("Onion Board %s starting (python %s)", version, sys.version.split()[0])

    def excepthook(t, v, tb):
        if issubclass(t, KeyboardInterrupt):
            sys.__excepthook__(t, v, tb)
            return
        report((t, v, tb))

    def thread_hook(args):
        if args.exc_type is SystemExit:
            return
        name = args.thread.name if args.thread else "?"
        report((args.exc_type, args.exc_value, args.exc_traceback),
               where=f"background task '{name}'")

    def unraisable_hook(u):
        # Errors in __del__ / weakref callbacks / GC: log them, never interrupt the user.
        log.error("Ignored exception in %r", u.object,
                  exc_info=(u.exc_type, u.exc_value, u.exc_traceback))

    sys.excepthook = excepthook
    threading.excepthook = thread_hook
    sys.unraisablehook = unraisable_hook

    try:
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler
    except ImportError:   # tests without Qt
        return
    from soundboard.core.diagnostics import qtsaid
    qlog = logging.getLogger("qt")

    def qt_handler(kind, ctx, msg):
        if kind == QtMsgType.QtFatalMsg and _state["log_path"] is not None:
            # Qt ends the app as this returns (__fastfail on Windows), before the log
            # writer's thread gets to the line below: the next start reads this instead
            from soundboard.core.diagnostics import exitwatch
            exitwatch.note_qt_fatal(Path(_state["log_path"]).parent, scrub(str(msg)),
                                    str(getattr(ctx, "category", "") or ""))
        said = qtsaid.word(str(msg))
        qlog.log(_qt_level(kind, said), "%s", msg,
                 extra={"said": said, "at": qtsaid.our_line(),
                        "qt_window": qtsaid.geometry_window(str(msg))
                        if said == "window-size" else ""})

    qInstallMessageHandler(qt_handler)


def ui_ready():
    """Call once on the UI thread after the QApplication exists: from then on an
    error on any thread reaches the UI thread (the closing dialog, a plain-words box,
    `on_problem()`'s callback)."""
    from PySide6.QtCore import QObject, Qt, Signal

    class _Bridge(QObject):
        show = Signal(object)
        plain = Signal(object)
        problem = Signal(object)

    bridge = _Bridge()
    bridge.show.connect(_show_dialog, Qt.ConnectionType.QueuedConnection)
    bridge.plain.connect(_show_plain, Qt.ConnectionType.QueuedConnection)
    bridge.problem.connect(_call_on_problem, Qt.ConnectionType.QueuedConnection)
    _state["bridge"] = bridge


def on_problem(callback) -> None:
    """`callback(report)` on the UI thread after each new bug saved this run (not a
    repeat, not one that closes the app): MainWindow sends the usage count soon after,
    instead of at the next start or 6-hourly check, and refreshes Settings' list."""
    _state["on_problem"] = callback


def recent() -> list[Report]:
    """This run's saved bug reports, oldest first (Settings > Connection)."""
    return list(_state["recent"])


def _call_on_problem(rep: Report):
    cb = _state["on_problem"]
    if cb is not None:
        try:
            cb(rep)
        except Exception:  # noqa: BLE001 - the crash reporter must never crash
            log.exception("on_problem callback failed")


def report(exc_info=None, where: str = "", fatal: bool = False) -> Report | None:
    """Log an exception and save a scrubbed crash report; show it only if `fatal`.

    Safe to call from any thread and from inside an `except` block (with no
    argument it reports the exception being handled). Returns the Report, or
    None if there was nothing to report (or it was the same bug again). Never raises."""
    try:
        if exc_info is None:
            exc_info = sys.exc_info()
        elif isinstance(exc_info, BaseException):
            exc_info = (type(exc_info), exc_info, exc_info.__traceback__)
        t, v, tb = exc_info
        if t is None:
            return None
        sig = _signature(t, tb)
        if not fatal and _environmental(v):
            _plain(exc_info, where, sig)
            return None
        saved = _state.setdefault("saved", set())
        if not fatal and sig in saved:
            # a paint handler or timer can throw every frame: the first report has
            # it all, so skip the traceback, log tail and file for the rest
            _repeat(t, v, where, sig)
            return None
        saved.add(sig)
        log.critical("Unhandled exception%s", f" in {where}" if where else "", exc_info=exc_info,
                     extra=COUNTED)   # as the report saved below
        rep = build_report(exc_info, where, fatal)
        rep.path = _save(rep)
        if rep.path is None:   # no file for the usage count to read: this line counts instead
            log.error("that crash report couldn't be saved", exc_info=exc_info,
                      extra={"unsaved": True, "use": rep.text.split("\n\n", 1)[0]})
        else:
            # that saved report is the trace of a start that died while loading: the
            # next start won't also count a startup-failed for the same crash
            _clear_bootmark(Path(_state["log_path"]).parent)
        if fatal:
            _offer(rep)
        else:
            _noted(rep)
        return rep
    except Exception:  # noqa: BLE001 - the crash reporter must never crash
        try:
            log.exception("crash reporter failed")
        except Exception:  # noqa: BLE001
            pass
        return None


def _clear_bootmark(app_dir) -> None:
    """A saved crash report is the trace of a start that died while loading (an
    unhandled exception after the hooks went in, before `running.txt` was written):
    take the start-up breadcrumb (bootmark.py) away with it, or the next start would
    count that one crash twice -- `error/` and `startup-failed/`. Mid-run the
    breadcrumb is already gone: a no-op. Never raises."""
    try:
        from soundboard.core.startup import bootmark
        bootmark.clear(app_dir)
    except Exception:  # noqa: BLE001 - never let this break the reporter
        log.debug("couldn't clear the start-up breadcrumb", exc_info=True)


# Windows errors that are the PC's state, not a bug: in use (32, 33), access denied (5),
# drive not ready (21), disk full (112), path too long (206), file damaged (1392)
_ENV_WINERRORS = {5, 21, 32, 33, 112, 206, 1392}
_ENV_ERRNOS = {errno.ENOSPC, errno.EACCES, errno.EPERM, errno.EROFS, errno.ENAMETOOLONG}


def _environmental(v) -> bool:
    """The PC's situation rather than a bug in the app: a full disk, a file another
    program holds, access denied, no memory, the network down. Said in plain words
    (_plain), not as a crash report: there's nothing for the developer to fix, and it
    would count as an error/<version> problem."""
    import socket
    if isinstance(v, MemoryError):
        return True
    if isinstance(v, (TimeoutError, ConnectionError, socket.gaierror)):
        return True
    return isinstance(v, OSError) and (getattr(v, "winerror", None) in _ENV_WINERRORS
                                       or v.errno in _ENV_ERRNOS)


def _plain(exc_info, where: str, sig: tuple):
    """An environmental error (_environmental): logged, and said once in plain words
    while the app is in front. No crash report is saved."""
    t, v, _tb = exc_info
    plain_seen = _state.setdefault("plain_seen", set())
    if sig in plain_seen:
        _repeat(t, v, where, sig)
        return
    plain_seen.add(sig)
    log.warning("%s%s (the PC's situation, not a bug: said in plain words)", t.__name__,
                f" in {where}" if where else "", exc_info=exc_info)
    if threading.current_thread() is threading.main_thread():
        _show_plain(v)
    elif _state["bridge"] is not None:
        _state["bridge"].plain.emit(v)


def _show_plain(v):
    try:
        import html

        from PySide6.QtWidgets import QApplication

        from soundboard.core.diagnostics import errors
        from soundboard.ui.kit import busy
        if QApplication.instance() is None or not _app_in_front():
            return   # never over a game: the log has it
        busy.toast(QApplication.activeWindow(), html.escape(errors.plain(v)), "error")
    except Exception:  # noqa: BLE001 - the crash reporter must never crash
        log.exception("couldn't show the problem")


def windows_name() -> str:
    """Which Windows, as `Windows-11-10.0.26200`, from the version Windows gave Python at
    start. Never platform.platform(): its first call asks WMI and, when that fails, runs
    `cmd /c ver` and waits for it, and a crash report saved from a click froze the
    window doing that."""
    if sys.platform != "win32":
        return platform.platform()
    v = sys.getwindowsversion()
    if (v.major, v.build) >= (10, 22000):
        name = "11"
    else:
        name = f"{v.major}" if v.major >= 10 else f"{v.major}.{v.minor}"
    sp = f"-{v.service_pack}" if v.service_pack else ""
    return f"Windows-{name}-{v.major}.{v.minor}.{v.build}{sp}"


def build_report(exc_info, where: str = "", fatal: bool = False) -> Report:
    t, v, tb = exc_info
    # scrub before cutting: a cut can split the home path so scrub() no longer sees it
    title = scrub(f"{t.__name__}: {v}".strip().rstrip(":"))
    if len(title) > 200:
        title = title[:197] + "…"
    lines = [
        "Onion Board crash report",
        f"Version:  {_state['version']}",
        f"Time:     {time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"Windows:  {windows_name()}",
        f"Python:   {sys.version.split()[0]}"
        + (" (installed build)" if getattr(sys, "frozen", False) else ""),
    ]
    if where:
        lines.append(f"Where:    {where}")
    if fatal:
        lines.append("Fatal:    yes (the app could not continue)")
    lines += _app_use().splitlines()
    lines += ["", "Error", "-----", "".join(traceback.format_exception(t, v, tb)).rstrip()]
    tail = _scrub_owner_names(_log_tail(_state["log_path"], LOG_TAIL_LINES))
    if tail:
        lines += ["", f"Last {LOG_TAIL_LINES} log lines", "-------------------", tail]
    return Report(title=title, text=scrub("\n".join(lines)), fatal=fatal)


def _app_use() -> str:
    """The app's memory, handles and threads now (hangwatch.app_use): an error from a PC out
    of memory ("can't start new thread") says nothing of whose. "" when it can't be read."""
    try:
        from soundboard.core.diagnostics import hangwatch
        return hangwatch.app_use()
    except Exception:  # noqa: BLE001 - the report matters more
        return ""


# -- privacy -----------------------------------------------------------------------

def scrub(text: str) -> str:
    """Replace the user's home folder, user name and computer name, so the report
    can go in a public issue as-is."""
    text = unmarked(text)
    home = str(Path.home())
    variants = {home, home.replace("\\", "/"), home.replace("\\", "\\\\"),
                quote(home.replace("\\", "/"), safe="/:")}   # in a file:// URL
    short = _short_path(home)   # the 8.3 form (ABCDEF~1), as in %TEMP% on many PCs
    if short:
        variants |= {short, short.replace("\\", "/"), short.replace("\\", "\\\\")}
    for variant in sorted(variants, key=len, reverse=True):
        if len(variant) > 3:
            text = re.sub(re.escape(variant), "%USERPROFILE%", text, flags=re.IGNORECASE)
    text = _scrub_short_home(text, home)
    for var, placeholder in (("COMPUTERNAME", "<pc>"), ("USERNAME", "<user>")):
        name = os.environ.get(var, "")
        if len(name) >= 3:
            text = re.sub(rf"(?<![\w-]){re.escape(name)}(?![\w-])", placeholder, text,
                          flags=re.IGNORECASE)
    return text


_short_paths: dict[str, str] = {}   # path -> its 8.3 form ("" for none), once Windows answered


def _short_path(path: str) -> str:
    """The 8.3 short form of path, or "" if it has none (or isn't there). Remembered
    once Windows gives an answer, so scrubbing every log line doesn't ask the disk each
    time; a failed ask (the folder not there yet) is asked again next time. UNC paths
    are skipped: asking a network share can hang."""
    if sys.platform != "win32" or not path or path.startswith("\\\\"):
        return ""
    if path in _short_paths:
        return _short_paths[path]
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        n = ctypes.WinDLL("kernel32").GetShortPathNameW(
            ctypes.c_wchar_p(path), buf, ctypes.c_uint32(len(buf)))
    except (AttributeError, OSError):
        return ""
    if not 0 < n < len(buf):
        return ""
    short = buf.value if buf.value.lower() != path.lower() else ""
    if len(_short_paths) < 16:
        _short_paths[path] = short
    return short


def _scrub_short_home(text: str, home: str) -> str:
    """8.3 forms of the profile folder that GetShortPathNameW didn't give us: the
    folder name without spaces etc., cut to k chars + "~" + a number (8 chars max)."""
    parent, _, name = home.replace("/", "\\").rpartition("\\")
    stem = re.sub(r"[^\w$-]", "", name)
    if not parent or not stem:
        return text
    sep = r"[\\/]{1,2}"
    parent_re = sep.join(re.escape(part) for part in parent.split("\\"))
    short_re = "|".join(rf"{re.escape(stem[:k])}~\d{{1,{7 - k}}}"
                        for k in range(min(len(stem), 6), 0, -1))
    return re.sub(rf"{parent_re}{sep}(?:{short_re})(?![\w~])", "%USERPROFILE%", text,
                  flags=re.IGNORECASE)


_NOT_NAMES = {"it", "that", "what", "there", "here", "let", "who", "he", "she"}


def _scrub_owner_names(text: str) -> str:
    """Windows names Bluetooth devices after their owner ("Headset (Alex's AirPods)")
    and the log records every device opened: keep only the "'s" in the log excerpt."""
    return re.sub(r"\b([\w.-]+)(['\u2019]s)\b",
                  lambda m: m.group(0) if m.group(1).lower() in _NOT_NAMES
                  else f"<name>{m.group(2)}", text)


# -- internals ---------------------------------------------------------------------

def _signature(t, tb) -> tuple:
    """Same error type thrown from the same line = the same bug."""
    frames = traceback.extract_tb(tb) if tb is not None else []
    last = frames[-1] if frames else None
    return (t.__name__, last.filename if last else "", last.lineno if last else 0)


def _repeat(t, v, where: str, sig: tuple):
    """Count a bug already reported this run; log one short line about it at most
    every REPEAT_LOG_S seconds, saying how often it came back since the last one."""
    repeats = _state.setdefault("repeats", {})
    count, last = repeats.get(sig, (0, None))
    count += 1
    now = time.monotonic()
    if last is not None and now - last < REPEAT_LOG_S:
        repeats[sig] = (count, last)
        return
    repeats[sig] = (0, now)
    msg = f"{t.__name__}: {v}"
    log.error("Same error again%s (%d time%s since the last line): %s",
              f" in {where}" if where else "", count, "" if count == 1 else "s",
              msg if len(msg) <= 200 else msg[:197] + "…", extra=COUNTED)


def _add_extra(rep: Report, title: str):
    if len(rep.extra) < MAX_EXTRA:
        rep.extra.append(title)


def _log_tail(path: Path | None, n: int) -> str:
    for h in logging.getLogger().handlers:
        if isinstance(h, _Memory):   # "Keep an app log" is off
            return "\n".join(list(h.lines)[-n:])
    if path is None:
        return ""
    try:
        flush()
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 64_000))
            data = f.read().decode("utf-8", "replace")
        return "\n".join(data.splitlines()[-n:])
    except OSError:
        return ""


def log_excerpt(lines: int) -> str:
    """The log's last `lines` lines for a problem report (messages.log_text), devices' owners'
    names taken out. Reads the file: call it off the UI thread."""
    return _scrub_owner_names(_log_tail(_state["log_path"], lines))


def _save(rep: Report) -> Path | None:
    if _state["log_path"] is None:
        return None
    try:
        folder = Path(_state["log_path"]).parent / REPORTS_DIR
        folder.mkdir(parents=True, exist_ok=True)
        stem = f"crash-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        # written whole under another name, then renamed: the usage count reads every
        # crash-*.txt, and one it found empty or half-written (read meanwhile, or the app
        # ended mid-write) was counted as a blank error/<version>
        part = folder / f".{stem}-{threading.get_ident()}.part"
        part.write_text(rep.text, encoding="utf-8")
        for i in range(100):   # two reports in the same second must both be kept
            path = folder / (f"{stem}-{i}.txt" if i else f"{stem}.txt")
            if path.exists():
                continue
            try:
                os.rename(part, path)   # Windows: never over another report
                break
            except FileExistsError:
                continue
        else:
            part.unlink(missing_ok=True)
            return None
        for old in sorted(folder.glob("crash-*.txt"))[:-KEEP_REPORTS]:
            old.unlink(missing_ok=True)
        return path
    except OSError:
        log.warning("couldn't save the crash report", exc_info=True)
        return None


def save_freeze(seconds: float, stack: str) -> Path | None:
    """A frozen window (hangwatch.py): its stack, saved beside the crash reports."""
    from soundboard import __version__
    text = "\n".join([f"Onion Board froze for {seconds:.0f} s",
                      f"Version:  {__version__}",
                      f"Time:     {time.strftime('%Y-%m-%d %H:%M:%S')}",
                      f"Lasted:   {FREEZE_NOT_ENDED}",
                      "", "What it was doing", "-----------------", stack])
    return _save(Report(title="froze", text=scrub(text), fatal=False))


FREEZE_NOT_ENDED = "still frozen"   # until note_freeze_end; left if the app never came back


def note_freeze_end(path: Path | None, seconds: float, more: str = ""):
    """Write how long a saved freeze lasted in all on its `Lasted:` line, once the
    window answers again, and `more` (a line of its own) under the window's stack. The
    file keeps its old time, so a report already counted (usage.py reads the ones newer
    than the last send) isn't counted again. Left
    saying FREEZE_NOT_ENDED: the app was ended while frozen (or never came back)."""
    if path is None:
        return
    try:
        st = path.stat()
        text = path.read_text(encoding="utf-8")
        new = text.replace(f"Lasted:   {FREEZE_NOT_ENDED}", f"Lasted:   {seconds:.0f} s", 1)
        if new == text:
            return
        if more:
            new = new.replace("\nOther threads\n", f"\n{more}\nOther threads\n", 1)
        # a new copy with the old time, swapped in at once: written in place, a copy
        # ended between emptying the file and putting the old time back left an empty
        # report with a new time, counted again as a blank error/<version>
        part = path.with_name(f".{path.stem}.part")
        part.write_text(new, encoding="utf-8")
        os.utime(part, ns=(st.st_atime_ns, st.st_mtime_ns))
        os.replace(part, path)
    except OSError:
        log.debug("couldn't note how long the freeze lasted", exc_info=True)


def _noted(rep: Report):
    """A bug that didn't stop the app: no window (a pop-up over someone's game or a
    friend's first try says "broken" and helps nobody). Kept for Settings, and the
    UI thread is told so the count goes out soon."""
    recent_ = _state["recent"]
    recent_.append(rep)
    del recent_[:-MAX_EXTRA]
    if threading.current_thread() is threading.main_thread():
        _call_on_problem(rep)
    elif _state["bridge"] is not None:
        _state["bridge"].problem.emit(rep)


def _offer(rep: Report):
    """Show the closing dialog on the UI thread."""
    on_ui = threading.current_thread() is threading.main_thread()
    if on_ui:
        _show_dialog(rep)
    elif _state["bridge"] is not None:
        _state["bridge"].show.emit(rep)


def show(rep: Report, parent=None):
    """The report dialog for `rep`, the others this run listed on it (Settings'
    *See report*)."""
    from soundboard.ui.kit.dialogs.crashdialog import CrashDialog
    for other in _state["recent"]:
        if other is not rep and other.title not in rep.extra:
            _add_extra(rep, other.title)
    dlg = CrashDialog(rep, _state["log_path"], parent=parent)
    _state["dialog"] = dlg   # keep it alive while it's shown
    dlg.show()
    dlg.raise_()
    return dlg


def _show_dialog(rep: Report):
    """An error that closes the app: say so at once, or it would just vanish."""
    try:
        from PySide6.QtWidgets import QApplication
        if QApplication.instance() is None:
            _native_box(rep)
            return
        from soundboard.ui.kit.dialogs.crashdialog import CrashDialog
        dlg = CrashDialog(rep, _state["log_path"], parent=QApplication.activeWindow())
        _state["dialog"] = dlg   # keep it alive while it's shown
        dlg.exec()
    except Exception:  # noqa: BLE001 - never let the crash reporter itself crash
        log.exception("couldn't show the crash dialog")
        _native_box(rep)


def _app_in_front() -> bool:
    """Is one of this app's windows the active window? (False in the tray, or
    while a game or another program has the focus.)"""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    return (isinstance(app, QApplication)
            and app.applicationState() == Qt.ApplicationState.ApplicationActive
            and app.activeWindow() is not None)


def _native_box(rep: Report):
    """Last resort (no Qt yet, or Qt itself is broken): a plain Windows message box."""
    if sys.platform != "win32" or "pytest" in sys.modules:
        return
    try:
        import ctypes
        where = f"\n\nA report was saved to:\n{rep.path}" if rep.path else ""
        ctypes.windll.user32.MessageBoxW(
            None, f"{rep.title}{where}\n\nPlease send it to the developer.",
            "Onion Board hit a problem", 0x10)
    except Exception:  # noqa: BLE001
        pass
