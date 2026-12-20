"""sounds.shrink run for the window: its progress and end as Qt signals on the UI
thread, and the sounds pointed at a new file (Song.wav -> Song.mp3) there too, with the
settings saved, before the old file goes to the Recycle Bin.

Used by Settings > Storage's "Shrink sounds I already have" and the "Your library is
full" pop-up's small MP3 (one sound, at the Small quality)."""
from __future__ import annotations

import logging
from PySide6.QtCore import QObject, Qt, Signal

from soundboard.sounds.config import SoundMeta

log = logging.getLogger(__name__)


class ShrinkRun(QObject):
    """Shrinks `metas` (or `cands` already found) on a background thread. `quality`:
    an MP3 quality key, or None for the picked Sound quality. Signals come on the UI
    thread: `progress(fraction)`, then `done(outcome)` once."""

    progress = Signal(float)
    done = Signal(object)
    _repoint = Signal(str, str)   # (from the worker, waited for)
    _moved = Signal(float)
    _ended = Signal(object)

    def __init__(self, mw, metas: list[SoundMeta] | None = None, *, cands=None,
                 quality: str | None = None, parent: QObject | None = None):
        super().__init__(parent)
        from soundboard.sounds.storage import shrink
        self.mw = mw
        self.cands = cands if cands is not None else shrink.find(metas or [], quality=quality)
        self._repoint.connect(self._point, Qt.ConnectionType.BlockingQueuedConnection)
        self._moved.connect(self.progress)
        self._ended.connect(self._finish)
        self.shrinker = shrink.Shrinker(self.cands, self._repoint.emit,
                                        progress=self._moved.emit, done=self._ended.emit,
                                        quality=quality,
                                        hold=lambda ids: mw.lockctl.hold(
                                            lambda: ids) is not None,
                                        free=mw.lockctl.free)

    def start(self) -> None:
        from soundboard.sounds.storage import shrink
        log.info("shrink: %d sound(s) at %s quality, frees about %d MB", len(self.cands),
                 self.shrinker.quality or "the picked",
                 shrink.room_saved(self.cands) // 1_000_000)
        if not self.cands:   # nothing it would shrink: done at once, as an empty run
            self._finish(shrink.Outcome())
            return
        self.shrinker.start()

    def cancel(self) -> None:
        log.info("shrink: cancel pressed")
        self.shrinker.cancel()

    def _point(self, old: str, new: str) -> None:
        from soundboard.sounds.storage import shrink
        shrink.repoint_sounds(self.mw.cfg.sounds, old, new)
        removed = getattr(getattr(self.mw, "rmctl", None), "_removed", ())
        shrink.repoint_sounds([m for m, _i, _d in removed], old, new)   # Undo-able ones
        self.mw._save_now()
        saver = getattr(self.mw, "_saver", None)
        if saver is not None:
            saver.flush(5.0)   # on disk before the old file goes (shrink.Shrinker)

    def _finish(self, outcome) -> None:
        log.info("shrink: %s, %d sound(s) smaller, %d MB freed",
                 "cancelled" if outcome.cancelled else "done", outcome.shrunk,
                 outcome.saved // 1_000_000)
        self.done.emit(outcome)
