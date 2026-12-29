"""The usage count's problem events (usage.py): crash / error / freeze reports read
out as their kind, version, error type and our own file, line and function only, the
running.txt mark for an unclean exit, and a start-up that died before it began. Nothing
here sends anything."""
from __future__ import annotations

import re
import time
from pathlib import Path

from soundboard import __version__
from soundboard.core.reports.usageevents import event, place, since_start
from soundboard.core.reports.usagetrace import SOURCE_FILE, report_thread, text_attrs, text_trace

RUNNING = "running.txt"     # in the app folder while the app runs (mark_running)
MAX_PROBLEMS = 30           # different problems per send: a bug in a loop is one, with a count
VERSION_RE = r"[0-9][0-9A-Za-z.\-]{0,20}"
RUN_RE = r"r-[0-9a-f]{12}"
# the run before this one and when it started (set_last_run): "" when it closed itself
_last: list = ["", 0.0]


def set_last_run(state: dict) -> None:
    """At start, from the last run's black box (exitwatch.read_last): which run it was and
    when it began. A report it saved and never counted (it was ended while frozen) is then
    counted as that run's (`from_run`), not as if it happened in this one."""
    run, started = state.get("run"), state.get("started")
    if (isinstance(run, str) and re.fullmatch(RUN_RE, run)
            and isinstance(started, (int, float)) and not isinstance(started, bool)):
        _last[:] = [run, float(started)]
    else:   # none, or not shaped like ours (anyone can edit the file)
        _last[:] = ["", 0.0]


# a stack line in a report: `File "...\engine\playback\engine.py", line 1090, in ...`; only
# our own files count, named from the package folder down (never the folder above it)
_OUR_FRAME = re.compile(r'^\s*File "(?:[^"]*[\\/])?(' + SOURCE_FILE +
                        r')", line (\d+)(?:, in ([\w<>.]{1,60}))?', re.M)
_ANY_FRAME = re.compile(r'^\s*File ".*", line \d+', re.M)
_ERROR_TYPE = re.compile(r"([A-Za-z_][\w.]*)(?::|$)")
# the same, for a printed error with no frames above it: a class name (capital first),
# then ": " or the end (`C:\x` is a drive, not a type)
_BARE_TYPE = re.compile(r"((?:[a-z_]\w*\.)*[A-Z]\w{1,39})(?:: |$)")
UNREAD_TYPE = "Unparsed"   # a saved crash report whose error couldn't be read out
# the same "our own file" rule as _OUR_FRAME, for a caught exception's traceback object
# (warned): the package folder down, never the folders above it
_OUR_FILE = re.compile(SOURCE_FILE)


def _frames(stack: str) -> list[str]:
    """Our own frames in a stack, outermost first, as `engine/playback/engine.py:1090:play`
    (the same file, line and function anyone can look up in the public source).
    threadnames.py only wraps Thread.start / run, so its lines are left out: they name
    their caller."""
    frames = [f"{file.replace(chr(92), '/')}:{line}:{func}"
              for file, line, func in _OUR_FRAME.findall(stack)]
    return [f for f in frames
            if not f.startswith("soundboard/core/runtime/threadnames.py:")] or frames


def _ours(stack: str) -> list[str]:
    """_frames as `engine/playback/engine.py:1090`, without the functions."""
    return [f.rsplit(":", 1)[0] for f in _frames(stack)]


def _where(stack: str) -> str:
    """The deepest of our own lines in a report's stack, or ""."""
    frames = _ours(stack)
    return frames[-1] if frames else ""


def _tb_frames(tb) -> list[str]:
    """Our own frames in a caught exception's traceback, outermost first, as _frames says
    them (deeper frames can be another library's: only ours count)."""
    out = []
    while tb is not None:
        name = str(tb.tb_frame.f_code.co_filename).replace(chr(92), "/")
        m = _OUR_FILE.search(name)
        if m and not m.group(0).startswith("soundboard/core/runtime/threadnames.py"):
            out.append(f"{m.group(0)}:{tb.tb_lineno}:{tb.tb_frame.f_code.co_name}")
        tb = tb.tb_next
    return out


def _tb_where(tb) -> str:
    """The deepest of our own lines in a caught exception's traceback, as
    `engine/playback/engine.py:1090`, or ""."""
    frames = _tb_frames(tb)
    return frames[-1].rsplit(":", 1)[0] if frames else ""


# the innermost frame of a stuck window, when it's outside our code: only the module's
# file name (never its folder) and the function, e.g. `threading.wait`
_INNER = re.compile(r'^\s*File "(?:[^"]*[\\/])?([A-Za-z0-9_]+)\.py", line \d+, in ([A-Za-z_]\w*)$')
BUSY = 0.3   # a thread using this share of a core or more was working, not waiting
IN_DIALOG_MARK = "inside a window's own event loop"   # hangwatch.IN_DIALOG_NOTE
ALL_HELD_MARK = "every thread was held up"   # hangwatch.ALL_HELD_NOTE
GC_SWEEP_MARK = "a full garbage sweep over the whole app"   # hangwatch.GC_SWEEP_NOTE
_GC_SWEEP_S = re.compile(rf"{GC_SWEEP_MARK} ran meanwhile: (\d{{1,5}}\.\d) s")
NO_CPU_MARK = "the app used no CPU meanwhile"   # hangwatch.NO_CPU_NOTE


PAUSED_MARK = "nothing in the app could run meanwhile"   # hangwatch.PAUSED_NOTE
WINDOWS_HELD_MARK = "Windows didn't answer the watch's own question"   # hangwatch.WINDOWS_HELD_NOTE
STANDBY_MARK = "this PC sleeps in Modern Standby"   # hangwatch.STANDBY_NOTE
AWOKE_MARK = "the PC had just woken from sleep"   # hangwatch.AWOKE_NOTE
# hangwatch.NATIVE_NOTE: names nativewhere.said_name let through, and nothing else
_NATIVE = re.compile(r"^Window is in: ([a-z0-9_.\-]{1,45}(?:, [a-z0-9_.\-]{1,45}){0,5})$", re.M)


# hangwatch.CALL_NOTE: the name of a Windows call (nativewhere._call_at)
_NATIVE_CALL = re.compile(r"^Window waits in: ([A-Za-z0-9]{1,60})$", re.M)


# hangwatch.SCREENS_NOTE: a count
_SCREENS = re.compile(r"^Screens changed meanwhile: (\d{1,4})$", re.M)
# hangwatch.LATE_NOTE: how long, each time
_LOCK_WAIT = re.compile(r"^Watch waited for Python's lock: (\d{1,6}) ms", re.M)


def _screen_changes(window: str) -> int | None:
    times = _SCREENS.findall(window)   # when the report was made, then once the freeze was over
    return int(times[-1]) if times else None


def _lock_wait_ms(window: str) -> int | None:
    m = _LOCK_WAIT.search(window)
    return int(m.group(1)) if m else None


def _gc_sweep_s(window: str) -> float | None:
    """How long that sweep took; 0.1 also for less (an event leaves a 0 out)."""
    m = _GC_SWEEP_S.search(window)
    return max(0.1, float(m.group(1))) if m else None


def _native(window: str) -> list[str] | None:
    m = _NATIVE.search(window)
    return m.group(1).split(", ") if m else None


def _native_call(window: str) -> str | None:
    m = _NATIVE_CALL.search(window)
    return m.group(1) if m else None


def _blocked_in(stack: str) -> str:
    frames = [ln for ln in stack.splitlines() if _ANY_FRAME.match(ln)]
    if not frames or _OUR_FRAME.match(frames[-1]):
        return ""
    m = _INNER.match(frames[-1])
    return f"{m.group(1)}.{m.group(2)}" if m else ""


def _lasted(head: str) -> str:
    m = re.search(r"^Lasted:\s*(.*)$", head, re.M)
    if not m:
        return ""                  # a report from an older version: not known
    s = re.match(r"(\d+) s", m.group(1).strip())
    if not s:
        return "never-ended"       # the app was ended while frozen (or never came back)
    s = int(s.group(1))
    return ("lasted-under-10s" if s < 10 else "lasted-10-30s" if s < 30
            else "lasted-30s-2m" if s < 120 else "lasted-2m-plus")


def _lasted_s(head: str) -> int | None:
    """A freeze's length in whole seconds, when the report says it."""
    m = re.search(r"^Lasted:\s*(\d+) s", head, re.M)
    return int(m.group(1)) if m else None


def _busy(window: str, others: str) -> str:
    """Who was using the CPU while the window was stuck (hangwatch.py measures it):
    `busy-window` (working itself), `busy-thread@<our line>` (another thread was, and
    the window likely waited on it: the GIL or a lock), `busy-waiting` (only threads
    likely waiting for Python's lock were on the CPU: they spun for it while the window
    or a native call held it, hangwatch.WAITING_NOTE), `idle` (everyone
    waited: a lock, the disk, the network, Windows). "" in a report without the
    numbers."""
    m = re.search(r"^Window CPU: (\d+)%", window, re.M)
    if not m:
        return ""
    if int(m.group(1)) >= BUSY * 100:
        return "busy-window"
    best, where, waited = BUSY * 100, None, False
    for block in re.split(r'^(?=Thread ")', others, flags=re.M):
        m = re.match(r"Thread \".*\" \(\d+\), (\d+)% CPU(, likely waiting for Python's lock)?:",
                     block)
        if not m or int(m.group(1)) < BUSY * 100:
            continue
        if m.group(2):
            waited = True
        elif int(m.group(1)) >= best:
            best, where = int(m.group(1)), _where(block)
    if where is None:
        return "busy-waiting" if waited else "idle"
    return "busy-thread" + (f"@{where}" if where else "")


# a PC short of memory (hangwatch._pc_memory): `mem-80` / `mem-90` from 80% in use, and
# `paging` when the app page-faulted at least this fast while stuck (swapped to disk)
MEM_HIGH = 80
PAGING_PER_S = 2000


def _memory(window: str) -> list[str]:
    out = []
    m = re.search(r"^PC memory in use: (\d+)%", window, re.M)
    if m and int(m.group(1)) >= MEM_HIGH:
        out.append(f"mem-{min(int(m.group(1)), 99) // 10 * 10}")
    m = re.search(r"^Page faults: (\d+)/s", window, re.M)
    if m and int(m.group(1)) >= PAGING_PER_S:
        out.append("paging")
    return out


def app_use(window: str) -> dict:
    """The app's own memory in a report (hangwatch.app_use), in MB: then (`app_mb`), how
    much of it was in RAM (`app_ram_mb`) and, for a freeze, once started (`app_start_mb`);
    its open `handles` and `threads` (`py_threads` of them Python's), and the memory
    Windows had left for any app (`left_mb`). Only what the report has."""
    out = {}
    for pattern, keys in (
            (r"^App memory: (\d+) MB(?:, (\d+) MB of it in RAM)?", ("app_mb", "app_ram_mb")),
            (r"^App memory once started: (\d+) MB", ("app_start_mb",)),
            (r"^App handles: (\d+), threads: (\d+)(?:, (\d+) of them Python's)?",
             ("handles", "threads", "py_threads")),
            (r"^Memory left on the PC: (\d+) MB", ("left_mb",))):
        m = re.search(pattern, window, re.M)
        if m:
            out.update({k: int(v) for k, v in zip(keys, m.groups()) if v is not None})
    return out


def _freeze_attrs(head: str, window: str, others: str) -> dict:
    """What a freeze report says: where it was stuck (place), the library call it was
    stuck in, how long, who was busy and how full the PC's memory was. Each only when
    the report has it."""
    busy = _busy(window, others)
    who, _, at = busy.removeprefix("busy-").partition("@")
    mem = _memory(window)
    return {**place(_frames(window)), "stuck_in": _blocked_in(window),
            "in_dialog": IN_DIALOG_MARK in window,
            "all_held": ALL_HELD_MARK in window,   # the whole app, not the window alone
            "gc_sweep": GC_SWEEP_MARK in window,   # uigc's deep sweep ran meanwhile...
            "gc_sweep_s": _gc_sweep_s(window),     # ...for this long: it held it, or not
            "no_cpu": NO_CPU_MARK in window,       # nobody was busy: Windows wasn't running it
            "paused": PAUSED_MARK in window,       # nothing of the app ran, Python or not
            "windows_held": WINDOWS_HELD_MARK in window,   # every program's windows, not ours
            "modern_standby": STANDBY_MARK in window,
            "just_woke": AWOKE_MARK in window,
            "native": _native(window),             # the files the window was in
            "native_call": _native_call(window),   # the Windows call it waited in
            "lock_wait_ms": _lock_wait_ms(window),   # other threads kept Python's lock
            "screen_changes": _screen_changes(window),   # Windows was busy changing the screens
            "lasted": _lasted(head).removeprefix("lasted-"), "lasted_s": _lasted_s(head),
            "busy": who, "busy_at": at, "trace": text_trace(window), "thread": "MainThread",
            "memory": next((int(m[4:]) for m in mem if m.startswith("mem-")), None),
            "paging": "paging" in mem, **app_use(window)}


def _error_type(stack: str) -> str:
    """`KeyError` from the traceback's last line: the type only, never its message
    (a message can hold a path, a device or a user name)."""
    frames = list(_ANY_FRAME.finditer(stack))
    if not frames:
        # an exception that was never raised (no traceback: Python prints only its
        # last line, under the report's Error heading), else nothing could be read
        heading = re.search(r"^Error\n-----\n", stack, re.M)
        if not heading:
            return ""
        lines = [ln for ln in stack[heading.end():].splitlines()
                 if ln.strip() and not ln[:1].isspace()]
        m = _BARE_TYPE.match(lines[-1]) if lines else None
        return m.group(1).rsplit(".", 1)[-1] if m else ""
    for line in stack[frames[-1].end():].splitlines()[1:]:
        if line.strip() and not line[:1].isspace():   # past the frame's code lines
            m = _ERROR_TYPE.match(line)
            name = m.group(1).rsplit(".", 1)[-1] if m else ""
            return name if len(name) <= 40 else ""
    return ""


def _report_event(path: Path, at: float | None = None) -> dict | None:
    """The event for a saved report (applog.py): `crash`, `error` or `freeze`, with the
    version that saved it and what its stack shows. `at`: when it was saved."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read(64_000)
    except OSError:
        return None
    head = text[:600]
    if head.startswith("Onion Board ended without closing"):   # exitwatch.py: counted
        return None                                        # as unclean_exit already
    if not head.startswith("Onion Board "):
        # empty or cut short: a copy ended while writing it (reports are written whole
        # since, applog._save). Nothing in it to count, and the reader's own version
        # with no type or place was a blank error/<version> row
        return None
    m = re.search(rf"^Version:\s*({VERSION_RE})\s*$", head, re.M)
    ver = m.group(1) if m else __version__
    # the stack only: never the log lines saved below it
    stack = re.split(r"^Last \d+ log lines\s*$", text, maxsplit=1, flags=re.M)[0]
    stack = stack.split("\n\n", 1)[-1]
    # a freeze: the window's own stack; the other threads hangwatch.py adds only say
    # which one was busy
    stack, *others = re.split(r"^Other threads\s*$", stack, maxsplit=1, flags=re.M)
    if "froze for" in head.split("\n", 1)[0]:
        return event("freeze", at=at, version=ver, **_freeze_attrs(head, stack, "".join(others)))
    kind = "crash" if re.search(r"^Fatal:", head, re.M) else "error"
    attrs = {**_error_attrs(stack, report_thread(head)), **app_use(text.split("\n\n", 1)[0])}
    if not attrs["type"] and not attrs.get("file"):
        attrs["type"] = UNREAD_TYPE   # never a blank error/<version>: say it wasn't read
    return event(kind, at=at, version=ver, **attrs)


def _error_attrs(stack: str, thread: str = "") -> dict:
    """The error's type, where it happened (place) and the library function it was raised
    in, which tell apart errors that end on the same line of ours, then its whole stack,
    thread and the exceptions that led to it (usagetrace.text_attrs)."""
    return {"type": _error_type(stack), **place(_frames(stack)), "raised_in": _blocked_in(stack),
            **text_attrs(stack, thread)}


def problems(app_dir: Path, since: float,
             skipped: list[int] | None = None) -> tuple[list[dict], float]:
    """Events for the crash / freeze reports saved in app_dir after `since` (a file
    time), and the newest such time. Only the kind and version are read out. Past
    MAX_PROBLEMS the rest aren't read: how many is added to `skipped`."""
    from soundboard.core.diagnostics.applog import REPORTS_DIR
    out, newest, over = [], since, 0
    try:
        files = sorted((f.stat().st_mtime, f.name, f)
                       for f in (app_dir / REPORTS_DIR).glob("crash-*.txt"))
    except OSError:
        return [], since
    for mtime, _name, f in files:
        if mtime <= since:
            continue
        newest = max(newest, mtime)
        if len(out) >= MAX_PROBLEMS:
            over += 1
            continue
        ev = _report_event(f, mtime)
        if ev:
            # saved before this run began (no place in it), since the last one did: its
            if "seq" not in ev and _last[0] and mtime >= _last[1]:
                ev["from_run"] = _last[0]
            out.append(ev)
    if skipped is not None:
        skipped.append(over)
    return out, newest


def mark_running(app_dir: Path) -> dict | None:
    """At start: note that the app is running. Returns an `unclean_exit` event when the
    last run never got to mark_stopped (it crashed hard, was ended in Task Manager, or
    the PC lost power), else None."""
    path = app_dir / RUNNING
    found = None
    try:
        old = path.read_text(encoding="utf-8").strip()
        if re.fullmatch(VERSION_RE, old):
            found = event("unclean_exit", version=old)
    except OSError:
        pass
    try:
        path.write_text(__version__, encoding="utf-8")
    except OSError:
        pass
    return found


def mark_stopped(app_dir: Path) -> None:
    """At a real quit (MainWindow.shutdown, also when Windows ends the session)."""
    try:
        (app_dir / RUNNING).unlink(missing_ok=True)
    except OSError:
        pass


def _prev_log_error(prev_log: str) -> str:
    """If the previous run's log tail contains an unhandled Python traceback in our own
    code, return `ExcType@soundboard/x.py:N` (never the message), else ""."""
    if not prev_log or "Traceback (most recent call last):" not in prev_log:
        return ""
    tail = prev_log.rsplit("Traceback (most recent call last):", 1)[-1]
    frames = _ours(tail)
    if not frames:
        return ""
    for line in reversed(tail.splitlines()):
        s = line.strip()
        if not s or s.startswith("File ") or line.startswith((" ", "\t")):
            continue
        m = _BARE_TYPE.match(s)
        if m:
            err_type = m.group(1).rsplit(".", 1)[-1]
            return f"{err_type}@{frames[-1]}"
        break
    return ""


def startup_failed(app_dir: Path, version: str, pid: int = 0, native: str = "",
                   started: float = 0.0, why: str = "", state: dict | None = None,
                   stall: str = "", file: str = "") -> dict | None:
    """A `startup_failed` event for a run that died before it started (bootmark.py's
    breadcrumb was left behind): a crash while Qt or a module loaded, which left no
    report and no running.txt. Adds what ended it when it's known -- a Python error,
    Qt's fatal message, the native stacks faulthandler caught, Windows' own error for
    that process, startup-stall.txt, or a traceback in the previous log -- as names and
    our own file:line only, never a message. None (nothing to count) when it left no
    trace and Windows started again since the breadcrumb was left at `started`: the PC
    was shut down or lost power while the app loaded. Runs wevtutil (call it off the UI
    thread).

    `why`: what the breadcrumb itself says (bootmark.previous_why): the Python error
    that ended the start (`AttributeError@soundboard/core/app.py:650`), else how far it
    got (`stage-window`). With nothing else to go on that's the detail, and with not even
    that, `no-trace`: never a blank startup-failed/<version>."""
    from soundboard.core.startup import bootmark
    from soundboard.core.diagnostics import exitwatch
    if why and not why.startswith(bootmark.STAGE_PREFIX):   # it died of a Python error
        return event("startup_failed", version=version, detail=why, file=file)
    if isinstance(state, dict) and isinstance(state.get("qt_fatal"), dict):
        qt_attrs = exitwatch.qt_fatal_attrs(state)
        where = qt_attrs.get("qt_where", "")
        detail = f"qt-fatal@{where}" if where else "qt-fatal"
        return event("startup_failed", version=version, detail=detail, **qt_attrs)
    events = exitwatch.windows_events(pid) if pid else []
    tag = exitwatch.native_tag(native, events)
    if tag:
        return event("startup_failed", version=version, detail=tag)
    for ev in events:
        if ev["kind"] == "windows-error":
            return event("startup_failed", version=version,
                         detail="@".join(p for p in (ev["code"], ev["module"]) if p))
    if any(ev["kind"] == "not-responding" for ev in events):
        return event("startup_failed", version=version, detail="not-responding")
    if started and max(exitwatch.boot_time(), exitwatch.logon_time()) > started:
        return None   # like an unclean exit's pc-restarted: not the app's problem
    # nothing says what ended it: would Windows have logged a crash, and how soon after was
    # the app opened again (someone who ended it by hand does that at once)
    more: dict = {"crash_log": exitwatch.crash_log()}
    if started and (again := time.time() - since_start() - started) >= 0:
        more["again_s"] = min(int(again), 86400)
    frame = bootmark.stall_frame(stall)
    if frame:
        return event("startup_failed", version=version, detail=f"stalled@{frame}", **more)
    log_err = _prev_log_error(exitwatch._prev_log(Path(app_dir)))
    if log_err:
        return event("startup_failed", version=version, detail=log_err, **more)
    return event("startup_failed", version=version, detail=why or NO_TRACE, **more)


NO_TRACE = "no-trace"   # a start that died leaving nothing that says why (an older breadcrumb)
