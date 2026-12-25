"""Keeping a recording or an edit as a saved clip (Apps tab) or a recording (Voice tab)
without the window standing still: an hour of sound takes 16 s or more to read back, trim
and encode, longer on a slow drive.

`keep` hands it to a worker, one clip after another. A save that takes a moment says
"Saving the clip…" in the window's corner until the clip is really in its list. It belongs
to the app, not to the tab it came from: switching that tab off doesn't stop it, and
quitting waits for it (`finish`)."""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

import numpy as np
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QWidget

from soundboard.core.diagnostics import errors
from soundboard.i18n import _
from soundboard.sounds.clips.clipshelf import Clip, Shelf
from soundboard.ui.kit import busy, toast, worker

log = logging.getLogger(__name__)

SAY_MS = 400        # a save longer than this says so (most are done sooner)
KEY = "keep-clip"   # its card
QUIT_MOST_S = 300.0   # a quit waits this long for them; a drive that never answers ends it

_turn = threading.Lock()   # one at a time: an hour of sound is 1.4 GB in memory


class _Save:
    def __init__(self, window: QWidget, done: Callable[[Clip | None, str], None]):
        self.window, self.done = window, done
        self.job: worker.Job | None = None


class _Answers(QObject):
    ready = Signal(object, object, str)   # its _Save, the clip (None: none), why not ("")


_saves: list[_Save] = []   # still going (the window's thread only)
_answers: _Answers | None = None


def keep(window: QWidget, shelf: Shelf, audio: Callable[[], np.ndarray], name: str, src: str,
         done: Callable[[Clip | None, str], None]):
    """Save what `audio()` gives (called on the worker) in `shelf`. `done(clip, error)` is
    called on the window's thread: the clip, or None with why it couldn't be saved ("" if
    there was no sound in it). Whoever asked may be gone by then: `done` has to look."""
    global _answers
    if _answers is None:
        _answers = _Answers()
        # (queued: never before `keep` has returned, not even with no memory for a thread)
        _answers.ready.connect(_finished, Qt.ConnectionType.QueuedConnection)
    save, made = _Save(window, done), time.time()

    def work():
        with _turn:
            data = audio()
            return save, shelf.add(data, name, src, made) if len(data) else None, ""
    _saves.append(save)
    QTimer.singleShot(SAY_MS, lambda: _say(save))
    save.job = worker.run(work, _answers.ready, "keep-clip",
                          error=lambda e: (save, None, errors.plain(e)))


def _say(save: _Save):
    if save in _saves:
        busy.toast(save.window, _("Saving the clip…"), "busy", key=KEY, on_window=True)


def _finished(save: _Save, clip: Clip | None, error: str):
    _saves.remove(save)
    if not any(s.window is save.window for s in _saves):
        toast.close(save.window, KEY)
    save.done(clip, error)


def finish():
    """Quitting: the clips still being saved get in first. Not one of quitclock's polite
    waits: it's the user's recording."""
    end = time.monotonic() + QUIT_MOST_S
    for save in _saves:
        if save.job is not None:
            save.job.join(max(0.0, end - time.monotonic()))
            if save.job.is_alive():
                log.warning("quitting without a clip that's still being saved")
