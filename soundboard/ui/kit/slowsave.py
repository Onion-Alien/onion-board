"""Saving something of the user's that can take seconds (a recording, a clip made into a
sound) without the window standing still, and without losing it when the app closes.

`start` hands it to a worker, one after another. One that takes a moment says "Saving the
clip…" in the window's corner until it's really saved. It belongs to the app, not to the tab
it came from: switching that tab off doesn't stop it. Quitting waits for it (`finish`), and
so does anything that has the app ended from outside (`after`)."""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QWidget

from soundboard.core.diagnostics import errors
from soundboard.i18n import _
from soundboard.ui.kit import busy, toast, worker

log = logging.getLogger(__name__)

SAY_MS = 400        # a save longer than this says so (most are done sooner)
KEY = "keep-clip"   # its card
QUIT_MOST_S = 300.0   # a quit waits this long for them; a drive that never answers ends it

_turn = threading.Lock()   # one at a time: an hour of sound is 1.4 GB in memory


class _Save:
    def __init__(self, window: QWidget, done: Callable[[Any, str], None]):
        self.window, self.done = window, done
        self.job: worker.Job | None = None
        self.out: Any = None
        self.error = ""

    def failed(self, e: BaseException) -> _Save:
        self.error = errors.plain(e)
        return self


class _Answers(QObject):
    ready = Signal(object)   # its _Save


_saves: list[_Save] = []   # still going (the window's thread only)
_after: list[Callable[[], object]] = []
_answers: _Answers | None = None


def start(window: QWidget, work: Callable[[], Any], done: Callable[[Any, str], None]):
    """Run `work()` on a worker, then `done(what it returned, "")` on the window's thread,
    or `done(None, why)` if it raised. Whoever asked may be gone by then: `done` has to
    look."""
    global _answers
    if _answers is None:
        _answers = _Answers()
        # (queued: never before `start` has returned, not even with no memory for a thread)
        _answers.ready.connect(_settle, Qt.ConnectionType.QueuedConnection)
    save = _Save(window, done)

    def run():
        with _turn:
            save.out = work()
        return save
    _saves.append(save)
    QTimer.singleShot(SAY_MS, lambda: _say(save))
    save.job = worker.run(run, _answers.ready, "slow-save", error=save.failed)


def _say(save: _Save):
    if save in _saves:
        busy.toast(save.window, _("Saving the clip…"), "busy", key=KEY, on_window=True)


def _settle(save: _Save):
    if save not in _saves:   # (a quit was waiting for it: told already)
        return
    _saves.remove(save)
    if not any(s.window is save.window for s in _saves):
        toast.close(save.window, KEY)
    try:
        save.done(save.out, save.error)
    finally:
        if not _saves:
            waiting, _after[:] = list(_after), []
            for then in waiting:
                QTimer.singleShot(0, then)


def after(then: Callable[[], object]) -> bool:
    """Call `then()` once nothing is being saved. False if nothing is: then it isn't
    called, so the caller goes on by itself."""
    if not _saves:
        return False
    _after.append(then)
    return True


def finish(say: Callable[[], object] | None = None) -> list[str]:
    """Quitting: what's still being saved gets in first, and is told as always. Not one of
    quitclock's polite waits: it's the user's recording. `say()` is called if it takes a
    moment. Returns why the ones that failed did."""
    _after.clear()
    began, why = time.monotonic(), []
    while _saves:
        # (looked at here, no event loop: the window is shut down already)
        for save in list(_saves):
            if save.job is not None and not save.job.is_alive():
                if save.error:
                    why.append(save.error)
                _settle(save)
        if not _saves:
            break
        took = time.monotonic() - began
        if took >= QUIT_MOST_S:
            log.warning("quitting without %d clips that are still being saved", len(_saves))
            break
        if say is not None and took * 1000 >= SAY_MS:
            say()
            say = None
        job = _saves[0].job
        if job is not None:
            job.join(0.05)
    return why
