"""Moving the sounds' files (soundboard.sounds.storage.movejobs) for the window: Settings >
Storage starts a move here, the Moves window shows them all with Cancel and Undo, and a
move the app was closed in the middle of carries on at the next start."""
from __future__ import annotations

import logging
import os
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QProgressBar,
                               QPushButton, QTableWidget, QTableWidgetItem, QWidget)

from soundboard.core.community import achievements
from soundboard.core.reports import usage
from soundboard.i18n import _
from soundboard.sounds.storage import movejobs, relocate
from soundboard.sounds import paths
from soundboard.sounds.config import SoundMeta
from soundboard.ui.window.controller import Controller

log = logging.getLogger(__name__)


class _Bridge(QObject):
    """The Mover's callbacks, from its thread to the window's."""
    moved = Signal(object, object)   # job, [(old, new)...]
    switch = Signal(object)          # job
    changed = Signal(object)         # job


class MoveControl(Controller):
    changed = Signal()   # a move started, went on or ended (Storage, the Moves window)

    def __init__(self, mw):
        super().__init__(mw)
        self._b = _Bridge(self)
        self._b.moved.connect(self._on_moved)
        self._b.switch.connect(self._on_switch)
        self._b.changed.connect(self._on_changed)
        self.mover = self._new_mover()
        self.window: MovesWindow | None = None

    def _new_mover(self) -> movejobs.Mover:
        return movejobs.Mover(paths.APP_DIR, self._b.moved.emit, self._b.switch.emit,
                              self._b.changed.emit, self._hold, self.mw.lockctl.free)

    def _hold(self, path: str) -> list[str] | None:
        """(The mover's thread) Lock the sounds of this file while it's moved."""
        key = os.path.normcase(path)
        return self.mw.lockctl.hold(
            lambda: [m.id for m in self.metas()
                     if len(m.file) == len(key) and os.path.normcase(m.file) == key])

    def start(self) -> None:
        """At the start, once the sounds are loaded: moves left half-way carry on."""
        self.mover = self._new_mover()
        self.mover.load()
        if self.mover.resume():
            self.mw.toast(_("Carrying on with moving your sounds."), "info")

    def shut_down(self) -> None:
        """The window closes: a move stops where it is and goes on at the next start."""
        self.mover.pause()

    def metas(self) -> list[SoundMeta]:
        """Every sound whose file a move takes along: the board's, and the Undo bar's."""
        return [*self.mw.cfg.sounds, *(m for m, *_rest in self.mw.rmctl._removed)]

    def busy(self) -> bool:
        return self.mover.busy()

    def to_sort(self) -> movejobs.Job:
        return movejobs.plan_sort(self.metas())

    def sort_now(self) -> None:
        """Settings > Storage > Move my sounds to match."""
        job = self.to_sort()
        if not job.items:
            self.mw.toast(_("Your sounds are already where these settings put them."), "ok")
            return
        log.info("moving %d sound file(s) to match the Sounds folder choices", len(job.items))
        usage.used("storage-sorted")
        self.mover.add(job)
        self.show_window()

    def move_folder(self, new: Path) -> None:
        """Settings > Storage > Move to another folder… (relocate.check said yes)."""
        usage.used("storage-library-moved")
        job = movejobs.plan_folder(self.metas(), new)
        if not job.items:   # nothing to take along: only where new sounds go changes
            old = paths.SOUNDS_DIR
            if relocate.commit(self.mw.cfg, [], {}, new):
                self.mw.impctl.rewatch_sounds_folder(old)
                self.changed.emit()
            return
        log.info("moving the sounds folder: %d file(s), %s", len(job.items),
                 "renamed" if job.rename else "copied")
        self.mover.add(job)
        self.show_window()

    def cancel(self, job_id: str) -> None:
        self.mover.cancel(job_id)

    def undo(self, job_id: str) -> None:
        if self.mover.undo(job_id) is not None:
            usage.used("storage-move-undone")
            log.info("undoing a sound move")
            self.show_window()

    def show_window(self) -> None:
        from shiboken6 import isValid
        if self.window is None or not isValid(self.window):
            self.window = MovesWindow(self)
        self.window.fill()
        self.window.show()

    # from the Mover
    def _on_moved(self, _job, pairs) -> None:
        if movejobs.apply(self.metas(), pairs):
            self.mw._save_later()

    def _on_switch(self, job: movejobs.Job) -> None:
        old = paths.SOUNDS_DIR
        moved = {} if job.rename else {i.old: i.new for i in job.items if i.done}
        removed = [m for m, *_rest in self.mw.rmctl._removed]
        ok = relocate.commit(self.mw.cfg, removed, moved, Path(job.new_root))
        if ok:
            self.mw.impctl.rewatch_sounds_folder(old)
        self.mover.switched(ok)

    def _on_changed(self, job: movejobs.Job) -> None:
        self.changed.emit()
        if job.state == movejobs.DONE and not job.undo_of:
            achievements.bump("moved")
        timer = getattr(self.mw.impctl, "_loose_timer", None)
        if timer is not None and not self.busy():
            timer.start()   # (files put in the folder meanwhile: looked at now)
        if self.window is not None and self.window.isVisible():
            return
        if job.state == movejobs.DONE and job.kind == movejobs.FOLDER and not job.undo_of:
            self.mw.toast(_("Your sounds are in {folder} now.", folder=job.new_root), "ok")
        elif job.state == movejobs.DONE:
            self.mw.toast(_("Moved {n} sound file(s).", n=job.moved), "ok")
        elif job.state == movejobs.FAILED:
            self.mw.toast(_("Couldn't move your sounds: {error}. Nothing was changed.",
                            error=job.error), "warn")


def _state_words(job: movejobs.Job) -> str:
    if job.state == movejobs.WAITING:
        return _("Waiting")
    if job.state == movejobs.RUNNING:
        return _("{percent}% · {n} of {total}", percent=round(job.progress * 100),
                 n=job.moved + job.skipped, total=len(job.items))
    if job.state == movejobs.SWITCHING:
        return _("Switching over…")
    if job.state == movejobs.CLEANING:
        return _("Tidying the old folder…")
    if job.state == movejobs.DONE:
        words = _("Done: {n} moved", n=job.moved)
        if job.skipped:
            words += " · " + _("{n} couldn't (in use?)", n=job.skipped)
        return words
    if job.state == movejobs.STOPPED:
        return _("Stopped") + (" · " + _("{n} moved", n=job.moved)
                                if job.kind != movejobs.FOLDER and job.moved else "")
    if job.state == movejobs.UNDONE:
        return _("Undone")
    return _("Failed: {error}", error=job.error)


class MovesWindow(QObject):
    """The Moves window: what's moving now, with a bar, and every move in a table with
    Cancel or Undo. Closing it doesn't stop anything."""

    def __init__(self, ctl: MoveControl):
        from soundboard.ui.kit.dialogs import modalframe
        super().__init__(ctl)
        self.ctl = ctl
        self.dlg = modalframe.ModalDialog(ctl.mw, _("Moving your sounds"), width=640)
        f = self.dlg.frame
        self.now = f.add_text(_("Your sounds move in the background: you can close this and "
                                "keep using the app. If you close the app, it carries on "
                                "next time."))
        self.bar = QProgressBar()
        self.bar.setObjectName("updatebar")
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        f.add_widget(self.bar)
        self.table = QTableWidget(0, 3)
        self.table.setObjectName("activitytable")
        self.table.setHorizontalHeaderLabels([_("Move"), _("Progress"), ""])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)   # (all of it: tooltip)
        self.table.verticalHeader().setDefaultSectionSize(40)
        self.table.setMinimumHeight(32 + 6 * 40)   # the header and six moves
        self.table.setTabKeyNavigation(False)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)   # (half each)
        # Cancel / Undo: sized in fill() from the real (styled) buttons (a cell widget
        # doesn't count for ResizeToContents)
        h.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(2, 0)
        h.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        f.add_widget(self.table)
        close = f.add_button(_("Close"), primary=True)
        close.clicked.connect(self.dlg.reject)
        self.dlg.focus_first(close)
        ctl.changed.connect(self.fill)

    def show(self) -> None:
        self.dlg.show()
        self.dlg.raise_()

    def isVisible(self) -> bool:  # noqa: N802 - like a widget's
        from shiboken6 import isValid
        return isValid(self.dlg) and self.dlg.isVisible()

    def fill(self) -> None:
        from shiboken6 import isValid
        if not isValid(self.dlg):
            return
        jobs = list(reversed(self.ctl.mover.jobs))   # newest first
        live = next((j for j in jobs if j.state in movejobs.ACTIVE), None)
        self.bar.setVisible(live is not None)
        if live is not None:
            self.bar.setValue(round(live.progress * 1000))
        t = self.table
        t.setRowCount(len(jobs))
        for r, j in enumerate(jobs):
            for c, text in enumerate((j.what(), _state_words(j))):
                it = t.item(r, c)
                if it is None:
                    it = QTableWidgetItem()
                    it.setFlags(Qt.ItemFlag.ItemIsEnabled)
                    t.setItem(r, c, it)
                if it.text() != text:
                    it.setText(text)
                    it.setToolTip(text)
            verb = _("Cancel") if j.can_cancel() else _("Undo") if j.can_undo() else ""
            b = self.button(r)
            if not verb:
                if t.cellWidget(r, 2) is not None:
                    t.removeCellWidget(r, 2)
                continue
            if b is None or b.property("job") != j.id or b.text() != verb:
                cell = QWidget()
                row = QHBoxLayout(cell)
                row.setContentsMargins(0, 0, 12, 0)
                b = QPushButton(verb)
                b.setProperty("job", j.id)
                act = self.ctl.cancel if verb == _("Cancel") else self.ctl.undo
                b.clicked.connect(lambda _c=False, act=act, jid=j.id: act(jid))
                row.addWidget(b, 0, Qt.AlignmentFlag.AlignVCenter)
                t.setCellWidget(r, 2, cell)
        self._fit_buttons()

    def _fit_buttons(self) -> None:
        """The button column as wide, and the rows as tall, as the buttons need."""
        t = self.table
        buttons = [b for r in range(t.rowCount()) if (b := self.button(r))]
        if not buttons:
            return
        for b in buttons:   # the app's style first (its padding): then the real size
            b.ensurePolished()
        hints = [b.sizeHint() for b in buttons]
        wide = max(h.width() for h in hints)
        for b in buttons:   # Cancel and Undo the same width, one under the other
            b.setFixedWidth(wide)
        if t.columnWidth(2) < wide + 24:
            t.setColumnWidth(2, wide + 24)
        tall = max(40, max(h.height() for h in hints) + 8)
        if t.verticalHeader().defaultSectionSize() != tall:
            t.verticalHeader().setDefaultSectionSize(tall)
            t.setMinimumHeight(32 + 6 * tall)

    def button(self, row: int) -> QPushButton | None:
        """Row `row`'s Cancel or Undo, if it has one."""
        cell = self.table.cellWidget(row, 2)
        return None if cell is None else cell.findChild(QPushButton)
