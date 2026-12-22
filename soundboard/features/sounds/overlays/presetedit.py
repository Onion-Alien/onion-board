"""Settings → Overlay → Presets: make your own sets of sounds for the in-game overlay,
in a grid of any size (1 to 10 columns and rows; the first nine tiles on the number keys),
and pick which one it shows ("Follow Sounds" shows the Sounds tab's category, nine pads a
page, as before).

Changes apply at once, like the rest of Settings: there's nothing to save. Deleting a
preset offers Undo; it never deletes a sound. A slot keeps the id of a sound that was
deleted since (shown as such), so the sound is back in it if it's restored."""
from __future__ import annotations

import copy
import math
from typing import TYPE_CHECKING

from PySide6.QtCore import QMimeData, QPoint, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QDrag, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QGridLayout, QHBoxLayout,
                               QLabel, QMenu, QPushButton, QSizePolicy, QSpinBox, QVBoxLayout,
                               QWidget)

from soundboard.core.diagnostics import hangwatch
from soundboard.i18n import _
from soundboard.sounds.boards import thumbs
from soundboard.ui.kit import busy
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.controls.soundticks import ROW_H, SoundTicks
from soundboard.ui.kit.dialogs import modalframe, modals
from soundboard.ui.kit.panels.panel import icon_button
from soundboard.ui.kit.wheelguard import no_wheel
from soundboard.features.sounds.overlays.overlaysettings import (
    KEYSETS, MAX_PRESETS, MAX_SIDE, PRESET_NAME_MAX, key_label, new_preset, preset_cells)
from soundboard.features.sounds.overlays.overlaywindow import (
    PIC_SHADE, PIC_SHADE_HOVER, _SHADOW, _WHITE, OverlayWindow)

if TYPE_CHECKING:
    from soundboard.features.sounds.overlays.overlay import Overlay

MIME = "application/x-onionboard-overlay-slot"
SLOT_MIN, SLOT_MAX = 24, 104   # a slot button's side (px): square, sized to fit the card
SLOT_GAP = 6
SLOT_RADIUS = 10


# ---------------------------------------------------------------------------- picking
class _OneSound(SoundTicks):
    """The sound list with one tick at most: ticking a row unticks the one before."""

    def _changed(self, it):
        if it.checkState() == Qt.CheckState.Checked:
            self.list.blockSignals(True)
            for other in self.rows():
                if other is not it:
                    other.setCheckState(Qt.CheckState.Unchecked)
            self.list.blockSignals(False)
        self.changed.emit()


class SoundPick(modalframe.ModalDialog):
    """Which sound goes on a slot: search every sound, tick one, Use sound. Clear slot
    empties it. A double-click on a sound uses it at once."""

    def __init__(self, parent, sounds, current: str | None, title: str):
        super().__init__(parent, title)
        modals.keep_open(self)
        rows = max(3, min(8, (parent.window().height() - 290) // ROW_H))
        self.ticks = _OneSound(sounds, [current] if current else [], rows)
        self.frame.add_widget(self.ticks)
        self.cleared = False
        use = self.frame.add_button(_("Use sound"), primary=True)
        clear = self.frame.add_button(_("Clear slot"))
        cancel = self.frame.add_button(_("Cancel"))
        use.clicked.connect(self.accept)
        clear.clicked.connect(self._clear)
        cancel.clicked.connect(self.reject)
        clear.setEnabled(bool(current))
        self.ticks.changed.connect(lambda: use.setEnabled(bool(self.ticks.ids())))
        use.setEnabled(bool(self.ticks.ids()))
        self.ticks.list.itemDoubleClicked.connect(self._use_now)
        self.focus_first(self.ticks.search)

    def _use_now(self, it):
        it.setCheckState(Qt.CheckState.Checked)
        self.accept()

    def _clear(self):
        self.cleared = True
        self.accept()

    def picked(self) -> str | None:
        ids = self.ticks.ids()
        return None if self.cleared or not ids else ids[0]


def pick_sound(parent, sounds, current: str | None, title: str) -> tuple[bool, str | None]:
    """(True, the sound's id or None to empty the slot), or (False, None) on Cancel."""
    dlg = SoundPick(parent, sounds, current, title)
    ok = dlg.exec() == QDialog.DialogCode.Accepted
    out = dlg.picked() if ok else None
    dlg.deleteLater()
    return ok, out


class FillSlots(modalframe.ModalDialog):
    """Pick sounds in the order they should appear in empty tiles."""

    def __init__(self, parent, sounds, limit: int):
        super().__init__(parent, _("Fill empty slots"))
        modals.keep_open(self)
        self.limit = limit
        self.selected: list[str] = []
        rows = max(3, min(8, (parent.window().height() - 310) // ROW_H))
        self.ticks = SoundTicks(sounds, [], rows)
        self.frame.add_widget(self.ticks)
        self.add = self.frame.add_button(_("Add"), primary=True)
        self.add.clicked.connect(self.accept)
        self.frame.add_button(_("Cancel")).clicked.connect(self.reject)
        self.ticks.list.itemChanged.connect(self._tick)
        self._count()
        self.focus_first(self.ticks.search)

    def _tick(self, item):
        sid = item.data(Qt.ItemDataRole.UserRole)
        if item.checkState() == Qt.CheckState.Checked:
            if sid not in self.selected:   # itemChanged also fires for other changes
                self.selected.append(sid)
        elif sid in self.selected:
            self.selected.remove(sid)
        self._count()

    def _count(self):
        n = len(self.selected)
        self.add.setText(_("Add ({n}/{limit})", n=n, limit=self.limit))
        self.add.setEnabled(0 < n <= self.limit)


# ---------------------------------------------------------------------------- a slot
class SlotButton(QPushButton):
    """One of the preset's slots, a square like the overlay's tile: its key (none past
    the ninth), and the sound's picture and name (or Empty / Deleted sound). Click (or
    Enter / Space): pick its sound. Drag it onto another slot to swap them. Right-click:
    pick or clear. `digit` is the slot's number, 1 up."""

    def __init__(self, card: PresetsCard, digit: int):
        super().__init__()
        self.card, self.digit = card, digit
        self.sid: str | None = None
        self.meta = None
        self.key = ""
        self._press: QPoint | None = None
        self._drop_hover = False
        self.setFixedSize(SLOT_MAX, SLOT_MAX)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAcceptDrops(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self.clicked.connect(lambda: card.choose(self.digit))

    def show_slot(self, key: str, sid: str | None, meta):
        """`key`: the key's label, or "" for a tile with none."""
        self.key, self.sid, self.meta = key, sid, meta
        what = meta.name if meta is not None else (_("Deleted sound") if sid else _("Empty"))
        self.setAccessibleName(_("Key {key}: {sound}", key=key, sound=what) if key else
                               _("Tile {n}: {sound}", n=self.digit, sound=what))
        self.setToolTip(self.accessibleName() + "\n" +
                        _("Click to pick a sound. Drag onto another key to swap them."))
        self.update()

    def sizeHint(self):  # noqa: N802 - Qt
        return QSize(self.width(), self.height())

    # -------------------------------------------------------------- drag to swap
    def mousePressEvent(self, e):  # noqa: N802 - Qt
        if e.button() == Qt.MouseButton.LeftButton:
            self._press = e.position().toPoint()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):  # noqa: N802 - Qt
        if (self._press is not None and self.sid
                and (e.position().toPoint() - self._press).manhattanLength()
                >= QApplication.startDragDistance()):
            self._press = None
            self.setDown(False)
            drag = QDrag(self)
            mime = QMimeData()
            mime.setData(MIME, str(self.digit).encode())
            drag.setMimeData(mime)
            drag.setPixmap(self.grab().scaled(self.width() // 2, self.height() // 2,
                                              Qt.AspectRatioMode.KeepAspectRatio,
                                              Qt.TransformationMode.SmoothTransformation))
            drag.setHotSpot(QPoint(self.width() // 4, self.height() // 4))
            with hangwatch.dragging():   # a held drag isn't a freeze
                drag.exec(Qt.DropAction.MoveAction)
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802 - Qt
        self._press = None
        super().mouseReleaseEvent(e)

    def _from(self, e) -> int | None:
        md = e.mimeData()
        if not md.hasFormat(MIME):
            return None
        try:
            d = int(bytes(md.data(MIME)).decode())
        except ValueError:
            return None
        return d if d != self.digit and d in self.card.slots else None

    def dragEnterEvent(self, e):  # noqa: N802 - Qt
        if self._from(e) is not None:
            self._drop_hover = True
            self.update()
            e.acceptProposedAction()

    def dragLeaveEvent(self, e):  # noqa: N802 - Qt
        self._drop_hover = False
        self.update()

    def dropEvent(self, e):  # noqa: N802 - Qt
        self._drop_hover = False
        d = self._from(e)
        if d is not None:
            e.acceptProposedAction()
            self.card.swap(d, self.digit)
        self.update()

    def _menu(self, pos):
        m = QMenu(self)
        m.addAction(_("Pick a sound…"), lambda: self.card.choose(self.digit))
        clear = m.addAction(_("Clear slot"), lambda: self.card.set_slot(self.digit, None))
        clear.setEnabled(bool(self.sid))
        m.exec(self.mapToGlobal(pos))

    # -------------------------------------------------------------- paint
    def paintEvent(self, e):  # noqa: N802 - Qt
        T = theme.T
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(r, SLOT_RADIUS, SLOT_RADIUS)
        hover = self.underMouse() or self._drop_hover
        p.fillPath(path, QColor(T["card_hi"] if hover or self.isDown() else T["card"]))
        meta = self.meta
        pic = None
        if meta is not None and meta.image:
            dpr = self.devicePixelRatioF()
            pic = thumbs.fitted(meta.image, math.ceil(r.width() * dpr),
                                math.ceil(r.height() * dpr), dpr,
                                PIC_SHADE_HOVER if hover else PIC_SHADE, SLOT_RADIUS,
                                waiter=self)
            if pic is not None:
                p.drawPixmap(r.topLeft(), pic)
        if meta is not None and pic is None:   # no picture: its colour down the left edge
            p.save()
            p.setClipPath(path)
            p.fillRect(QRectF(r.left(), r.top(), 4, r.height()), QColor(meta.color))
            p.restore()
        # the edge: dashed for an empty slot, the accent where a drag would drop or the
        # keyboard is
        if self._drop_hover or self.hasFocus():
            p.setPen(QPen(QColor(T["accent"]), 2))
        elif meta is None:
            pen = QPen(QColor(T["border_hi"] if hover else T["border"]), 1.2)
            pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
        else:
            p.setPen(QPen(QColor(T["border_hi"] if hover else T["border"]), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        # key badge (none on a tile past the ninth)
        f = QFont(self.font())
        small = QFont(f)
        small.setPointSizeF(f.pointSizeF() * 0.8)   # the caption size, from the body's
        small.setBold(True)
        fm = QFontMetrics(small)
        top = r.top() + 7 + fm.height() + 3
        if r.width() < 56:
            # A dense grid has room for a number, with the name in the readout.
            p.setFont(small)
            ink = QColor(T["text_hi"] if self.sid else T["muted"])
            p.setPen(_WHITE if pic is not None else ink)
            label = str(self.digit) if self.sid or self.key else "+"
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, label)
            p.end()
            return
        if self.key:
            p.setFont(small)
            badge = QRectF(r.left() + 8, r.top() + 7,
                           max(18, fm.horizontalAdvance(self.key) + 10), fm.height() + 3)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(T["badge"]))
            p.drawRoundedRect(badge, 5, 5)
            p.setPen(QColor(T["badge_text"]))
            p.drawText(badge, Qt.AlignmentFlag.AlignCenter, self.key)
        # name, or what's missing, along the bottom (as on the overlay's tile)
        f.setBold(meta is not None)
        if r.width() < 80:
            f.setPointSizeF(f.pointSizeF() * 0.8)
        p.setFont(f)
        box = QRectF(r.left() + 8, top + 2, r.width() - 14, r.bottom() - top - 8)
        if meta is not None:
            text = meta.name
        else:
            text = _("Deleted sound") if self.sid else _("Empty")
        if pic is not None:   # white with a shadow: it reads on any picture
            p.setPen(_SHADOW)
            OverlayWindow._name(p, box.translated(1, 1), text)
            p.setPen(_WHITE)
        else:
            p.setPen(QColor(T["text_hi"] if meta is not None else T["muted"]))
        OverlayWindow._name(p, box, text)
        p.end()

    def focusInEvent(self, e):  # noqa: N802 - Qt
        super().focusInEvent(e)
        self.card.describe(self)

    def focusOutEvent(self, e):  # noqa: N802 - Qt
        super().focusOutEvent(e)
        self.card.describe(self if self.underMouse() else None)

    def keyPressEvent(self, e):  # noqa: N802 - Qt
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
        elif e.key() == Qt.Key.Key_Delete and self.sid:
            self.card.set_slot(self.digit, None)
        else:
            super().keyPressEvent(e)

    def enterEvent(self, e):  # noqa: N802 - Qt
        self.card.describe(self)
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):  # noqa: N802 - Qt
        self.card.describe(self if self.hasFocus() else None)
        self.update()
        super().leaveEvent(e)


# ---------------------------------------------------------------------------- the card
class PresetsCard(QWidget):
    """What goes in the Presets card: which set the overlay shows, the buttons to make
    and change presets, and the chosen preset's slots in its keys' layout."""

    def __init__(self, overlay: Overlay, save):
        """`save(settings dict)`: apply the overlay's new settings and write them."""
        super().__init__()
        self.ov, self._save = overlay, save
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)

        row = QHBoxLayout()
        row.setSpacing(12)
        label = QLabel(_("Overlay shows"))
        label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        row.addWidget(label)   # (the dropdown gives up room first, never the words)
        self.pick = QComboBox()
        self.pick.setAccessibleName(_("Overlay shows"))
        self.pick.setMaximumWidth(320)
        # a long name is cut with "…" rather than squeezing the row (or the window) wider
        self.pick.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.pick.setMinimumContentsLength(6)
        self.pick.currentIndexChanged.connect(self._picked)
        no_wheel(self.pick)
        row.addWidget(self.pick, 10)   # it takes the room first, up to its widest
        self.new = QPushButton(_("New preset"))
        self.new.clicked.connect(self.add)
        row.addWidget(self.new)
        self.more = icon_button("more", _("More options"))
        self.more.clicked.connect(self._menu)
        row.addWidget(self.more)
        row.addStretch(1)
        v.addLayout(row)

        self.tools = QWidget()   # what you can do to the preset showing
        t = QHBoxLayout(self.tools)
        t.setContentsMargins(0, 0, 0, 0)
        t.setSpacing(8)
        self.shape = QPushButton(_("Grid") + " ▾")
        self.shape.setToolTip(_("How the overlay shows this preset in a game"))
        self.shape.clicked.connect(self._shapes)
        t.addWidget(self.shape)
        self.cols, self.rows = QSpinBox(), QSpinBox()
        for box, name in ((self.cols, _("Columns")), (self.rows, _("Rows"))):
            box.setRange(1, MAX_SIDE)
            box.setKeyboardTracking(False)
            box.setAccessibleName(name)
            box.setToolTip(name)
            box.valueChanged.connect(self._shaped)
            no_wheel(box)
        t.addWidget(self.cols)
        t.addWidget(QLabel("×"))
        t.addWidget(self.rows)
        t.addSpacing(6)
        t.addWidget(QLabel(_("Size")))
        self.size_pick = QComboBox()
        self.size_pick.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.size_pick.setAccessibleName(_("Size"))
        no_wheel(self.size_pick)
        self.size_pick.activated.connect(self._size_changed)
        t.addWidget(self.size_pick)
        t.addStretch(1)
        v.addWidget(self.tools)

        self.action_row = QWidget()
        actions = QHBoxLayout(self.action_row)
        actions.setContentsMargins(0, 0, 0, 0)
        self.fill = QPushButton(_("Fill empty slots"))
        self.fill.setObjectName("primary")
        self.fill.clicked.connect(self._fill)
        actions.addWidget(self.fill)
        self.count = QLabel()
        self.count.setObjectName("hint")
        actions.addWidget(self.count)
        actions.addStretch()
        preview = QPushButton(_("Preview"))
        preview.clicked.connect(lambda: self.ov.preview(6))
        actions.addWidget(preview)
        v.addWidget(self.action_row)
        self.detail = QLabel()
        self.detail.setObjectName("hint")
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        self.detail.setWordWrap(True)
        self.detail.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        v.addWidget(self.detail)
        self.grid_box = QWidget()
        self.grid = g = QGridLayout(self.grid_box)
        g.setContentsMargins(0, 0, 0, 0)
        g.setSpacing(SLOT_GAP)
        g.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.slots: dict[int, SlotButton] = {}   # slot number (1 up) -> its button
        self.grid_box.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        v.addWidget(self.grid_box)

        self.hint = QLabel()
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)
        v.addWidget(self.hint)
        self._laid_for: tuple | None = None
        self.refresh()

    # -------------------------------------------------------------- show
    def _preset(self) -> dict | None:
        return self.ov.preset()

    def refresh(self):
        """Show the overlay's current presets (after any change, here or in a game)."""
        s, p = self.ov.s, self._preset()
        self.pick.blockSignals(True)
        self.pick.clear()
        self.pick.addItem(_("Follow Sounds"), "")
        for q in s.presets:
            self.pick.addItem(q["name"], q["id"])
        self.pick.setCurrentIndex(max(0, self.pick.findData(s.preset)))
        self.pick.blockSignals(False)
        self.pick.setToolTip(self.pick.currentText())
        full = len(s.presets) >= MAX_PRESETS
        self.new.setEnabled(not full)
        self.new.setToolTip(_("You have the most presets there can be ({n}): delete one first",
                              n=MAX_PRESETS) if full else
                            _("A new set of sounds for the overlay, in any grid"))
        self.more.setVisible(p is not None)
        self.action_row.setVisible(p is not None)
        self.detail.setVisible(p is not None)
        self.tools.setVisible(p is not None)
        self.grid_box.setVisible(p is not None)
        ks: dict = KEYSETS[s.keys]
        if p is not None:
            for box, n in ((self.cols, p["cols"]), (self.rows, p["rows"])):
                box.blockSignals(True)
                box.setValue(n)
                box.blockSignals(False)
            cells = preset_cells(p, ks)
            empty = self._empty(p)
            self.count.setText(f"{len(cells) - len(empty)} / {len(cells)}")
            self.fill.setEnabled(bool(empty and self.ov.host.cfg.sounds))
            self.size_pick.clear()
            # no size of its own: the overlay's Size above
            self.size_pick.addItem(_("Default ({percent}%)", percent=s.scale), None)
            sizes = {60, 75, 100, 125, 150, 175, 200, 250, 300, p.get("scale", 100)}
            for size in sorted(sizes):
                self.size_pick.addItem(_("{percent}%", percent=size), size)
            if "scale" in p:
                self.size_pick.setCurrentIndex(self.size_pick.findData(p["scale"]))
            laid = (p["cols"], p["rows"], s.keys)
            if laid != self._laid_for:   # the slots laid out like the overlay's tiles
                for b in self.slots.values():
                    self.grid.removeWidget(b)
                    b.hide()
                    b.deleteLater()
                self.slots = {}
                for at, (si, __) in enumerate(cells):
                    b = self.slots[si + 1] = SlotButton(self, si + 1)
                    self.grid.addWidget(b, at // p["cols"], at % p["cols"])
                self._laid_for = laid
                self._fit_slots()
            by_id = {m.id: m for m in self.ov.host.cfg.sounds}
            for si, key in cells:
                sid = p["slots"][si] if si < len(p["slots"]) else None
                self.slots[si + 1].show_slot(key_label(key) if key else "", sid,
                                             by_id.get(sid or ""))
            active = next((b for b in self.slots.values() if b.underMouse() or b.hasFocus()), None)
            self.describe(active)
            keys = " / ".join(key_label(ks[k]) for k in ("prev", "next", "preset"))
            self.hint.setText(_("In a game, {key} switches presets.", key=keys)
                              + (" " + _("Tiles past 9 have no key: click them in the overlay.")
                                 if len(cells) > 9 else ""))
        else:
            self.hint.setText(_("Nine tiles a page, in the same order as your pads. Drag pads "
                                "in the Sounds tab to rearrange them.")
                              + (" " + _("In a game, {key} switches presets.",
                                         key=key_label(ks["preset"])) if s.presets else ""))

    def describe(self, button):
        if button is None:
            self.detail.setText(_("Click to pick a sound. Drag onto another key to swap them."))
        else:
            text = button.accessibleName()
            self.detail.setText(self.detail.fontMetrics().elidedText(
                text, Qt.TextElideMode.ElideRight, self.width()))

    def _fit_slots(self):
        """Square slots as big as the card's width allows for the columns, within
        SLOT_MIN … SLOT_MAX."""
        p = self._preset()
        if p is None or not self.slots:
            return
        room = self.width()
        hint = _("Click to pick a sound. Drag onto another key to swap them.")
        metrics = self.detail.fontMetrics()
        bounds = metrics.boundingRect(0, 0, room, 1000, Qt.TextFlag.TextWordWrap, hint)
        self.detail.setMinimumHeight(bounds.height())
        side = (room - (p["cols"] - 1) * SLOT_GAP) // p["cols"]
        side = max(SLOT_MIN, min(SLOT_MAX, side))
        for b in self.slots.values():
            if b.width() != side:
                b.setFixedSize(side, side)

    def resizeEvent(self, e):  # noqa: N802 - Qt
        super().resizeEvent(e)
        self._fit_slots()

    # -------------------------------------------------------------- change
    def _commit(self, presets: list[dict], active: str):
        d = self.ov.s.to_dict()
        d["presets"], d["preset"] = presets, active
        self._save(d)
        self.refresh()

    def _menu(self):
        menu = QMenu(self)
        menu.addAction(_("Rename"), self.rename)
        twin = menu.addAction(_("Duplicate"), self.duplicate)
        twin.setEnabled(len(self.ov.s.presets) < MAX_PRESETS)
        menu.addSeparator()
        menu.addAction(_("Delete"), self.delete)
        menu.exec(self.more.mapToGlobal(self.more.rect().bottomLeft()))
        menu.deleteLater()

    def _shapes(self):
        menu = QMenu(self)
        for c, r in ((3, 3), (9, 1), (1, 9), (4, 4), (5, 2), (10, 10)):
            action = menu.addAction(f"{c} × {r}")
            action.setCheckable(True)
            action.setChecked(self.ov.grid() == (c, r))
            action.triggered.connect(lambda checked, x=c, y=r: self.set_grid(x, y))
        menu.exec(self.shape.mapToGlobal(self.shape.rect().bottomLeft()))
        menu.deleteLater()

    def _size_changed(self, index):
        p = self._preset()
        if p is None:
            return
        presets = copy.deepcopy(self.ov.s.presets)
        q = presets[self.ov.s.presets.index(p)]
        size = self.size_pick.itemData(index)
        if size is None:
            q.pop("scale", None)
        else:
            q["scale"] = size
        self._commit(presets, p["id"])

    def _empty(self, p):
        return [i for i, key in preset_cells(p, KEYSETS[self.ov.s.keys]) if not p["slots"][i]]

    def _fill(self):
        p = self._preset()
        if p is None or not (empty := self._empty(p)):
            return
        dlg = FillSlots(self, self.ov.host.cfg.sounds, len(empty))
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted and self._preset() == p:
                presets = copy.deepcopy(self.ov.s.presets)
                q = presets[self.ov.s.presets.index(p)]
                for i, sid in zip(empty, dlg.selected):
                    q["slots"][i] = sid
                self._commit(presets, p["id"])
        finally:
            dlg.deleteLater()

    def _shaped(self, *_args):
        self.set_grid(self.cols.value(), self.rows.value())

    def set_grid(self, cols, rows):
        """Columns or rows changed: slots past the new grid keep their sounds (hidden),
        so making it bigger again brings them back."""
        p = self._preset()
        if p is None:
            return
        presets = copy.deepcopy(self.ov.s.presets)
        q = next(q for q in presets if q["id"] == p["id"])
        q["cols"], q["rows"] = cols, rows
        q["slots"] += [None] * max(0, q["cols"] * q["rows"] - len(q["slots"]))
        self._commit(presets, p["id"])

    def _picked(self, i: int):
        self._commit(copy.deepcopy(self.ov.s.presets), self.pick.itemData(i) or "")

    def _name(self, title: str, verb: str, text: str) -> str | None:
        return modalframe.ask_text(self, title, _("Name"), text, verb=verb,
                                   max_len=PRESET_NAME_MAX)

    def add(self):
        presets = copy.deepcopy(self.ov.s.presets)
        if len(presets) >= MAX_PRESETS:
            return
        name = self._name(_("New preset"), _("Create"),
                          _("Preset {n}", n=len(presets) + 1))
        if not name:
            return
        p = new_preset(name, presets)
        presets.append(p)
        self._commit(presets, p["id"])

    def rename(self):
        p = self._preset()
        if p is None:
            return
        name = self._name(_("Rename preset"), _("Rename"), p["name"])
        if not name:
            return
        presets = copy.deepcopy(self.ov.s.presets)
        next(q for q in presets if q["id"] == p["id"])["name"] = name[:PRESET_NAME_MAX]
        self._commit(presets, p["id"])

    def duplicate(self):
        p = self._preset()
        presets = copy.deepcopy(self.ov.s.presets)
        if p is None or len(presets) >= MAX_PRESETS:
            return
        twin = new_preset(_("{name} copy", name=p["name"]), presets)
        twin = {**copy.deepcopy(p), "id": twin["id"], "name": twin["name"]}
        presets.insert(presets.index(next(q for q in presets if q["id"] == p["id"])) + 1, twin)
        self._commit(presets, twin["id"])

    def delete(self):
        p = self._preset()
        if p is None:
            return
        before = self.ov.s.presets
        at = before.index(p)
        self._commit([q for q in before if q["id"] != p["id"]], "")

        def undo():
            current = list(self.ov.s.presets)
            if len(current) < MAX_PRESETS and not any(q["id"] == p["id"] for q in current):
                current.insert(at, p)
                self._commit(current, p["id"])
        busy.toast(self.window(), _("Deleted the preset {name}. Your sounds are still there.",
                                    name=p["name"]), "ok", action=(_("Undo"), undo))

    def set_slot(self, digit: int, sid: str | None):
        p = self._preset()
        if p is None:
            return
        presets = copy.deepcopy(self.ov.s.presets)
        q = next(q for q in presets if q["id"] == p["id"])
        q["slots"][digit - 1] = sid
        self._commit(presets, p["id"])

    def choose(self, digit: int):
        p = self._preset()
        if p is None:
            return
        key = self.slots[digit].key
        ok, sid = pick_sound(self, self.ov.host.cfg.sounds, p["slots"][digit - 1],
                             _("Sound for key {key}", key=key) if key else
                             _("Sound for tile {n}", n=digit))
        if self._preset() != p or digit not in self.slots:
            return
        if ok:
            self.set_slot(digit, sid)
        self.slots[digit].setFocus()

    def swap(self, a: int, b: int):
        p = self._preset()
        if p is None:
            return
        presets = copy.deepcopy(self.ov.s.presets)
        q = next(q for q in presets if q["id"] == p["id"])
        q["slots"][a - 1], q["slots"][b - 1] = q["slots"][b - 1], q["slots"][a - 1]
        self._commit(presets, p["id"])
