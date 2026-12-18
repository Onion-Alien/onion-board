"""Pick sounds, one by one: the board's sounds in a list with ticks and a search box
(`SoundTicks`), and the Pick sounds dialog around it."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QSize, Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (QDialog, QLineEdit, QListWidget, QListWidgetItem, QSizePolicy,
                               QVBoxLayout, QWidget)

from soundboard.i18n import _
from soundboard.sounds.tags import split_tag, sub_tag
from soundboard.ui.kit import modalframe, modals
from soundboard.ui.kit.panel import hint_label

ROW_H = 36
Role = Qt.ItemDataRole
Tick = Qt.CheckState


class _Ticks(QWidget):
    """Searchable check list shared by the sound and category pickers."""
    changed = Signal()

    def __init__(self, entries, ids, rows, search, title, empty):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText(search)
        self.search.setAccessibleName(search)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        self.search.installEventFilter(self)
        v.addWidget(self.search)
        self.list = QListWidget()
        self.list.setObjectName("pointlist")
        self.list.setAccessibleName(title)
        self.list.setUniformItemSizes(True)
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setFixedHeight(max(3, min(rows, len(entries))) * ROW_H + 14)
        self.none = hint_label(empty)
        self.none.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.none.setFixedHeight(self.list.height())
        self.none.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.none.hide()
        picked = set(ids)
        for key, label in entries:
            it = QListWidgetItem(label)
            it.setToolTip(label)
            it.setData(Role.UserRole, key)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Tick.Checked if key in picked else Tick.Unchecked)
            it.setSizeHint(QSize(0, ROW_H))
            self.list.addItem(it)
        self._was: Qt.CheckState | None = None   # the pressed row's tick before the press
        self.list.itemPressed.connect(lambda it: setattr(self, "_was", it.checkState()))
        self.list.itemClicked.connect(self._clicked)
        self.list.itemChanged.connect(self._changed)
        v.addWidget(self.list)
        v.addWidget(self.none)

    def _changed(self, it):
        self.changed.emit()

    def rows(self) -> list[QListWidgetItem]:
        return [self.list.item(i) for i in range(self.list.count())]

    def ids(self) -> list[str]:
        return [it.data(Role.UserRole) for it in self.rows() if it.checkState() == Tick.Checked]

    def untick(self, sid: str):
        for it in self.rows():
            if it.data(Role.UserRole) == sid:
                it.setCheckState(Tick.Unchecked)

    def _flip(self, it: QListWidgetItem):
        it.setCheckState(Tick.Unchecked if it.checkState() == Tick.Checked else Tick.Checked)

    def _clicked(self, it: QListWidgetItem):
        if it.checkState() == self._was:   # (a click on the box itself ticked it already)
            self._flip(it)

    def _filter(self, text: str):
        want = text.casefold().split()
        some = False
        for it in self.rows():
            hide = not all(w in it.text().casefold() for w in want)
            it.setHidden(hide)
            some |= not hide
        self.list.setVisible(some)
        self.none.setVisible(not some)

    def _top(self) -> QListWidgetItem | None:
        return next((it for it in self.rows() if not it.isHidden()), None)

    def _tick_first(self):
        it = self._top()
        if it is not None and self.search.text().strip():
            self._flip(it)
            self.search.selectAll()

    def eventFilter(self, obj: QObject, e: QEvent) -> bool:
        """In the search box: Down goes into the list, Enter ticks the top row (and
        doesn't close the dialog)."""
        if obj is self.search and isinstance(e, QKeyEvent) and e.type() == QEvent.Type.KeyPress:
            if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._tick_first()
                return True
            if e.key() == Qt.Key.Key_Down:
                it = self._top()
                if it is not None:
                    self.list.setCurrentItem(it)
                    self.list.setFocus()
                return True
        return super().eventFilter(obj, e)


class SoundTicks(_Ticks):
    def __init__(self, sounds, ids, rows: int):
        picked = set(ids)
        entries = [(m.id, f"{m.name}  ·  {m.tags[0]}" if m.tags else m.name)
                   for m in sorted(sounds, key=lambda m: m.id not in picked)]
        super().__init__(entries, ids, rows, _("Search sounds"), _("Sounds"),
                         _("No sounds match your search."))


class _CategoryTicks(_Ticks):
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
        if it.checkState() == Tick.Checked:
            cat, sub = split_tag(it.data(Role.UserRole))
            for other in self.rows():
                parent, child = split_tag(other.data(Role.UserRole))
                if parent == cat and bool(sub) != bool(child):
                    other.setCheckState(Tick.Unchecked)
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
