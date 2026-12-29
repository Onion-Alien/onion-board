"""Long sounds' renders in the cache, kept to their size, in the main window
(soundboard.sounds.storage.cachelimit says why).

Long sounds play straight from their own files (soundboard.sounds.decode.stream). One whose
changes a stream can't make is rendered into the cache instead, and those renders are
kept to cachelimit.CAP_BYTES between them: after each sound comes in, and while files are
added, `trim` packs the least lately played away again. A long sound without its render
is *asleep*: its pad looks ready, and a press renders it (`wake`) and plays it once it's
in, the way a press during the first load does (PlaybackControl.loaded). Release RAM
(`sleep_all`) puts every sound not in use to sleep the same way.

MainWindow makes one ``CacheControl`` (``MainWindow.cachectl``)."""
from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer, Signal

from soundboard.core.diagnostics import errors
from soundboard.sounds.storage import cachelimit
from soundboard.sounds.decode import stream
from soundboard.sounds.library import load_sound
from soundboard.ui.kit import worker
from soundboard.ui.window.controller import Controller
from soundboard.features.sounds.imports import importreport

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

log = logging.getLogger(__name__)

TRIM_MS = 2000    # a trim waits this long for more sounds to come in (a big import)
WAKE_WORKERS = 2  # max concurrent wake decodes so rapid presses don't spike private commit


class CacheControl(Controller):
    """Long sounds asleep (not rendered) and the cache kept to its size."""
    looked = Signal(object)   # cachelimit.usage of the long sounds' renders, for a trim

    def __init__(self, mw: MainWindow):
        super().__init__(mw)
        self.looked.connect(self._looked)
        self._looking = False   # a trim's worker is reading the files' sizes
        self.sleeping: set[str] = set()   # long sounds that a press reads in first
        self._trim_timer = QTimer(mw)
        self._trim_timer.setSingleShot(True)
        self._trim_timer.setInterval(TRIM_MS)
        self._trim_timer.timeout.connect(self.trim)
        self._wake_sem = threading.BoundedSemaphore(WAKE_WORKERS)

    # ------------------------------------------------------------------ state
    def sleeps(self, meta) -> bool:
        """Should this sound stay asleep at a load (long, not played from its file, and
        its render not in the cache)? Called from the load thread."""
        return (cachelimit.is_long(meta) and not stream.can_stream(meta)
                and not cachelimit.has_cache(meta))

    def playable(self, sid: str) -> bool:
        """Loaded, or asleep (a press wakes it), its file not busy: a queue or shuffle picks it."""
        return ((sid in self.mw.audio or sid in self.sleeping)
                and not self.mw.lockctl.locked(sid))

    def on_slept(self, sid: str):
        """The load left a long sound asleep: its pad is ready all the same."""
        mw = self.mw
        if sid in mw.audio or mw.meta(sid) is None:
            return
        self.sleeping.add(sid)
        p = mw.pads.get(sid)
        if p is not None:
            p.state = "ready"
            p.update()
        if sid in mw.playctl._wanted:   # pressed before the load got to it: read it in now
            mw.soundctl._loading.discard(sid)   # (the load's own mark, gone in a moment)
            self.wake(sid)

    def on_loaded(self, sid: str, data):
        if data is None:
            return
        self.sleeping.discard(sid)
        self.trim_soon()

    def used(self, sid: str):
        """A sound was played: its render is the last one a trim takes."""
        m = self.mw.meta(sid)
        if (m is not None and cachelimit.is_long(m)
                and not stream.is_stream(self.mw.audio.get(sid))):
            cachelimit.touch(sid)

    # ------------------------------------------------------------------ waking
    def wake(self, sid: str) -> bool:
        """Read an asleep sound in (a worker), its pad loading meanwhile, or try one that
        couldn't be loaded again (its drive is back, nothing holds it now). False if it's
        neither."""
        mw = self.mw
        m = mw.meta(sid)
        p = mw.pads.get(sid)
        failed = p is not None and p.state == "error" and sid not in mw.audio
        if m is None or not (failed or sid in self.sleeping):
            return False
        loading = mw.soundctl._loading
        if sid in loading:
            return True
        self.sleeping.discard(sid)
        loading.add(sid)
        if p is not None:
            p.state = "loading"
            p.update()

        def run():
            try:
                with self._wake_sem:
                    data = load_sound(m)
                    if cachelimit.is_long(m):   # (only long ones are ever trimmed)
                        cachelimit.touch(sid)
                    mw.engine.prepare(sid, data, pressed=True)
                mw.bridge.loaded.emit(sid, data, "")
            except Exception as e:  # noqa: BLE001
                log.warning("can't load %s: %s", m.file, e, extra=importreport.words(m.file, e))
                mw.soundctl.not_read(sid, e)
                mw.bridge.loaded.emit(sid, None, errors.plain(e))
            finally:
                loading.discard(sid)
        worker.run(run, name="wake")
        return True

    # ------------------------------------------------------------------ trimming
    def trim_soon(self):
        """trim() in a moment: once for a burst of sounds coming in, not once each.
        (Started only if it isn't waiting already, so a long import still trims every
        TRIM_MS rather than only at its end.)"""
        if not self._trim_timer.isActive():
            self._trim_timer.start()

    def trim(self):
        """Pack long sounds' renders away, least lately played first, until the rest fit
        in cachelimit.CAP_BYTES. Never one playing, loading or having its effects applied.
        The files are looked at on a worker: opening them on a drive that had gone to sleep
        froze the window until it had spun up."""
        if self._looking:   # (what came in since is for the next one)
            self.trim_soon()
            return
        longs = [m for m in self.mw.cfg.sounds if cachelimit.is_long(m)]
        if not longs:
            return
        self._looking = True
        worker.run(lambda: (cachelimit.usage(   # (one playing from its file has none)
            [m.id for m in longs if not stream.can_stream(m)]),),
            self.looked, "trim", error=({},), owner=self.mw)

    def _looked(self, use: dict[str, tuple[int, float]]):
        self._looking = False
        mw = self.mw
        cap = cachelimit.CAP_BYTES
        # removed, or played from its file by now
        use = {sid: u for sid, u in use.items() if mw.meta(sid) is not None
               and not stream.is_stream(mw.audio.get(sid))}
        keep = set(mw.engine.playing()) | set(mw.soundctl._loading)
        keep |= {sid for sid in use if mw.editctl.rendering(sid) is not None}
        keep |= set(mw.editctl._editors)   # open in Edit sound: its preview needs it
        drop = cachelimit.to_drop(cap, use, keep)
        for sid in drop:
            old = mw.audio.pop(sid, None)   # its mapped file can go once nothing points into it
            del old   # drop the ref before delete() unlinks a mapped cache file
            mw.engine.forget(sid)
            self.sleeping.add(sid)
        if not drop:
            return

        def delete():   # big files: a slow drive held the window for as long
            # (one pressed meanwhile is being read in again: it keeps its file)
            freed = sum(cachelimit.drop(sid) for sid in drop if sid in self.sleeping)
            log.info("packed away %d long sounds (%.0f MB) to stay under %.1f GB",
                     len(drop), freed / 2**20, cap / 2**30)
        worker.run(delete, name="trim-delete")

    def sleep_all(self) -> int:
        """Release RAM: every board sound not in use leaves RAM, asleep until it's pressed
        (read back from its unpacked copy, which stays on disk). Returns how many."""
        mw = self.mw
        keep = set(mw.engine.playing()) | set(mw.soundctl._loading)
        keep |= {sid for sid in mw.audio if mw.editctl.rendering(sid) is not None}
        keep |= set(mw.editctl._editors)   # open in Edit sound: its preview needs it
        drop = [m.id for m in mw.cfg.sounds if m.id in mw.audio and m.id not in keep]
        for sid in drop:
            mw.audio.pop(sid, None)   # (its RAM budget comes back with it: mapped.py)
            mw.engine.forget(sid)
            self.sleeping.add(sid)
        if drop:
            log.info("released %d sounds from RAM", len(drop))
        return len(drop)
