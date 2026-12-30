"""Part of the saved clips list (features/apps/clipshelf.py `ClipShelf`): what you do with a clip
(play it, send it through the mic, rename, add to Sounds, copy, delete, its menu) and the
clean-up that keeps the shelf in size, with its undo."""
from __future__ import annotations

import logging
import html
from collections.abc import Callable
from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QMenu, QTreeWidgetItem, QWidget

from soundboard.core.diagnostics import errors
from soundboard.core.reports import usage
from soundboard.i18n import _, ngettext
from soundboard.sounds.library import level_gain
from soundboard.features.apps import clipeditor
from soundboard.features.apps.cliprows import ID
from soundboard.ui.kit import busy, toast, worker
from soundboard.ui.kit.visuals import icons

log = logging.getLogger("soundboard.features.apps.clipshelf")

READ_SAY_MS = 400   # reading a clip for longer than this says so
READ_KEY = "read-clip"   # its card

if TYPE_CHECKING:
    from typing import Any

    _Base = QWidget
else:
    _Base = object


class ClipShelfActions(_Base):
    if TYPE_CHECKING:   # what ClipShelf has that these use
        _added: Any
        _adding: Any
        _closed: Any
        _items: Any
        _picked: Any
        _place_actions: Any
        _opening: Any
        _preview_sid: Any
        _reading: Any
        _send_sid: Any
        _tick: Any
        _to_add: Any
        add_to_sounds: Any
        cfg: Any
        cleanup_finished: Any
        clip_read: Any
        engine: Any
        list: Any
        reload: Any
        restore_finished: Any
        shelf: Any
        undo_bar: Any
        voice: Any

    # ------------------------------------------------------------------ actions
    def _read(self, work: Callable[[], Any], then: Callable[[Any], None],
              failed: Callable[[], None] = lambda: None):
        """Read a clip with `work()` on a worker (an hour of sound takes 3 s or more, and the
        window stood still meanwhile), then `then(what it gave)`. One that takes a moment
        says "Loading…"; one that can't be read (gone, damaged) says why instead, after
        `failed()`."""
        ask = (then, failed)
        self._reading.append(ask)
        worker.start(lambda: (ask, work(), None), self.clip_read, "read-clip",
                     error=lambda e: (ask, None, e), owner=self)
        QTimer.singleShot(READ_SAY_MS, self, lambda: ask in self._reading and busy.toast(
            self, _("Loading…"), "busy", key=READ_KEY))

    def _read_done(self, ask, out, error: Exception | None):
        self._reading.remove(ask)
        if not self._reading:
            toast.close(self.window(), READ_KEY)
        if self._closed:
            return
        if error is not None:
            ask[1]()
            errors.warn(self, _("Couldn't open that clip"), error)
        else:
            ask[0](out)

    def _count(self, what: str):
        """For the usage count: the Voice tab's recordings or the Apps tab's saved clips,
        and what was done to one (the action's name only)."""
        usage.used(f"{'voice-rec' if self.voice else 'saved-clip'}-{what}")

    def _gain(self, data) -> float:
        return level_gain(data) if getattr(self.cfg, "level_volumes", True) else 1.0

    def toggle_play(self, it: QTreeWidgetItem | None = None, send: bool = False):
        it = it or self.list.currentItem()
        cid = it.data(0, ID) if it is not None else None
        sid = self._send_sid if send else self._preview_sid
        again = self._opening == (sid, cid) or (
            self._playing == (sid, cid) and self.engine.state(sid) is not None)
        self.stop()
        c = self.shelf.get(cid) if cid else None
        if again or c is None or not cid:
            return
        want = self._opening = (sid, cid)
        self.shelf.touch(cid)

        def read():
            data = c.source()
            self.engine.cut_shares(sid, data, wait=True)   # (here, not in play: it reads the clip)
            return data, self._gain(data)

        def play(out):
            if self._opening == want:   # (else: stopped, or another one picked, meanwhile)
                self._opening = None
                self._play(sid, cid, *out)

        def failed():   # (else the next press only took this one back)
            if self._opening == want:
                self._opening = None
        self._read(read, play, failed)

    def _play(self, sid: str, cid: str, data: np.ndarray, gain: float):
        send = sid == self._send_sid
        if not len(data):
            return
        if self.engine.play(sid, data, gain, mode="restart", preview=not send) is None:
            busy.toast(self, html.escape(
                _("Nowhere to send it: pick where your sounds go on the Setup tab.") if send
                else _("No headphones to play it in: pick them on the Setup tab.")), "error")
            return
        self._count("mic" if send else "play")
        self._playing = (sid, cid)
        self._progress = 0.0
        self._tick.start()
        self._repaint(cid)

    def _tick_play(self):
        playing = self._playing
        if playing is None or self._closed:
            self._tick.stop()
            return
        state = self.engine.state(playing[0])
        if state is None:   # it finished
            self._playing = None
            self._tick.stop()
        else:
            self._progress = float(state[0])
        self._repaint(playing[1])

    def _repaint(self, cid: str | None):
        it = self._items.get(cid) if cid else None
        if it is not None:
            self.list.viewport().update(self.list.visualItemRect(it))
        self._place_actions()

    def stop(self):
        self._opening = None
        if self._playing is not None:
            cid = self._playing[1]
            self.engine.stop(self._playing[0])
            self._playing = None
            self._tick.stop()
            self._repaint(cid)

    def _renamed(self, it: QTreeWidgetItem, col: int):
        if col != 0:
            return
        cid = it.data(0, ID)
        c = self.shelf.get(cid)
        if c is None:
            return
        if not self.shelf.rename(cid, it.text(0)):
            self.list.blockSignals(True)
            it.setText(0, c.name)   # empty: back to what it was
            self.list.blockSignals(False)

    def rename(self, it: QTreeWidgetItem | None = None):
        it = it or self.list.currentItem()
        if it is not None:
            self.list.editItem(it, 0)

    def add_picked(self):
        """The picked clips become sounds, one after another: the window writes each on a
        worker and says so with clip_done. One already on its way isn't added twice."""
        self._to_add += [c for c in self._picked()
                         if c not in self._to_add and c is not self._adding]
        if self._adding is None:
            self._add_next()

    def clip_done(self, error: str, _sound=None):
        """The window made a sound of the clip sent last, or couldn't (`error`)."""
        damaged, self._unreadable, self._adding = self._unreadable, False, None
        if error and damaged:   # only this one: the others still come
            errors.warn(self, _("Couldn't open that clip"), error)
            self._add_next()
            return
        if error:
            self._to_add.clear()
            self._added = 0
            errors.warn(self, _("Couldn't add it to your Sounds"), error)
            return
        self._added += 1
        self._add_next()

    def _add_next(self):
        if self._to_add:
            c = self._adding = self._to_add.pop(0)
            self.shelf.touch(c.id)

            def audio():   # (called on the worker that saves it)
                try:
                    return c.source()
                except Exception:   # the file went missing or is damaged
                    self._unreadable = True
                    raise
            self.add_to_sounds.emit(audio, c.name)
            return
        added, self._added = self._added, 0
        if added:
            self._count("add")
            self.undo_bar.finish()
            busy.toast(self, ngettext("Added {n} clip to your Sounds",
                                      "Added {n} clips to your Sounds", added), "ok")

    def copy_picked(self):
        picked = self._picked()
        if not picked:
            return
        c = picked[0]
        self.shelf.touch(c.id)

        def copied(data):
            self._count("copy")
            clipeditor.set_clipboard(data, clip=c, owner=self, done=lambda: busy.toast(
                self, _("Copied “{name}”: Ctrl+V pastes it in an editor or on the "
                        "Sounds tab", name=html.escape(c.name)), "ok"))
        self._read(c.source, copied)

    def delete_picked(self):
        picked = self._picked()
        for c in picked:
            if c.id in ((self._playing or self._opening or ("", ""))[1],):
                self.stop()
        gone = self.shelf.remove_many({c.id for c in picked})
        if not gone:
            return
        self._count("delete")

        def undo():
            self.shelf.restore_many(gone)
            self.reload(pick=gone[0][1].id)
        what = (_("Deleted “{name}”", name=gone[0][1].name) if len(gone) == 1
                else ngettext("Deleted {n} clip", "Deleted {n} clips", len(gone)))
        self.undo_bar.show_for(what, undo)
        self.reload()

    def _menu(self, pos, it: QTreeWidgetItem | None = None, at: QPoint | None = None):
        if it is None:
            it = self.list.itemAt(pos)
        if it is None or not it.data(0, ID):
            return
        if not it.isSelected():
            self.list.setCurrentItem(it)
        m = QMenu(self)
        cid = it.data(0, ID)
        playing_sid = (self._playing[0] if self._playing is not None and self._playing[1] == cid
                       else None)

        def act(text, slot, icon=None, keys=None):
            a = m.addAction(text)
            if icon:
                a.setIcon(icons.icon(icon))
            if keys:
                a.setShortcut(QKeySequence(keys))   # shown only: the list's own keys do it
            a.triggered.connect(slot)
            return a
        act(_("Stop") if playing_sid == self._preview_sid else _("Play for me"),
            lambda: self.toggle_play(it), "headphones", Qt.Key.Key_Space)
        act(_("Stop sending") if playing_sid == self._send_sid else _("Play through mic"),
            lambda: self.toggle_play(it, send=True), "live", Qt.Key.Key_Return)
        m.addSeparator()
        act(_("Add to Sounds"), self.add_picked, "sounds")
        act(_("Rename"), lambda: self.rename(it), "edit", Qt.Key.Key_F2)
        act(_("Copy"), self.copy_picked, "copy", QKeySequence.StandardKey.Copy)
        m.addSeparator()
        act(_("Delete"), self.delete_picked, "trash", Qt.Key.Key_Delete)
        m.exec(at if at is not None else self.list.viewport().mapToGlobal(pos))

    def _maintain(self):
        # the Voice tab's recordings never expire: nothing to tidy, no worker thread
        if self.voice or self._closed or (self._worker is not None
                                          and self._worker.is_alive()):
            return
        keep = self.voice or self.cfg.app_clips_keep_forever or self.undo_bar.active()
        playing = self._playing
        active = (playing[1] if playing is not None
                  and self.engine.state(playing[0]) is not None else None)
        def work():
            try:
                gone = self.shelf.maintain(keep, active)
            except OSError:
                log.exception("saved clips maintenance failed")
                return
            busy.emit(self.cleanup_finished, gone)
        self._worker = worker.run(work, name="saved-clips-cleanup")

    def _cleanup_done(self, gone):
        if self._closed:
            return
        if self.shelf.pruned:
            self.shelf.pruned = False
            if not gone:
                self.reload()
        if not gone:
            return
        def undo():
            self._restore_background(gone)
        if self.voice or self.cfg.app_clips_keep_forever or self.undo_bar.active():
            undo()
            return
        self.reload()
        self.undo_bar.show_for(_("Removed inactive clips: {n}", n=len(gone)), undo,
                              done=lambda: self._discard(gone))

    def _restore_background(self, gone):
        def work():
            error = None
            try:
                self.shelf.restore_many(gone)
            except OSError as e:
                error = e
            busy.emit(self.restore_finished, gone[0][1].id, error)
        self._worker = worker.run(work, name="saved-clips-restore")

    def _restored(self, pick, error):
        if self._closed:
            return
        self.reload(pick=pick)
        if error is not None:
            busy.toast(self, html.escape(_("Couldn't save it: {error}",
                                          error=errors.plain(error))), "error")

    def _discard(self, gone):
        job = worker.run(lambda: self.shelf.discard_files(gone), name="saved-clips-delete")
        self._purge_workers = [t for t in self._purge_workers if t.is_alive()]
        self._purge_workers.append(job)
