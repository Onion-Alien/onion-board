"""Sounds whose own file is being written, replaced or moved (MainWindow.lockctl): none of
them plays until that's done, from a pad, a hotkey, the player, the queue, the control API
or a preview. What plays of one stops as its lock starts, its pad says "saving…", and a
press of it says why nothing plays.

Whoever works on a file locks its sounds first and unlocks them in a ``finally``: Edit
sound's Save over the original (EditControl), Shrink (ShrinkRun) and the sound moves
(MoveControl). Everything here runs on the UI thread but hold and free, which are for the
thread that does the work."""
from __future__ import annotations

import html
import threading
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

from PySide6.QtCore import Signal

from soundboard.i18n import _
from soundboard.sounds.decode import stream
from soundboard.ui.window.controller import Controller

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow


class LockControl(Controller):
    _asked = Signal(object, object, object)   # hold's: which, its answer, answered
    _freed = Signal(object)

    def __init__(self, mw: MainWindow):
        super().__init__(mw)
        self._locked: set[str] = set()
        self._asked.connect(self._answer)
        self._freed.connect(self.unlock)

    # ---- from a working thread
    def hold(self, which: Callable[[], Iterable[str]]) -> list[str] | None:
        """Lock the sounds `which` names (called on the UI thread) and wait till they are:
        their ids, to free after. None: one is locked already, or the app closes."""
        got: list[list[str] | None] = []
        answered = threading.Event()
        self._asked.emit(which, got, answered)
        while not answered.wait(0.1):
            if self.mw._shut_down:   # (the window waits for this thread, not the reverse)
                return None
        return got[0] if got else None

    def free(self, sids: Iterable[str]) -> None:
        self._freed.emit(list(sids))

    def _answer(self, which, got: list, answered: threading.Event) -> None:
        try:
            sids = list(which())
            got.append(sids if self.lock(sids) else None)
        finally:
            answered.set()

    # ---- on the UI thread
    def locked(self, sid: str) -> bool:
        return sid in self._locked

    def refuse(self, sid: str) -> bool:
        """Play or Edit pressed on `sid`: True, and said so, when its file is busy."""
        if sid not in self._locked:
            return False
        m = self.mw.meta(sid)
        self.mw.toast(_("“{name}” is being saved. Try again in a moment.",
                        name=html.escape(m.name if m is not None else "?")),
                      "warn", key="file-busy")
        return True

    def lock(self, sids: Iterable[str], let_go: bool = True) -> bool:
        """Lock all of `sids`, or none: False, when one is locked already (something else
        works on its file). `let_go`: a long sound, which plays from its file, closes it
        too (unlock reads it in again)."""
        sids = list(sids)
        if any(s in self._locked for s in sids):
            return False
        mw = self.mw
        self._locked.update(sids)
        try:
            mw.engine.lock_sounds(self._locked)
            for sid in sids:
                mw.playctl.drop_pending(sid)   # pressed a moment ago: it doesn't start either
                mw.playctl.preview_pad(sid, stop=True)
                if let_go:
                    self.let_go(sid)
                self._show(sid)
        except BaseException:
            self.unlock(sids)
            raise
        mw.tickctl._wake()
        return True

    def let_go(self, sid: str) -> None:
        """Close the file of a long sound, which plays from it: for everything that reads
        it, like its waveform for Edit sound."""
        mw = self.mw
        if stream.is_stream(mw.audio.get(sid)):
            del mw.audio[sid]
            mw.engine.forget(sid)
        m = mw.meta(sid)
        if m is not None and m.file:
            stream.shut_file(m.file)

    def unlock(self, sids: Iterable[str]) -> None:
        mw = self.mw
        sids = [s for s in sids if s in self._locked]
        self._locked.difference_update(sids)
        mw.engine.lock_sounds(self._locked)
        load = False
        for sid in sids:
            if (mw.meta(sid) is not None and sid not in mw.audio
                    and sid not in mw.cachectl.sleeping and mw.editctl.rendering(sid) is None
                    and sid not in mw.soundctl._loading):
                load = True   # (let go of: from its file as it is now)
                if (p := mw.pads.get(sid)) is not None:
                    p.state = "loading"
            self._show(sid)
        if load:
            mw.soundctl._load_all()

    def _show(self, sid: str) -> None:
        p = self.mw.pads.get(sid)
        if p is not None:
            p.set_saving(sid in self._locked)
