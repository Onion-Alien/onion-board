"""The app's own warnings and errors as usage count events (usage.py): `log.warning` and
`log.error`, and `run.start` / `run.end` so a run's events can be read together.

A log line's text never leaves this PC: not its message, not the message's arguments
(they can hold paths, sound names, device names). An event says which logger, and for our
own code the file, line and function, plus the error's type, its whole stack (usagetrace.py:
library frames as module and function, never a path) and the exceptions that led to it when
it carried one, and a system error's number (`errno`, `win_error`). A line can add words of
ours (`extra={"why": word}`: only EXTRA's), and for a sound device that doesn't open the
error's number (for a file, `kind`: its ending, never its name). Every line says the thread
it came from.
The line about a native error that was caught says which (`native`) and its stack.
One of Qt's own messages is a fixed word for what it was about (qtsaid.py) and the line of
ours that was running. Anything else logged (add-ons, libraries) is its logger's name and
thread.

The same place again only adds to a count, so a loop is one line, and a run counts at most
MAX_PLACES different ones. Only a `log.error` makes a send of its own; the rest wait for
one that's going anyway (the daily count, a close), since a send per start for a common
warning would be a lot of sends. Only an installed copy with the count on sends any of it."""
from __future__ import annotations

import logging
import re
import time

from engine.playback import openwhy
from soundboard.core.diagnostics import qtsaid
from soundboard.core.reports.usageevents import (LOG_ERROR, LOG_WARNING, RUN_END, RUN_START,
                                                 context, event, place)
from soundboard.core.reports.usagenames import DL_FAILS
from soundboard.core.reports.usagereports import _OUR_FILE, _tb_frames, app_use
from soundboard.core.reports.usagetrace import exc_trace, thread_tag
from soundboard.core.reports.usagetags import open_bucket

MAX_PLACES = 20   # different places per run: fewer than a send's MAX_PROBLEMS, so reports fit
OUR_LOGGERS = ("crash",)   # ours besides soundboard.* and engine.*
# the words a line may add, each from its own fixed list
EXTRA = {
    # a hotkey that doesn't work (winkeys); a sound device that doesn't open (openwhy, with
    # its `dev` and the error's number, `code`); how one stopped (enginedevices): it ended
    # the stream, it's open but asks for nothing, or it never once did; a file that wasn't
    # imported or didn't load (importreport.why_word, with its `kind`); a voice's
    # recordings that didn't download (critters._why: a download's reasons); Clean mic's
    # Strong going back to Normal (deepfilter.ERROR_WHY); the hotkey thread's messages
    # failing (winkeys._get_failed); a line the computer voice couldn't speak
    # (tts.why_failed, with its `reader`)
    "why": frozenset(("unreadable", "windows", "stopped", "silent", "never",
                      "locked", "no-access", "cloud", "gone", "disk-full", "system", "empty",
                      "no-ffmpeg", "ffmpeg-broken", "no-audio", "not-sound", "damaged",
                      "timeout", "no-dsp", "memory", "switched-off", "other",
                      "not-installed", "no-start", "too-slow", "no-answer",
                      "rewritten", "refused", "no-queue", "no-drive",
                      "no-voice", "voice-error", "updating", "too-old", "server-off",
                      "server-error", "script"))
           | openwhy.WHYS | frozenset(DL_FAILS),
    # the kind of file: its ending when it's one of these, else "other" ("none" without one)
    "kind": frozenset(("wav mp3 ogg oga opus flac m4a m4b m4r aac wma aiff aif aifc webm weba "
                       "mp4 m4v mkv mka mov avi wmv flv mpg mpeg ts 3gp amr mp2 ac3 dts au caf "
                       "mid midi m3u m3u8 pls wpl lnk url txt htm html pdf jpg jpeg png gif webp "
                       "exe zip rar 7z part crdownload none other").split()),
    # what reads the computer voice's lines: Windows' voices by PowerShell or our own helper,
    # a voice of the user's own (its server, its program, or not found), a language's voice,
    # one from the list, one made from a clip
    "reader": frozenset(("powershell", "direct", "server", "program", "custom", "language",
                         "computer", "clip")),
    "dev": openwhy.DEVS,
    "mic_setup": frozenset(("none", "recent", "earlier")),
    # ...what it plays with instead, or how a mic opened after all, and how a mic that
    # didn't open in our format is listed (openwhy.listed_as)
    "way": frozenset((*openwhy.WAYS.values(), openwhy.OWN_CHANNELS)),
    "channels": frozenset(openwhy.CHANNELS),
    "rate": openwhy.RATES,
    "api": frozenset((*openwhy.APIS.values(), "other")),
    "lane": frozenset(("main", "mon", "mic", "obs", "copy")),   # which of our streams
    "after": frozenset(("slept", "held")),   # the PC slept, or the app stood still, just before
    # what our other sound devices did when that one stopped (enginedevices._others)
    "others": frozenset(("silent", "playing", "none")),
    "work": frozenset(("reopen", "rescan", "open", "pick", "close", "other")),   # a device job
    "took": frozenset(("under-5s", "5-15s", "15s-plus")),   # ...and how long
}
# a native error someone caught (exitwatch.caught_attrs), as `native`: faulthandler's names
# and exitwatch's for Windows' codes, or the code itself
NATIVE = re.compile(r"access-violation|float-divide-by-zero|float-overflow|int-divide-by-zero"
                    r"|integer-overflow|page-error|stack-overflow|fast-fail|heap-corruption"
                    r"|breakpoint|illegal-instruction|divide-by-zero|cpp-exception|assertion"
                    r"|abort|0x[0-9a-f]{8}")
_FRAME = re.compile(r"(?:[\w./]{1,120}:\d{1,7}:[\w<>.?]{1,82}|<outside>|~\d{1,4})", re.ASCII)
MAX_CODE = 1 << 32   # an error's number (`code`): Windows' own are 32 bits
_LOGGER = re.compile(r"[A-Za-z_][\w.\-]{0,60}", re.ASCII)
_WORD = re.compile(r"[A-Za-z_<][\w<>.]{0,60}", re.ASCII)


def _ours(record: logging.LogRecord) -> bool:
    return record.name.startswith(("soundboard.", "engine.")) or record.name in OUR_LOGGERS


def _word(text: str) -> str:
    return text if _WORD.fullmatch(text or "") else ""


def _last_line(tb) -> tuple[str, int]:
    """Where a traceback ends, as applog._signature says it, without reading any file."""
    while tb.tb_next is not None:
        tb = tb.tb_next
    return tb.tb_frame.f_code.co_filename, tb.tb_lineno


def _qt(record: logging.LogRecord) -> dict:
    """What applog's Qt handler worked out about Qt's message: its word (one of qtsaid's)
    and the line of ours that was running."""
    said, at = getattr(record, "said", None), getattr(record, "at", None)
    if not (isinstance(said, str) and said in qtsaid.WORDS):
        return {}
    found = _OUR_FILE.fullmatch(at[0]) if at else None
    if not (at and found):
        return {"said": said}
    return {"said": said, "file": at[0], "line": at[1], "func": _word(at[2])}


def _read(record: logging.LogRecord) -> tuple[dict, tuple | None]:
    """What an event may say about a log line, and the error's (type, last file, last line)
    for _covered. Never reads the record's message or arguments."""
    attrs: dict = {"logger": record.name if _LOGGER.fullmatch(record.name) else "other",
                   "thread": thread_tag(record.threadName)}
    if record.name == "qt":
        attrs.update(_qt(record))
        window = getattr(record, "qt_window", None)
        if (attrs.get("said") == "window-size" and isinstance(window, str)
                and window in qtsaid.WINDOWS):
            attrs["window"] = window
    if not _ours(record):
        return attrs, None
    found = _OUR_FILE.search(record.pathname.replace(chr(92), "/"))
    if found:
        attrs.update(file=found.group(0), line=record.lineno, func=_word(record.funcName))
    for key, words in EXTRA.items():
        word = getattr(record, key, None)
        if isinstance(word, str) and word in words:
            attrs[key] = word
    code = getattr(record, "code", None)
    if "why" in attrs and type(code) is int and code and abs(code) < MAX_CODE:
        attrs["code"] = code
    native, frames = getattr(record, "native", None), getattr(record, "native_trace", None)
    if isinstance(native, str) and NATIVE.fullmatch(native):
        attrs["native"] = native
        if frames and all(isinstance(f, str) and _FRAME.fullmatch(f) for f in frames):
            attrs["trace"] = list(frames)
    exc = record.exc_info
    if not (exc and exc[0]):
        return attrs, None
    attrs["type"] = _word(exc[0].__name__)
    if isinstance(exc[1], OSError):   # which one it was: a full disk, access denied...
        for key, num in (("errno", exc[1].errno),   # (`hr`: appcom.ComError's)
                         ("win_error", getattr(exc[1], "winerror", None)
                          or getattr(exc[1], "hr", None))):
            if type(num) is int and num:
                attrs[key] = num & 0xFFFFFFFF
    attrs.update(place(_tb_frames(exc[2])))
    attrs.update({k: v for k, v in exc_trace(exc[1]).items() if k != "thread"})
    use = getattr(record, "use", None)   # applog: the report it couldn't save had these
    if isinstance(use, str):
        attrs.update(app_use(use))
    return attrs, (exc[0].__name__, *(_last_line(exc[2]) if exc[2] is not None else ("", 0)))


def _memory_left() -> dict:
    """For a MemoryError: how much memory Windows still had for any app and how much this
    one used, in MB. The PC can have plenty of free RAM and none to give (`mem`)."""
    from soundboard.core.diagnostics import hangwatch
    left, own = hangwatch.memory_left(), hangwatch.own_memory()
    out = {} if left is None else {"left_mb": left >> 20}
    return out if own is None else {**out, "app_mb": own.private >> 20}


class _Counter(logging.Handler):
    """Counts log lines by place in memory. It can run on an audio callback and on any
    thread: nothing here waits, so it takes no lock (not even logging's own: see handle)
    and two threads racing can at worst lose a count."""

    def __init__(self):
        super().__init__(logging.WARNING)
        self.waiting: dict[str, dict] = {}   # since the last flush
        self.seen: set[str] = set()          # this run, for MAX_PLACES
        self.over = 0                        # lines past MAX_PLACES since the last flush

    def handle(self, record):   # Handler.handle would hold the handler's lock around emit
        self.emit(record)
        return True

    def emit(self, record):
        try:
            if getattr(record, "counted", False):   # applog.COUNTED
                return
            name = LOG_ERROR if record.levelno >= logging.ERROR else LOG_WARNING
            attrs, error = _read(record)
            if getattr(record, "unsaved", False):   # applog: no report to count it after all
                error = None
            key = f"{name} {attrs}"
            have = self.waiting.get(key)
            if have is not None:
                have["count"] += 1
            elif key in self.seen or len(self.seen) < MAX_PLACES:
                self.seen.add(key)
                one = {"name": name, "at": record.created, "count": 1,
                       "attrs": attrs, "error": error}
                self.waiting[key] = one
                # now, not at the flush: that can be hours later, with the PC's memory free
                # again. After it's kept: out of memory, these can fail too
                one["ctx"] = context()
                if attrs.get("type") == "MemoryError":
                    one["memory"] = _memory_left()
            else:
                self.over += 1
        except Exception:  # noqa: BLE001 - logging must never raise, and this can't log it
            pass


_counter: _Counter | None = None
_started = 0.0   # time.monotonic() at install
_run_start: dict | None = None   # waits like a warning does
_ended = False


def install() -> bool:
    """Start counting, for an installed copy only (usage.enabled: never from source or with
    ONIONBOARD_NO_STATS). Count me in and Offline mode are read at each flush, as they can
    change while it runs. True when it's on."""
    from soundboard.core.reports import usage
    global _counter, _started, _run_start, _ended
    if _counter is not None or not usage.enabled():
        return _counter is not None
    _started, _ended = time.monotonic(), False
    _run_start = event(RUN_START)
    _counter = _Counter()
    logging.getLogger().addHandler(_counter)
    return True


def _covered(one: dict) -> bool:
    """The same exception already counts: as a saved report (applog), a `warned` or a
    `failed` (usage). Otherwise a line logged on its way to one would count twice."""
    from soundboard.core.diagnostics import applog
    from soundboard.core.reports import usage
    if one["error"] is None:
        return False
    if one["error"] in applog._state.get("saved", ()):
        return True
    attrs = one["attrs"]
    if "file" not in attrs:
        return False
    mark = f"{attrs.get('type')}@{attrs['file']}:{attrs['line']}"
    return mark in usage._warned or any(mark in sent for sent in usage._failed)


def flush(cfg, closing: bool = False) -> None:
    """Hand what was counted to the next send (usage.note), on the thread about to ask for
    it. With the count off it's dropped: switching it on later never sends what happened
    meanwhile."""
    from soundboard.core.reports import usage
    global _run_start
    counter = _counter
    if counter is None:
        return
    if not usage.allowed():
        counter.waiting, counter.over, _run_start = {}, 0, None
        usage.timings()   # dropped too
        return
    if not (closing or usage.due(cfg.stats_sent or 0, time.time())
            or any(p["name"] == LOG_ERROR for p in list(counter.waiting.values()))):
        return
    places = list(counter.waiting.values())
    counter.waiting = {}
    over, counter.over = counter.over, 0
    if _run_start:
        usage.note(_run_start)
        _run_start = None
    for p in places:
        if not _covered(p):
            one = event(p["name"], at=p["at"], count=p["count"],
                        **{**p["attrs"], **p.get("memory", {})})
            if "ctx" in one and p.get("ctx"):
                one["ctx"] = p["ctx"]
            usage.note(one)
    for one in usage.timings():
        usage.note(one)
    if over:
        usage.note(event("problems_dropped", count=over))


def ended(cfg) -> None:
    """A clean quit: `run.end` with how long it ran, roughly, and all that waits, for
    usage.at_quit to send."""
    from soundboard.core.reports import usage
    global _ended
    if _counter is None or _ended:
        return
    _ended = True
    flush(cfg, closing=True)
    took = time.monotonic() - _started
    usage.note(event(RUN_END, lasted=open_bucket(took), lasted_s=int(took)))
