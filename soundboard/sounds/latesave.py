"""Small lists saved from any thread, the window's too, without ever waiting: which pads came
from a video (boards/videos.py), your clip voices (speech/ai/clipvoices.py).

Windows refuses to replace a file another program has open (an antivirus, a backup). save()
tries at once. Refused, the new text is kept here, a thread tries again, and closing the app
tries once more (flush). Till it's written the file is out of date: read waiting() first."""
from __future__ import annotations

import _thread
import logging
import threading
import time
from pathlib import Path

from soundboard.win import filelock

log = logging.getLogger(__name__)

RETRY_S = 60.0        # the thread gives up after this; the text is still kept, for the next save
PAUSE_S = 0.1         # between its tries, doubled each time...
PAUSE_MAX_S = 2.0     # ...up to this
QUIT_WAIT_S = 4.0     # closing the app waits this long for a file (as config.json's save does)

_lock = threading.Lock()   # one write at a time, so an older text never lands on a newer one
_waiting: dict[Path, str] = {}   # the newest text of each file Windows refused
_until = 0.0
_retrying = False


def save(path: Path, text: str) -> None:
    """Write `text` as `path`, now or as soon as Windows lets it. Raises OSError for anything
    but a refusal (a full disk): then nothing is kept."""
    global _until, _retrying
    with _lock:
        try:
            _write(path, text)
        except PermissionError:
            log.info("%s is in use: saving it in a moment", path.name)
            _waiting[path] = text
            _until = time.monotonic() + RETRY_S
            if not _retrying:
                _retrying = True
                _thread.start_new_thread(_retry, ())   # (Thread.start waits for it to run)
        else:
            _waiting.pop(path, None)


def waiting(path: Path) -> str | None:
    """What `path` should say but doesn't yet; None when the file itself is right."""
    with _lock:
        return _waiting.get(path)


def flush(wait_s: float = QUIT_WAIT_S) -> bool:
    """The app is closing: write what's waiting, trying for up to `wait_s`. True when it is."""
    end = time.monotonic() + wait_s
    while not _try_all():
        if time.monotonic() >= end:
            _say_lost()
            return False
        time.sleep(0.05)
    return True


def _retry() -> None:
    global _retrying
    pause = PAUSE_S
    while True:
        time.sleep(pause)
        pause = min(pause * 2, PAUSE_MAX_S)
        _try_all()
        with _lock:
            if not _waiting or time.monotonic() >= _until:
                _retrying = False
                break
    _say_lost()


def _try_all() -> bool:
    """Try each waiting file once. True when none is left."""
    with _lock:
        for path, text in list(_waiting.items()):
            try:
                _write(path, text)
            except OSError:
                continue
            del _waiting[path]
        return not _waiting


def _say_lost() -> None:
    with _lock:
        left = list(_waiting)
    for path in left:
        log.warning("couldn't save %s, in use by: %s", path,
                    ", ".join(filelock.holders(path)) or "unknown")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:   # (held too: the next try writes over it)
            pass
        raise
