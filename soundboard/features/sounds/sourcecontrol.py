"""Details → Delete info (MainWindow.srcctl): where a sound came from goes from its
settings at once, and from the tags of its file on a worker. The file can be playing (a
long sound plays from it), so its sounds are held while it's replaced (LockControl). When
the file can't be changed, the info comes back and it says why: nobody is told it's gone
while it's still in there."""
from __future__ import annotations

import html
import logging
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Signal

from soundboard.core.diagnostics import errors
from soundboard.i18n import _
from soundboard.sounds.soundfiles import origintag
from soundboard.sounds.decode import stream
from soundboard.sounds.config import SoundMeta
from soundboard.ui.kit import worker
from soundboard.ui.window.controller import Controller

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

log = logging.getLogger(__name__)
BUSY_S = 60.0   # how long something else may be working on the file (an edit being saved)


class SourceControl(Controller):
    cleared = Signal(str, object, str)   # sound id, what it was, why not ("": it's gone)

    def __init__(self, mw: MainWindow):
        super().__init__(mw)
        self.cleared.connect(self._cleared)

    def forget(self, m: SoundMeta, was: dict) -> None:
        """Delete info was confirmed: `m` has none now, `was` is what it had."""
        self.mw._save_now()
        sid = m.id
        worker.start(lambda: (sid, was, self._clear(sid, m.file)), self.cleared,
                     "clear-source", owner=self,
                     error=lambda e: (sid, was, errors.plain(e)))

    def _clear(self, sid: str, file: str) -> str:
        """(The worker) Take it out of the file; "" or why it's still there."""
        if not origintag.can_hold(file):
            return ""
        at = [file]
        until = time.monotonic() + BUSY_S

        def which() -> list[str]:   # (on the UI thread) the sounds that mustn't play now
            mw, m = self.mw, self.mw.meta(sid)
            at[0] = m.file if m is not None else file
            key = os.path.normcase(at[0])
            same = [o.id for o in mw.cfg.sounds if o.file and os.path.normcase(o.file) == key]
            if any(stream.is_stream(mw.audio.get(i)) or mw.lockctl.locked(i) for i in same):
                return same
            return []   # short ones play from memory: they play on

        if not origintag.read(file) and Path(file).is_file():
            return ""
        while (held := self.mw.lockctl.hold(which)) is None:
            if self.mw._shut_down or time.monotonic() > until:
                return "something else is working on it"
            time.sleep(0.2)
        try:
            origintag.write(at[0], {}, 4.0)
        except FileNotFoundError:
            pass   # removed meanwhile
        finally:
            self.mw.lockctl.free(held)
        return ""

    def _cleared(self, sid: str, was: dict, why: str) -> None:
        if not why:
            return
        log.warning("couldn't clear where %s came from: %s", sid, why)
        m = self.mw.meta(sid)
        if m is None:
            return
        if not m.source:
            m.source = was
            self.mw._save_now()
        self.mw.toast(_("The info is still in “{name}”: its file couldn't be changed. "
                        "Close any program that uses it and try again.",
                        name=html.escape(m.name)), "warn")
