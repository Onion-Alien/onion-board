"""Pick sounds, one by one: the board's sounds in a list with ticks and a search box
(`SoundTicks`), and the Pick sounds dialog around it."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QSize, Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (QDialog, QLineEdit, QListWidget, QListWidgetItem, QSizePolicy,
                               QVBoxLayout, QWidget)

from soundboard.i18n import _
from soundboard.ui.kit import modalframe, modals
from soundboard.ui.kit.panel import hint_label

ROW_H = 36
Role = Qt.ItemDataRole
Tick = Qt.CheckState


class SoundTicks(QWidget):
    """`sounds` in board order, the ones in `ids` ticked and on top, with a search box
    over them. `rows`: how many show at most before it scrolls."""
    changed = Signal()   # a sound was ticked or unticked

    def __init__(self, sounds, ids, rows: int):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText(_("Search sounds"))
        self.search.setAccessibleName(_("Search sounds"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        self.search.installEventFilter(self)
        v.addWidget(self.search)
        self.list = QListWidget()
        self.list.setObjectName("pointlist")
        self.list.setAccessibleName(_("Sounds"))
        self.list.setUniformItemSizes(True)
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setFixedHeight(max(3, min(rows, len(sounds))) * ROW_H + 14)
        self.none = hint_label(_("No sounds match your search."))
        self.none.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.none.setFixedHeight(self.list.height())
        self.none.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.none.hide()
        picked = set(ids)
        for m in [m for m in sounds if m.id in picked] + [m for m in sounds if m.id not in picked]:
            where = m.tags[0] if m.tags else ""
            it = QListWidgetItem(f"{m.name}  ·  {where}" if where else m.name)
            it.setData(Role.UserRole, m.id)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Tick.Checked if m.id in picked else Tick.Unchecked)
            it.setSizeHint(QSize(0, ROW_H))
            self.list.addItem(it)
        self._was: Qt.CheckState | None = None   # the pressed row's tick before the press
        self.list.itemPressed.connect(lambda it: setattr(self, "_was", it.checkState()))
        self.list.itemClicked.connect(self._clicked)
        self.list.itemChanged.connect(lambda _it: self.changed.emit())
        v.addWidget(self.list)
        v.addWidget(self.none)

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


class SoundPicker(modalframe.ModalDialog):
    """`sounds` in board order, the ones in `ids` ticked and on top."""

    def __init__(self, parent, sounds, ids):
        super().__init__(parent, _("Pick sounds"))
        modals.keep_open(self)   # (a click outside doesn't lose the ticks)
        room = (parent.window().height() - 290) // ROW_H   # (a small window: fewer rows)
        self.ticks = SoundTicks(sounds, ids, min(8, room))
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


def pick_sounds(parent, sounds, ids) -> list[str] | None:
    """The ids ticked, or None when it was cancelled."""
    dlg = SoundPicker(parent, sounds, ids)
    ok = dlg.exec() == QDialog.DialogCode.Accepted
    out = dlg.ids() if ok else None
    dlg.deleteLater()
    return out
