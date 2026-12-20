"""Combine with another sound (a pad's menu): tick the sounds on the left, put them in order
on the right, name the new one. What makes it is SoundsControl.combine."""
from __future__ import annotations

import html

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QSizePolicy, QVBoxLayout, QWidget)

from soundboard.i18n import _
from soundboard.ui.kit.controls.soundticks import ROW_H, SoundTicks
from soundboard.ui.kit.dialogs import modalframe, modals
from soundboard.ui.kit.panels.panel import icon_button, section_label

WIDTH = 620
NAME_MAX = 40
BTN = 24


class RowName(QLabel):
    """A name on one line, cut with … where the row ends (the whole of it on hover then)."""

    def __init__(self):
        super().__init__()
        self.full = ""
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setMinimumWidth(1)

    def put(self, text: str):
        self.full = text
        self._fit()

    def resizeEvent(self, e):   # noqa: N802 - Qt API
        super().resizeEvent(e)
        self._fit()

    def _fit(self):
        cut = self.fontMetrics().elidedText(self.full, Qt.TextElideMode.ElideRight, self.width())
        self.setText(cut)
        self.setToolTip(html.escape(self.full) if cut != self.full else "")


class OrderRow(QWidget):
    """One sound in the order: its number and name, then up, down and remove."""

    def __init__(self, dlg: CombineSoundsDialog, i: int):
        super().__init__()
        self.setObjectName("pointrow")
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)   # (the list's own rows have 12)
        h.setSpacing(0)
        self.label = RowName()
        h.addWidget(self.label, 1)
        self.up = icon_button("fold_up", _("Move up"), size=16)
        self.down = icon_button("fold_open", _("Move down"), size=16)
        self.drop = icon_button("close", _("Remove"), size=16, hover=False)
        for b in (self.up, self.down, self.drop):
            b.setProperty("tight", True)   # (three in a row of 32 px)
            b.setFixedSize(BTN, BTN)
            b.setAutoDefault(False)   # (Enter in the name box is Combine)
            h.addWidget(b)
        self.up.clicked.connect(lambda: dlg.move_row(i, -1))
        self.down.clicked.connect(lambda: dlg.move_row(i, 1))
        self.drop.clicked.connect(lambda: dlg.drop_row(i))


class CombineSoundsDialog(modalframe.ModalDialog):
    """`sounds` to pick from, `first` picked already. `ids()` is the order picked."""

    def __init__(self, parent, sounds, first: str):
        super().__init__(parent, _("Combine sounds"), width=WIDTH)
        modals.keep_open(self)   # (a click outside doesn't lose the picks)
        self._names = {m.id: m.name for m in sounds}
        self._order = [first]
        self._rows: list[OrderRow] = []
        self._typed = False   # the name is the user's own now, not made from the picks
        self.frame.add_text(_("They play one after another as one new sound. "
                              "The sounds you pick stay as they are."))
        room = (parent.window().height() - 390) // ROW_H   # (a small window: fewer rows)
        self.ticks = SoundTicks(sounds, self._order, max(3, min(6, room)))
        self.ticks.changed.connect(self._ticked)
        self.order = QListWidget()
        self.order.setObjectName("pointlist")
        self.order.setAccessibleName(_("Order"))
        self.order.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.order.setFocusPolicy(Qt.FocusPolicy.NoFocus)   # (its rows' buttons have it)
        self.order.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.order.setFixedHeight(self.ticks.list.height())
        both = QWidget()
        both.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        h = QHBoxLayout(both)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(12)
        side = QWidget()
        for half in (self.ticks, side):   # (the same width, whatever is in them)
            half.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            h.addWidget(half, 1)
        right = QVBoxLayout(side)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(8)
        head = section_label(_("Order"))
        head.setFixedHeight(self.ticks.search.sizeHint().height())
        right.addWidget(head)
        right.addWidget(self.order)
        self.frame.add_widget(both)
        named = QWidget()
        named.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        n = QHBoxLayout(named)
        n.setContentsMargins(0, 0, 0, 0)
        n.setSpacing(8)
        lbl = QLabel(_("New sound's name"))
        self.name = QLineEdit()
        self.name.setMaxLength(NAME_MAX)
        self.name.setAccessibleName(lbl.text())
        lbl.setBuddy(self.name)
        n.addWidget(lbl)
        n.addWidget(self.name, 1)
        self.frame.add_widget(named)
        self.make = self.yes_btn = self.frame.add_button(_("Combine"), primary=True)
        self.no_btn = self.frame.add_button(_("Cancel"))
        self.make.clicked.connect(self.accept)
        self.no_btn.clicked.connect(self.reject)
        self.name.textEdited.connect(self._edited)
        self.name.textChanged.connect(self._ready)
        self.focus_first(self.ticks.search)
        self._show()

    def ids(self) -> list[str]:
        return list(self._order)

    def _ticked(self):
        """A newly ticked sound goes last; an unticked one leaves the order."""
        on = self.ticks.ids()
        self._order = [s for s in self._order if s in on] + [s for s in on
                                                             if s not in self._order]
        self._show()
        self.order.scrollToBottom()

    def move_row(self, i: int, by: int):
        to = i + by
        if not 0 <= to < len(self._order):
            return
        o = self._order
        o[i], o[to] = o[to], o[i]
        self._show()
        row = self._rows[to]   # the focus goes with the sound: press again to move it on
        pair = (row.up, row.down) if by < 0 else (row.down, row.up)
        next(b for b in pair if b.isEnabled()).setFocus()
        self.order.scrollToItem(self.order.item(to))

    def drop_row(self, i: int):
        self.ticks.untick(self._order[i])
        left = len(self._rows)   # (the row that had the focus is gone: never on to Cancel)
        (self._rows[min(i, left - 1)].drop if left else self.ticks.search).setFocus()

    def _edited(self, text: str):
        self._typed = bool(text.strip())   # (emptied: made from the picks again)

    def _show(self):
        while len(self._rows) > len(self._order):
            self._rows.pop()
            self.order.takeItem(len(self._rows))
        while len(self._rows) < len(self._order):
            row = OrderRow(self, len(self._rows))
            it = QListWidgetItem()
            it.setSizeHint(QSize(0, ROW_H))
            self.order.addItem(it)
            self.order.setItemWidget(it, row)
            self._rows.append(row)
        last = len(self._order) - 1
        for i, (row, sid) in enumerate(zip(self._rows, self._order)):
            row.label.put(f"{i + 1}.  {self._names[sid]}")
            row.up.setEnabled(i > 0)
            row.down.setEnabled(i < last)
        if not self._typed:
            names = " + ".join(self._names[s] for s in self._order)
            self.name.setText(names[:NAME_MAX].rstrip(" +"))
            self.name.setCursorPosition(0)
        self._ready()

    def _ready(self):
        self.make.setEnabled(len(self._order) > 1 and bool(self.name.text().strip()))
