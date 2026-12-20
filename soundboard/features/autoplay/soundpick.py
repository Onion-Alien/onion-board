"""Autoplay dialogs for picking individual sounds and categories."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog

from soundboard.i18n import _
from soundboard.sounds.boards.tags import split_tag, sub_tag
from soundboard.ui.kit.dialogs import modalframe, modals
from soundboard.ui.kit.panels.panel import hint_label
from soundboard.ui.kit.controls.soundticks import ROW_H, SoundTicks, TickList


class _CategoryTicks(TickList):
    def __init__(self, counts: list[tuple[str, int, list[tuple[str, int]]]], picks, rows):
        selected = {split_tag(p)[0] for p in picks}
        entries = []
        for cat, n, subs in sorted(counts, key=lambda c: c[0] not in selected):
            entries.append((cat, f"{cat}  ·  {n}"))
            for sub, total in subs:
                tag = sub_tag(cat, sub)
                entries.append((tag, f"      {tag}  ·  {total}"))
        super().__init__(entries, picks, rows, _("Search"), _("Categories"),
                         f"{_('Categories')}  ·  0")

    def _changed(self, it):
        # A whole category and its individual subcategories are alternatives.
        if it.checkState() == Qt.CheckState.Checked:
            cat, sub = split_tag(it.data(Qt.ItemDataRole.UserRole))
            for other in self.rows():
                parent, child = split_tag(other.data(Qt.ItemDataRole.UserRole))
                if parent == cat and bool(sub) != bool(child):
                    other.setCheckState(Qt.CheckState.Unchecked)
        self.changed.emit()


class _Picker(modalframe.ModalDialog):
    def __init__(self, parent, title, ticks):
        super().__init__(parent, title)
        modals.keep_open(self)
        self.ticks = ticks
        self.search, self.list, self.none = self.ticks.search, self.ticks.list, self.ticks.none
        self.rows, self.ids = self.ticks.rows, self.ticks.ids
        self.ticks.changed.connect(self._count)
        self.frame.add_widget(self.ticks)
        self.count = hint_label("")
        self.frame.add_widget(self.count)
        done = self.frame.add_button(_("Done"), primary=True)
        cancel = self.frame.add_button(_("Cancel"))
        done.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        self.yes_btn, self.no_btn = done, cancel
        self.focus_first(self.search)
        self._count()

    def _count(self):
        self.count.setText(_("Picked: {n}", n=len(self.ids())))


def _rows(parent):
    return min(8, (parent.window().height() - 290) // ROW_H)


class SoundPicker(_Picker):
    def __init__(self, parent, sounds, ids):
        super().__init__(parent, _("Pick sounds"), SoundTicks(sounds, ids, _rows(parent)))


class CategoryPicker(_Picker):
    def __init__(self, parent, counts, picks):
        super().__init__(parent, _("Categories"), _CategoryTicks(counts, picks, _rows(parent)))


def pick_sounds(parent, sounds, ids) -> list[str] | None:
    """The ids ticked, or None when it was cancelled."""
    dlg = SoundPicker(parent, sounds, ids)
    ok = dlg.exec() == QDialog.DialogCode.Accepted
    out = dlg.ids() if ok else None
    dlg.deleteLater()
    return out
