"""Taking sounds off the board in the main window: asking first when it's many, removing one
or several, the Undo bar that puts them back as they were, the files going to the
Recently deleted bin once Undo is gone (trash.py), and restoring from the bin.

MainWindow makes one ``RemoveControl`` (``MainWindow.rmctl``); everything here runs on
the UI thread."""
from __future__ import annotations

import html
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog

from soundboard.core.community import achievements
from soundboard.core.runtime import quitclock
from soundboard.core.userdata import trash
from soundboard.sounds import library
from soundboard.i18n import _, ngettext
from soundboard.sounds.library import SoundMeta
from soundboard.ui.kit import toast as toastmod
from soundboard.ui.kit.dialogs import modalframe
from soundboard.ui.kit import worker
from soundboard.ui.window.controller import Controller
from soundboard.ui.kit.dialogs.crashdialog import free_dialog

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

UNDO_S = 10          # how long "Removed … · Undo" stays up
UNDO_KEY = "undo-sounds"   # its card (toast key)
QUIT_RECYCLE_S = 1.0   # quitting: the Recycle Bin gets this for what it's in the middle of


class RemoveControl(Controller):
    """Removing, Undo and the Recently deleted bin for one MainWindow (``mw``)."""

    def __init__(self, mw: MainWindow):
        super().__init__(mw)
        self._removed: list[tuple[SoundMeta, int, np.ndarray | None]] = []   # undo-able
        self._bin_thread: worker.Job | None = None   # the newest _finish_removals work
        self._binned: threading.Event | None = None   # set once its sounds are in the bin

    def ask_remove(self, sids: list[str]) -> bool:
        """Remove from the menu / picked pads: ask first. They go to Recently deleted."""
        mw = self.mw
        gone = [m for m in (mw.meta(s) for s in sids) if m]
        if not gone:
            return False
        if len(gone) == 1:
            ask = _("Remove “{name}”?\n\nRemoved sounds go to Recently deleted, where you "
                    "can bring them back for {keep_days} days.",
                    name=gone[0].name, keep_days=trash.KEEP_DAYS)
        else:
            ask = ngettext("Remove this {n} sound?\n\nRemoved sounds go to Recently deleted, "
                           "where you can bring them back for {keep_days} days.",
                           "Remove these {n} sounds?\n\nRemoved sounds go to Recently "
                           "deleted, where you can bring them back for {keep_days} days.",
                           len(gone), keep_days=trash.KEEP_DAYS)
        head, _sep, rest = ask.partition("\n\n")   # the question as the title
        if not modalframe.confirm(mw, head, rest, _("Remove")):
            return False
        self.remove_sounds([m.id for m in gone])
        return True

    def ask_remove_all(self) -> bool:
        """The All tab's Delete all sounds: asks twice, then the usual Undo and bin."""
        from soundboard.features.sounds.library.deleteall import DeleteAllDialog
        mw = self.mw
        d = DeleteAllDialog(len(mw.cfg.sounds), mw)
        answer = d.exec()
        free_dialog(d)
        if answer != QDialog.DialogCode.Accepted:
            return False
        self.remove_sounds([m.id for m in mw.cfg.sounds])
        return True

    def remove_sound(self, sid: str):
        """Take a sound off the board. Its files stay until the Undo bar goes away
        (or the app closes); then the audio file goes to the Recycle Bin."""
        self.remove_sounds([sid])

    def remove_sounds(self, sids: list[str]):
        """Take several sounds off the board at once; one Undo brings them all back."""
        mw = self.mw
        gone = [m for m in (mw.meta(s) for s in sids) if m]
        if not gone:
            return
        achievements.bump("deleted", len(gone))   # (Marie Kondo)
        mw.editctl._close_editors([m.id for m in gone])
        self._finish_removals()   # only the latest removal can be undone
        for m in gone:
            mw.engine.stop(m.id)
            mw.engine.stop(f"{m.id}:preview")
            mw.playctl.preview_pad(m.id, stop=True)
            mw.playctl.drop_pending(m.id)   # off Up next (its count and list) too
            index = mw.cfg.sounds.index(m)
            mw.cfg.sounds.remove(m)
            self._removed.append((m, index, mw.audio.pop(m.id, None)))
            mw.engine.forget(m.id)
            if mw.current == m.id:
                mw.current = None
                mw._set_np_name(_("Pick a sound"))
                mw.np_name.setToolTip(_("Select a sound pad to use these playback controls."))
        # written down first: a crash before the Undo bar goes still bins them next start
        mw._save_now(first=trash.hold([(m, i) for m, i, _d in self._removed]))
        mw._rebuild_pads()
        mw.playctl._update_chips(mw.engine.playing())
        mw.catctl._fill_categories()
        mw.hkctl.register_hotkeys()
        # "Removed X · Undo" for a while; after that they're in Recently deleted
        if len(gone) == 1:
            text = _("Removed “{name}”", name=self._short_name(gone[0]))
        else:
            text = _("Removed {n} sounds", n=len(gone))
        t = mw.toast(html.escape(text), "", UNDO_S * 1000, key=UNDO_KEY,
                       action=(_("Undo"), self.undo_remove), on_close=self._finish_removals)
        if t is not None:
            t.card.action.setToolTip(_("Put the sound back, exactly as it was. Later: Library "
                                       "→ Recently deleted sounds"))

    def undo_remove(self):
        """Put the last removed sound(s) back where they were, with everything they had."""
        mw = self.mw
        if not self._removed:
            return
        done, self._removed = self._removed, []
        ids = [m.id for m, *_rest in done]
        # after the save: back on the board (off the UI thread, it's disk work)
        self._put_back(done, lambda ok: ok and worker.run(lambda: trash.release(ids),
                                                          name="undo-remove"))
        # Ctrl+Z, not its button: its card goes too (after the sounds are back, so its
        # on_close finds their pack still in use)
        toastmod.close(mw, UNDO_KEY)
        mw.impctl._packs_refresh()
        # the pad coming back can be off screen (another category, scrolled away): say it
        text = (_("“{name}” is back.", name=self._short_name(done[0][0])) if len(done) == 1
                else ngettext("{n} sound is back.", "{n} sounds are back.", len(done),
                              n=len(done)))
        mw.toast(html.escape(text), "ok")

    def _short_name(self, m: SoundMeta) -> str:
        return self.mw.fontMetrics().elidedText(m.name, Qt.TextElideMode.ElideRight, 260)

    def _put_back(self, entries: list[tuple[SoundMeta, int, np.ndarray | None]],
                  then: Callable[[bool], object] | None = None):
        """Put removed sounds back on the board: (meta, the index it had, its audio or
        None to load it). The last one goes in first, so each lands where it was. `then(ok)`:
        once that's saved."""
        mw = self.mw
        entries = list(entries)
        while entries:
            m, index, data = entries.pop()
            if any(o.id == m.id for o in mw.cfg.sounds):
                continue   # already back
            if m.pack and m.pack_item and any(o.pack == m.pack and o.pack_item == m.pack_item
                                              for o in mw.cfg.sounds):
                continue   # its pack was added or reset since: a pack's sound is here once
            if m.hotkey and mw.hkctl._hotkey_taken(m.hotkey):
                m.hotkey = ""   # given to something else in the meantime
            mw.cfg.sounds.insert(min(index, len(mw.cfg.sounds)), m)
            m.tags = library.merge_tags(m.tags, mw.cfg.categories, mw.cfg.subcategories)
            if data is not None:
                mw.audio[m.id] = data
                worker.run(lambda m=m, data=data: mw.engine.prepare(m.id, data),
                           name="prepare")
        mw._save_now(then)
        mw._rebuild_pads()
        mw.catctl._fill_categories()
        if any(m.id not in mw.audio for m in mw.cfg.sounds):
            mw.soundctl._load_all()
        mw.hkctl.register_hotkeys()

    def _finish_removals(self):
        """The undo window is over: the removed sounds go to Recently deleted
        (soundboard.core.userdata.trash), where they can still be brought back for a while."""
        # let go of their audio first: Windows won't delete a mapped cache file
        # (engine.playback.mapped) while an array still points into it
        from soundboard.core.userdata import backup
        mw = self.mw
        done, self._removed = [(m, i) for m, i, _d in self._removed], []
        toastmod.close(mw, UNDO_KEY)   # (its on_close comes back here: nothing left)
        # not undone: the pack is no longer kept
        packs = [p for p in mw.impctl._packs_removed
                 if not any(m.pack == p for m in mw.cfg.sounds)]
        mw.impctl._packs_removed.clear()
        if not done and not packs:
            return
        if packs:   # its tabs go with it, once nothing else is in them
            mw.impctl._drop_empty_tabs(mw.impctl._pack_tabs_gone(packs))
            mw._save_now()
            mw.catctl._fill_categories()
        prev, self._binned = self._binned, threading.Event()
        binned = self._binned
        swaps = [(s, m) for m, _i in done if (s := mw.editctl.swapping(m.id)) is not None]

        def work():   # file moves, the bin's list (retried while locked): off the UI thread
            try:
                if prev is not None:
                    prev.wait()   # an earlier removal's sounds go in first
                for swap, m in swaps:   # its edit is being saved over its file: the new one
                    swap.finish(m)      # goes in
                n = trash.put_sounds(done, prune=False) if done else None
                trash.release([m.id for m, _i in done])   # in the bin: crash-safe now
                for pid in packs:
                    backup.forget_pack(pid)
            finally:
                binned.set()
            if n is None:
                return worker.SKIP
            # last, as quitting doesn't wait for it: Windows' Recycle Bin can take ages. Not
            # begun once quitting (the next start does it)
            return n if quitclock.quitting() else n - trash.prune()
        # (nothing waits on it: the bin's count shows next time)
        self._bin_thread = worker.run(work, mw.bin_filled, "to-bin", error=worker.SKIP,
                                      owner=mw)

    def _wait_bin(self):
        """Let removed sounds finish going into the bin (before the bin is listed)."""
        if self._bin_thread is not None:
            self._bin_thread.join()
            self._bin_thread = None

    def _bin_at_quit(self):
        """Quitting: removed sounds go into the bin and its list, however long their files
        take to move (cut off between the two, a sound would be lost). What the bin lets go
        of afterwards only gets a moment."""
        if self._bin_thread is not None and self._binned is not None:
            self._binned.wait()
            self._bin_thread.join(quitclock.left(QUIT_RECYCLE_S))

    def _label_bin(self, n: int | None = None):
        """Keep the compatibility button's count; Library holds the visible action.
        `n`: the sounds in the bin, if known (None reads it)."""
        mw = self.mw
        if n is None:
            n = len(trash.items(trash.SOUND))
        mw.btn_bin.setText(_("Recently deleted ({n})", n=n))
        mw.btn_bin.hide()   # Recently deleted is in the Library menu

    def show_deleted(self):
        """Library → Recently deleted sounds"""
        mw = self.mw
        from soundboard.ui.kit.deleted import DeletedDialog
        self._finish_removals()   # the ones on the Undo bar are listed too
        self._wait_bin()
        d = DeletedDialog(trash.SOUND, "sounds", self._restore_deleted, mw,
                          restore_many=self._restore_many)
        d.exec()
        free_dialog(d)
        self._label_bin()

    def _restore_deleted(self, item: trash.Item) -> bool:
        return not self._restore_many([item])

    def _restore_many(self, items: list[trash.Item]) -> list[trash.Item]:
        """Put entries taken out of the bin (oldest first) back on the board in one go:
        one save, one rebuild, a board of any size. Returns the ones it couldn't."""
        entries, failed = [], []
        for item in items:
            m = trash.meta_of(item)
            if m is None or not Path(m.file).exists():
                failed.append(item)
            else:
                entries.append((m, item.index, None))
        if entries:
            self._put_back(entries)
        return failed
