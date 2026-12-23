"""Settings → Overlay → Hotkeys: a row for each more view of the overlay, with its hotkey, and
New view; and → Gamepad: a row for each with its gamepad button. (The first view's row is the
overlay's own hotkey: settings/keys.py.)"""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtWidgets import QPushButton, QVBoxLayout, QWidget

from soundboard.control.hotkeys import pads
from soundboard.i18n import _
from soundboard.ui.kit.controls.hotkeypick import HotkeyDialog, pretty_key
from soundboard.ui.kit.panels.panellayouts import Flow
from soundboard.ui.kit.visuals import icons
from soundboard.features.sounds.overlays.overlaysettings import MAX_VIEWS

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow


class ViewKeys(QWidget):
    """`row(name, capture, clear)` makes a hotkey's row as the ones above it, and gives (the
    row, the button with its key). `changed()`: a key was set, and may have been taken off
    another hotkey on the page; it calls `refresh` too. `pad`: their gamepad buttons, and no
    New view. `under`: goes right under the rows."""

    def __init__(self, mw: MainWindow, dlg: QWidget, row, changed, pad: bool = False,
                 under: QWidget | None = None):
        super().__init__()
        self.mw, self.dlg, self._row, self._changed = mw, dlg, row, changed
        self.pad = pad
        self.keys: dict[str, QPushButton] = {}     # view id -> its key's button
        self._made: list[tuple[str, str]] = []     # (id, name) of the rows there are
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        self.rows = QWidget()
        self.list = QVBoxLayout(self.rows)
        self.list.setContentsMargins(0, 0, 0, 0)
        self.list.setSpacing(8)
        v.addWidget(self.rows)
        if under is not None:
            v.addWidget(under)
        self.new = QPushButton(_("New view"))
        self.new.setToolTip(_("A view is how the overlay looks. Make more, each with its own "
                              "hotkey: they all show the same sounds."))
        icons.set_icon(self.new, "plus", size=16)
        self.new.clicked.connect(self._add)
        if pad:
            self.new.setParent(self)
            self.new.hide()
        else:
            flow = Flow()
            flow.addWidget(self.new)
            v.addLayout(flow)
        self.refresh()

    def refresh(self):
        views = self.mw.overlay.s.views
        now = [(view.id, view.name) for view in views]
        if now != self._made:
            self._made, self.keys = now, {}
            while (item := self.list.takeAt(0)) is not None:
                if (w := item.widget()) is not None:
                    w.hide()
                    w.deleteLater()
            for vid, name in now:
                row, self.keys[vid] = self._row(name, lambda i=vid: self._capture(i),
                                                lambda i=vid: self._set(i, ""))
                self.list.addWidget(row)
        self.rows.setVisible(bool(views))
        if self.pad:
            self.setVisible(bool(views))
        for view in views:
            words = pads.short(view.pad) if self.pad else pretty_key(view.key)
            self.keys[view.id].setText(words or _("Click to set"))
        self.new.setEnabled(len(views) < MAX_VIEWS)

    def _capture(self, view: str):
        d = HotkeyDialog(self.mw.hotkeys, self.dlg, gamepad_only=self.pad)
        if d.exec() and d.result_combo:
            self._set(view, d.result_combo)
        else:
            self.mw.hkctl.register_hotkeys()   # capture paused them

    def _set(self, view: str, combo: str):
        self.mw.hkctl.set_view_hotkey(view, combo, self.pad)
        self._changed()

    def _add(self):
        """Name it, then lay it out in the editor."""
        from soundboard.features.sounds.overlays.overlayeditor import open_editor
        page = open_editor(self.mw)
        if not page.add():
            page.close_editor()
