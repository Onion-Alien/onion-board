"""How much room the board's unpacked sounds take, in the main window
(soundboard.sounds.cachelimit says why and what the modes do).

In "lite" and "off" a long sound without its unpacked copy is *asleep*: its pad looks
ready, and a press reads it in (`wake`) and plays it once it's in, the way a press
during the first load does (PlaybackControl.loaded). After each sound comes in, and
while files are added, `trim` packs the least lately played long sounds away again
until the rest fit. In "fast" (the default) nothing sleeps, and once the cache passes
cachelimit.BIG_BYTES the "Your sounds take a lot of space" pop-up offers the other
modes, once (ui/sounds/cachedialog.py).

MainWindow makes one ``CacheControl`` (``MainWindow.cachectl``)."""
from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from soundboard.core import errors
from soundboard.sounds import cachelimit
from soundboard.sounds.library import load_sound
from soundboard.ui.kit import worker
from soundboard.ui.window.controller import Controller

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

log = logging.getLogger(__name__)

TRIM_MS = 2000    # a trim waits this long for more sounds to come in (a big import)
SIZE_MS = 3000    # ... and the size check after files were added
ASK_LATER_MS = 60_000   # another pop-up was open: ask again this much later
WAKE_WORKERS = 2  # max concurrent wake decodes so rapid presses don't spike private commit


class CacheControl(Controller):
    """Long sounds asleep (not unpacked) and the cache kept to its size."""

    def __init__(self, mw: MainWindow):
        super().__init__(mw)
        self.sleeping: set[str] = set()   # long sounds that a press reads in first
        self._trim_timer = QTimer(mw)
        self._trim_timer.setSingleShot(True)
        self._trim_timer.setInterval(TRIM_MS)
        self._trim_timer.timeout.connect(self.trim)
        self._size_timer = QTimer(mw)
        self._size_timer.setSingleShot(True)
        self._size_timer.setInterval(SIZE_MS)
        self._size_timer.timeout.connect(self.check_size)
        self._asking = False
        self._wake_sem = threading.BoundedSemaphore(WAKE_WORKERS)

    # ------------------------------------------------------------------ state
    def lazy(self) -> bool:
        """Do long sounds sleep until pressed (a mode other than "fast")?"""
        return cachelimit.mode(self.mw.cfg) != "fast"

    def sleeps(self, meta) -> bool:
        """Should this sound stay asleep at a load (long, not unpacked, lazy mode)?
        Called from the load thread."""
        return self.lazy() and cachelimit.is_long(meta) and not cachelimit.has_cache(meta)

    def playable(self, sid: str) -> bool:
        """Loaded, or asleep (a press wakes it): a sound a queue or a shuffle may pick."""
        return sid in self.mw.audio or sid in self.sleeping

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
        if self.lazy():
            self.trim_soon()

    def used(self, sid: str):
        """A sound was played: its unpacked copy is the last one a trim takes."""
        if self.lazy():
            m = self.mw.meta(sid)
            if m is not None and cachelimit.is_long(m):
                cachelimit.touch(sid)

    # ------------------------------------------------------------------ waking
    def wake(self, sid: str) -> bool:
        """Read an asleep sound in (a worker), its pad loading meanwhile. False if it
        isn't asleep."""
        mw = self.mw
        m = mw.meta(sid)
        if sid not in self.sleeping or m is None:
            return False
        loading = mw.soundctl._loading
        if sid in loading:
            return True
        self.sleeping.discard(sid)
        loading.add(sid)
        p = mw.pads.get(sid)
        if p is not None:
            p.state = "loading"
            p.update()

        def run():
            try:
                with self._wake_sem:
                    data = load_sound(m)
                    cachelimit.touch(sid)
                    mw.engine.prepare(sid, data)
                mw.bridge.loaded.emit(sid, data, "")
            except Exception as e:  # noqa: BLE001
                log.warning("can't load %s: %s", m.file, e)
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
        """Pack long sounds away, least lately played first, until the rest fit the
        mode's size. Never one playing, loading or having its effects applied."""
        mw = self.mw
        cap = cachelimit.cap_bytes(mw.cfg)
        if cap is None:
            return
        longs = [m.id for m in mw.cfg.sounds if cachelimit.is_long(m)]
        use = cachelimit.usage(longs)
        keep = set(mw.engine.playing()) | set(mw.soundctl._loading)
        keep |= {sid for sid in use if mw.editctl.rendering(sid) is not None}
        keep |= set(mw.editctl._editors)   # open in Edit sound: its preview needs it
        freed = 0
        drop = cachelimit.to_drop(cap, use, keep)
        for sid in drop:
            old = mw.audio.pop(sid, None)   # its mapped file can go once nothing points into it
            del old   # drop the ref before cachelimit.drop() unlinks a mapped cache file
            mw.engine.forget(sid)
            self.sleeping.add(sid)
            freed += cachelimit.drop(sid)
        if drop:
            log.info("packed away %d long sounds (%.0f MB) to stay under %.1f GB",
                     len(drop), freed / 2**20, cap / 2**30)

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

    # ------------------------------------------------------------------ the mode
    def set_mode(self, mode: str, cap_gb: int | None = None):
        """Switch the cache's mode (Settings, the pop-up) and apply it at once."""
        mw = self.mw
        cfg = mw.cfg
        cfg.cache_mode = mode if mode in cachelimit.MODES else "fast"
        if cap_gb in cachelimit.CAPS_GB:
            cfg.cache_cap_gb = cap_gb
        mw._save_later()
        setctl = mw.setctl
        for dlg in (setctl._settings_dlg, setctl._settings_kept):   # (switched from the pop-up)
            box = getattr(dlg, "cache_choice", None)
            if box is not None and box.value() != (cfg.cache_mode, cfg.cache_cap_gb):
                box.set_value(cfg.cache_mode, cfg.cache_cap_gb)
        if cfg.cache_mode == "fast":
            if self.sleeping:   # everything unpacked again, in the background
                mw.soundctl._load_all()
        else:
            self.trim()

    # ------------------------------------------------------------------ the pop-up
    def check_size_soon(self):
        if not self._size_timer.isActive():
            self._size_timer.start()

    def check_size(self):
        """Measure the cache (a worker); on_size gets the answer."""
        cfg = self.mw.cfg
        if self.lazy() or cfg.cache_big_asked:
            return
        bridge = self.mw.bridge
        worker.run(lambda: bridge.cache_size.emit(cachelimit.size()), name="cache-size")

    def on_size(self, n: int):
        cfg = self.mw.cfg
        if self.lazy() or cfg.cache_big_asked or n < cachelimit.BIG_BYTES or self._asking:
            return
        if QApplication.activeModalWidget() is not None or not self.mw.isVisible():
            QTimer.singleShot(ASK_LATER_MS, self.mw, self.check_size)   # not over another
            return
        from soundboard.ui.sounds import cachedialog
        self._asking = True
        try:
            got = cachedialog.ask(self.mw, n)
        finally:
            self._asking = False
        if got is None:   # closed: asked again at the next start
            return
        cfg.cache_big_asked = True
        self.set_mode(*got)
