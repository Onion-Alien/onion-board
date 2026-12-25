"""Settings → Overlay → Overlay builder: make your own sets of sounds for the in-game overlay,
in a grid of any size (1 to 10 columns and rows; the first nine tiles on the number keys),
and pick which one it shows ("Follow Sounds" shows the Sounds tab's category, nine pads a
page, as before).

Changes apply at once, like in Settings: there's nothing to save. Deleting a
preset offers Undo; it never deletes a sound. A slot keeps the id of a sound that was
deleted since (shown as such), so the sound is back in it if it's restored."""
from __future__ import annotations

import copy
import html
import logging
import math
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QMimeData, QPoint, QRectF, QSize, Qt
from PySide6.QtGui import (QColor, QDrag, QFont, QFontMetrics, QPainter,
                           QPainterPath, QPen)
from PySide6.QtWidgets import (QApplication, QBoxLayout, QDialog, QGridLayout,
                               QHBoxLayout, QLabel, QMenu, QPushButton, QSizePolicy, QSpinBox,
                               QStyle, QStyleOptionComboBox, QVBoxLayout, QWidget)

from soundboard.control.hotkeys import pads
from soundboard.core.diagnostics import hangwatch
from soundboard.core.reports import usage
from soundboard.i18n import _, ngettext
from soundboard.sounds.boards import tags, thumbs
from soundboard.ui.kit import busy
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.controls.choicetile import FoldPill
from soundboard.ui.kit.controls.cutcombo import CutCombo
from soundboard.ui.kit.controls.soundticks import ROW_H, SoundTicks
from soundboard.ui.kit.dialogs import modalframe, modals
from soundboard.ui.kit.panels.panel import icon_button
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.wheelguard import no_wheel
from soundboard.features.sounds.library.padbatch import count
from soundboard.features.sounds.overlays import overlaypad
from soundboard.features.sounds.overlays.overlaylook import look
from soundboard.features.sounds.overlays.overlayface import (
    PIC_SHADE, PIC_SHADE_HOVER, _SHADOW, _WHITE, OverlayFace)
from soundboard.features.sounds.overlays.overlaysettings import (
    KEYSETS, MAX_PRESETS, MAX_SIDE, PRESET_NAME_MAX, key_label, new_preset, preset_cells)
from soundboard.features.sounds.overlays.presetparts import (
    STARTERS, LookPanel, Starters, flow_row, with_label)

if TYPE_CHECKING:
    from soundboard.features.sounds.overlays.overlay import Overlay

log = logging.getLogger(__name__)

MIME = "application/x-onionboard-overlay-slot"
SLOT_MIN, SLOT_MAX = 20, 104   # a slot button's side (px): square, sized to fit the card
SLOT_BIG = 240   # the biggest, where they fill a height
SLOT_GAP = 6
SLOT_PAD = 8   # the overlay's background round the slots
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


# ---------------------------------------------------------------------------- the controls
class PresetPick(CutCombo):
    """The presets' names, a long one cut with "…". As wide as `room` lets it, up to WIDE,
    whatever it says: the buttons after it stay put."""
    NARROW, WIDE = 90, 320

    def __init__(self):
        super().__init__(whole_names=True)
        self.room = self.WIDE
        self.setMinimumWidth(self.NARROW)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        # (wheelguard.snug_combo: sized here. It capped the box at the room it had when it
        # was first styled: opened in a narrow window, it stayed that narrow)
        self.setProperty("snug", False)

    def width_for(self, words: str) -> int:
        """How wide the box has to be to show `words` whole."""
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        field = self.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, opt,
                                            QStyle.SubControl.SC_ComboBoxEditField, self)
        return self.fontMetrics().horizontalAdvance(words) + opt.rect.width() - field.width()

    def set_room(self, room: int):
        room = max(self.NARROW, min(self.WIDE, room))
        if room != self.room:
            self.room = room
            self.updateGeometry()

    def sizeHint(self):  # noqa: N802 - Qt
        return QSize(self.room, super().sizeHint().height())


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
        self.button = ""   # its gamepad button
        self._press: QPoint | None = None
        self._drop_hover = False
        self.setFixedSize(SLOT_MAX, SLOT_MAX)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAcceptDrops(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self.clicked.connect(lambda: card.choose(self.digit))

    def show_slot(self, key: str, sid: str | None, meta, button: str = ""):
        """`key`: the key's label, or "" for a tile with none. `button`: its gamepad one."""
        self.key, self.sid, self.meta, self.button = key, sid, meta, button
        what = meta.name if meta is not None else (_("Deleted sound") if sid else _("Empty"))
        self.setAccessibleName(_("Key {key}: {sound}", key=key, sound=what) if key else
                               _("Tile {n}: {sound}", n=self.digit, sound=what))
        if button:
            self.setAccessibleName(self.accessibleName() + " · " + pads.pretty(button))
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
        if self.card.pad_in_use():
            m.addSeparator()
            icons.set_icon(m.addAction(_("Gamepad button…"),
                                       lambda: self.card.ask_button(self.digit)), "gamepad")
        if self.button:
            m.addAction(_("Remove {button}", button=pads.pretty(self.button)),
                        lambda: self.card.set_button(self.digit, ""))
        m.exec(self.mapToGlobal(pos))

    # -------------------------------------------------------------- paint
    def paintEvent(self, e):  # noqa: N802 - Qt
        T, L = theme.T, look(self.card.ov)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(r, SLOT_RADIUS, SLOT_RADIUS)
        hover = self.underMouse() or self._drop_hover
        meta = self.meta
        lit = hover or self.isDown()
        if meta is not None:
            p.fillPath(path, QColor(L["tile_hi"] if lit else L["tile"]))
        elif lit:   # an empty tile is only its outline, as on the overlay
            p.fillPath(path, QColor(theme.mix(L["panel"], L["panel_text"], 0.08)))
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
            pen = QPen(QColor(L["panel_muted"] if hover else L["panel_edge"]), 1.2)
            pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
        else:
            p.setPen(QPen(QColor(T["border_hi"] if hover else L["tile_edge"]), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        # key badge (none on a tile past the ninth)
        f = QFont(self.font())
        small = QFont(f)
        small.setPointSizeF(f.pointSizeF() * 0.8)   # the caption size, from the body's
        small.setBold(True)
        fm = QFontMetrics(small)
        top = r.top() + 7 + fm.height() + 3
        if r.width() < 46:
            # A dense grid has room for a number, with the name in the readout.
            p.setFont(small)
            ink = QColor(L["tile_text"] if meta is not None else L["panel_muted"])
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
        if self.button:   # its gamepad button, top right as on the overlay
            p.setFont(small)
            taken = max(18, fm.horizontalAdvance(self.key) + 10) + 4 if self.key else 0
            text = fm.elidedText(pads.short(self.button), Qt.TextElideMode.ElideRight,
                                 max(0, int(r.width() - 26 - taken)))
            if text and text != "…":
                wide = fm.horizontalAdvance(text) + 10
                badge = QRectF(r.right() - 8 - wide, r.top() + 7, wide, fm.height() + 3)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(T["badge"]))
                p.drawRoundedRect(badge, 5, 5)
                p.setPen(QColor(T["badge_text"]))
                p.drawText(badge, Qt.AlignmentFlag.AlignCenter, text)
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
            OverlayFace._name(p, box.translated(1, 1), text)
            p.setPen(_WHITE)
        else:
            p.setPen(QColor(L["tile_text"] if meta is not None else L["panel_muted"]))
        OverlayFace._name(p, box, text)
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


class SlotGrid(QWidget):
    """What the slots sit on: the overlay's background, in its colour."""

    def __init__(self, card: PresetsCard):
        super().__init__()
        self.card = card

    def paintEvent(self, e):  # noqa: N802 - Qt
        slots = list(self.card.slots.values())
        if not slots:
            return
        area = slots[0].geometry().united(slots[-1].geometry())
        r = QRectF(area).adjusted(-SLOT_PAD + 0.5, -SLOT_PAD + 0.5, SLOT_PAD - 0.5,
                                  SLOT_PAD - 0.5)
        L = look(self.card.ov)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg = QColor(L["panel"])
        bg.setAlpha(round(255 * self.card.ov.opacity() / 100))
        p.setBrush(bg)
        p.setPen(QPen(QColor(L["panel_edge"]), 1))
        p.drawRoundedRect(r, SLOT_RADIUS + 2, SLOT_RADIUS + 2)
        p.end()


# ---------------------------------------------------------------------------- the card
class PresetsCard(QWidget):
    """What goes in the Overlay builder card: which set the overlay shows, the buttons to make
    and change presets, and the chosen preset's slots in its keys' layout."""

    def __init__(self, overlay: Overlay, save, edit=None):
        """`save(settings dict)`: apply the overlay's new settings and write them. `edit()`:
        open the overlay editor. The editor's own Sounds tab has none: that one is only the
        sounds, how they look is changed in Settings."""
        super().__init__()
        self.ov, self._save, self._whole = overlay, save, edit is not None
        both = QVBoxLayout(self)
        both.setContentsMargins(0, 0, 0, 0)
        both.setSpacing(10)
        self._tall = 0   # the height the slots may fill (0: SLOT_MAX each at most)
        # the buttons and the slots: the editor puts them side by side
        self.controls, self.board = QWidget(), QWidget()
        self.controls.setObjectName("overlaybuilder")
        for part in (self.controls, self.board):
            box = QVBoxLayout(part)
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(10)
            both.addWidget(part)
            part.setMinimumWidth(1)   # (its rows follow the width, they never set it)
            part.installEventFilter(self)
        v = self.controls.layout()
        assert isinstance(v, QVBoxLayout)

        shows, row = flow_row()
        self.pick = PresetPick()
        self.pick.setAccessibleName(_("Overlay shows"))
        self.pick.currentIndexChanged.connect(self._picked)
        no_wheel(self.pick)
        self.pick_box = with_label(_("Overlay shows"), self.pick)
        label = self.pick_box.findChild(QLabel)
        assert isinstance(label, QLabel)
        self.pick_words = label
        self.pick_words.setProperty("keepline", True)   # (one line: it goes above instead)
        row.addWidget(self.pick_box)
        self.new = QPushButton(_("New preset"))
        self.new.setCheckable(True)
        icons.set_icon(self.new, "plus", size=16)
        self.new.toggled.connect(self._show_starters)
        self.more = icon_button("more", _("More options"))
        self.more.clicked.connect(self._menu)
        self.make_box = with_label("", self.new, self.more)
        row.addWidget(self.make_box)
        v.addWidget(shows)

        self.follow = QLabel()
        self.follow.setObjectName("hint")
        self.follow.setWordWrap(True)
        v.addWidget(self.follow)
        self.starters = Starters(bool(self.ov.host.cfg.sounds))
        self.starters.create_btn.clicked.connect(self.add)

        self.tools, t = flow_row()   # what you can do to the preset showing
        self.edit = QPushButton(_("Edit overlay"))
        self.edit.setObjectName("primary")
        self.edit.setToolTip(_("Pick its buttons, drag them where you want, and choose where it "
                               "opens"))
        icons.set_icon(self.edit, "edit", "on_accent", size=16)
        t.addWidget(self.edit)
        if edit is not None:
            self.edit.clicked.connect(lambda: edit())
        self.shape = QPushButton(_("Grid") + " ▾")
        self.shape.setToolTip(_("How the overlay shows this preset in a game"))
        self.shape.clicked.connect(self._shapes)
        self.cols, self.rows = QSpinBox(), QSpinBox()
        for box, name in ((self.cols, _("Columns")), (self.rows, _("Rows"))):
            box.setRange(1, MAX_SIDE)
            box.setKeyboardTracking(False)
            box.setAlignment(Qt.AlignmentFlag.AlignCenter)
            box.setAccessibleName(name)
            box.setToolTip(name)
            box.valueChanged.connect(self._shaped)
            no_wheel(box)
        self.grid_controls = with_label("", self.shape, self.cols, QLabel("×"), self.rows)
        t.addWidget(self.grid_controls)
        self.preview = QPushButton(_("Preview"))
        icons.set_icon(self.preview, "eye", size=16)
        self.preview.setToolTip(_("Shows the overlay for a few seconds, to see how it looks; "
                                  "any click or key closes it"))
        self.ov.preview_button(self.preview)
        t.addWidget(self.preview)
        # opens the part under this row, so it's last and folds: not a second filled button
        self.appearance = FoldPill(_("Appearance"), "palette")
        self.appearance.setFocusPolicy(Qt.FocusPolicy.TabFocus)   # (no ring from a click)
        t.addWidget(self.appearance)
        v.addWidget(self.tools)

        for b in (self.edit, self.appearance, self.preview):
            b.setVisible(self._whole)
        self.looks = LookPanel(self.ov, self.set_look)
        self.appearance.toggled.connect(self._show_looks)
        v.addWidget(self.looks)
        v.addWidget(self.starters)

        self.action_row, actions = flow_row()
        self.fill = QPushButton(_("Fill empty slots"))
        self.fill.setObjectName("primary")
        self.fill.clicked.connect(self._fill)
        actions.addWidget(self.fill)
        self.whole = QPushButton(_("Categories") + " ▾")
        self.whole.setToolTip(
            _("Adds every sound in a category. The grid grows to fit them.") + "\n"
            + _("Click one with a tick to take its sounds off again."))
        self.whole.clicked.connect(self._categories)
        actions.addWidget(self.whole)
        self.count = QLabel()   # last: its width changes, and nothing is after it to move
        self.count.setObjectName("hint")
        self.count.setMinimumHeight(self.preview.sizeHint().height())
        actions.addWidget(self.count)
        v.addWidget(self.action_row)
        v = self.board.layout()
        assert isinstance(v, QVBoxLayout)
        self.detail = QLabel()
        self.detail.setObjectName("hint")
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        self.detail.setWordWrap(True)
        self.detail.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.detail.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        v.addWidget(self.detail)
        self.grid_box = SlotGrid(self)
        self.grid = g = QGridLayout(self.grid_box)
        g.setContentsMargins(SLOT_PAD, SLOT_PAD, SLOT_PAD, SLOT_PAD)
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

    @staticmethod
    def _keep_focus(going: QWidget, to: QWidget):
        """Before `going` is hidden or rebuilt: the keyboard moves to `to` if it was in there,
        rather than to whatever comes first in the window."""
        if (f := QApplication.focusWidget()) is not None and going.isAncestorOf(f):
            to.setFocus()

    def _show_looks(self, on: bool):
        if not on:
            self._keep_focus(self.looks, self.appearance)
        self.looks.setVisible(on)

    def _show_starters(self):
        creating = self.new.isChecked()
        if creating:
            self._keep_focus(self.grid_box, self.new)
            self._keep_focus(self.looks, self.new)
        self.starters.setVisible(self._preset() is None or creating)
        self.tools.setVisible(not creating and (self._whole or self._preset() is not None))
        self.looks.setVisible(not creating and self.appearance.isChecked())
        editing = self._preset() is not None and not creating
        for part in (self.action_row, self.detail, self.grid_box, self.hint):
            part.setVisible(editing)

    def refresh(self):
        """Show the overlay's current presets (after any change, here or in a game)."""
        self._stale = False
        s, p = self.ov.s, self._preset()
        if p is None or (p["cols"], p["rows"], s.keys) != self._laid_for:
            self._keep_focus(self.grid_box, self.pick)
        self.pick.blockSignals(True)
        self.pick.clear()
        self.pick.addItem(_("Follow Sounds"), "")
        for q in s.presets:
            self.pick.addItem(q["name"], q["id"])
        self.pick.setCurrentIndex(max(0, self.pick.findData(s.preset)))
        self.pick.blockSignals(False)
        full = len(s.presets) >= MAX_PRESETS
        self.new.setEnabled(not full)
        self.new.setToolTip(_("You have the most presets there can be ({n}): delete one first",
                              n=MAX_PRESETS) if full else
                            _("A new set of sounds for the overlay, in any grid"))
        self.make_box.setVisible(p is not None)
        self.starters.populate.setEnabled(bool(self.ov.host.cfg.sounds))
        if full or p is None:
            self.new.setChecked(False)
        self._show_starters()
        self.starters.setEnabled(not full)
        self.starters.setToolTip(self.new.toolTip() if full else "")
        self.follow.setVisible(p is None)
        self.more.setVisible(p is not None)
        self.grid_controls.setVisible(p is not None)
        self.looks.refresh()
        self.grid_box.update()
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
            laid = (p["cols"], p["rows"], s.keys)
            if laid != self._laid_for:
                self.grid_box.setUpdatesEnabled(False)   # (no half-built grid shown)
                # the slots laid out like the overlay's tiles
                for b in self.slots.values():
                    self.grid.removeWidget(b)
                    b.hide()
                    b.deleteLater()
                self.slots = {}
                for at, (si, __) in enumerate(cells):
                    b = self.slots[si + 1] = SlotButton(self, si + 1)
                    self.grid.addWidget(b, at // p["cols"], at % p["cols"])
                    b.show()
                self._laid_for = laid
                self._fit_slots()
                self.grid_box.setUpdatesEnabled(True)
            by_id = {m.id: m for m in self.ov.host.cfg.sounds}
            for si, key in cells:
                sid = p["slots"][si] if si < len(p["slots"]) else None
                self.slots[si + 1].show_slot(key_label(key) if key else "", sid,
                                             by_id.get(sid or ""),
                                             p.get("pads", {}).get(str(si), ""))
            active = next((b for b in self.slots.values() if b.underMouse() or b.hasFocus()), None)
            self.describe(active)
            self._fit_slots()
            keys = key_label(ks["preset"])
            self.hint.setText(_("In a game, {key} switches presets.", key=keys)
                              + " " + _("Or click the arrows at the top of the overlay.")
                              + (" " + _("Tiles past 9 have no key: click them in the overlay.")
                                 if len(cells) > 9 else "")
                              + (" " + _("Right-click a tile to give it a gamepad button.")
                                 if self.pad_in_use() else ""))
        else:
            self.follow.setText(_("Nine tiles a page, in the same order as your pads. Drag pads "
                                "in the Sounds tab to rearrange them.")
                              + (" " + _("In a game, {key} switches presets.",
                                         key=key_label(ks["preset"])) if s.presets else ""))

    def describe(self, button):
        if button is None:
            self.detail.setText(_("Click to pick a sound. Drag onto another key to swap them."))
        else:
            text = button.accessibleName()
            self.detail.setText(self.detail.fontMetrics().elidedText(
                text, Qt.TextElideMode.ElideRight, self.board.width()))

    def _fit_slots(self):
        """Square slots as big as the card's width allows for the columns, within
        SLOT_MIN … SLOT_MAX."""
        p = self._preset()
        if p is None or not self.slots:
            return
        room = self.board.width() - 2 * SLOT_PAD
        hint = _("Click to pick a sound. Drag onto another key to swap them.")
        metrics = self.detail.fontMetrics()
        bounds = metrics.boundingRect(0, 0, self.board.width(), 1000,
                                      Qt.TextFlag.TextWordWrap, hint)
        self.detail.setMinimumHeight(bounds.height())
        side = (room - (p["cols"] - 1) * SLOT_GAP) // p["cols"]
        most = SLOT_MAX
        if self._tall:
            spare = self._tall - 2 * SLOT_PAD - (p["rows"] - 1) * SLOT_GAP
            most = max(SLOT_MAX, min(SLOT_BIG, spare // p["rows"]))
        side = max(SLOT_MIN, min(most, side))
        for b in self.slots.values():
            if b.width() != side:
                b.setFixedSize(side, side)

    def fill_height(self, tall: int):
        """The slots grow to fill this height (px) and sit in the middle: the editor."""
        self._tall = tall
        self.grid.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.detail.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.hint.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self._fit_slots()

    def eventFilter(self, obj, ev):  # noqa: N802 - Qt
        if ev.type() == QEvent.Type.Resize:
            if obj is self.controls:
                self._fit_pick()
            elif obj is self.board:
                self._fit_slots()
        elif ev.type() == QEvent.Type.LayoutRequest and obj is self.controls:
            self._fit_pick()   # a wider font: the same width may not do
        return False

    def _fit_pick(self):
        """The preset's name takes what New preset and ⋯ leave of the row, or a row of its
        own where that's too little, with its label above it where even that is."""
        row = self.pick_box.layout()
        assert isinstance(row, QHBoxLayout)
        words = (self.pick_words.fontMetrics().horizontalAdvance(self.pick_words.text())
                 + row.spacing() + 1)
        whole = self.controls.width() - row.contentsMargins().right()
        need = self.pick.width_for(_("Follow Sounds"))
        room = whole - words
        beside = room - self.new.sizeHint().width() - self.more.width() - 8 - 14
        above = room < need
        way = QBoxLayout.Direction.TopToBottom if above else QBoxLayout.Direction.LeftToRight
        if row.direction() != way:   # (only when it changes: no resize loop)
            row.setDirection(way)
        self.pick.set_room(whole if above else beside if beside >= max(150, need) else room)

    # -------------------------------------------------------------- change
    def _commit(self, presets: list[dict], active: str):
        d = self.ov.s.to_dict()
        d["presets"], d["preset"] = presets, active
        self._apply(d)

    def _apply(self, d: dict):
        """Save, then show it, once: Settings refreshes this card itself as it saves."""
        self._stale = True
        self._save(d)
        if self._stale:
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
        for c, r in (*STARTERS, (9, 1), (1, 9), (10, 10)):
            action = menu.addAction(f"{c} × {r}")
            action.setCheckable(True)
            action.setChecked(self.ov.grid() == (c, r))
            action.triggered.connect(lambda checked, x=c, y=r: self.set_grid(x, y))
        menu.exec(self.shape.mapToGlobal(self.shape.rect().bottomLeft()))
        menu.deleteLater()

    def set_look(self, key: str, value):
        """`key` ("scale", "opacity", "bg", "tile") of the preset showing, or of the whole
        overlay with Follow Sounds. None or "": back to the default."""
        p = self._preset()
        if p is None:
            if value is None:
                return
            d = self.ov.s.to_dict()
            d[key] = value
            self._apply(d)
            return
        presets = copy.deepcopy(self.ov.s.presets)
        q = next(q for q in presets if q["id"] == p["id"])
        if value:
            q[key] = value
        else:
            q.pop(key, None)
        self._commit(presets, p["id"])

    def _categories(self):
        menu = self.category_menu()
        menu.exec(self.whole.mapToGlobal(self.whole.rect().bottomLeft()))
        menu.deleteLater()

    def category_menu(self) -> QMenu:
        """All sounds, then each category (and what's inside it) with how many it has. A tick:
        its sounds are on the tiles, and a click takes them off."""
        cfg = self.ov.host.cfg
        views = [("", "", _("All sounds"))]
        for c in cfg.categories:
            views.append((c, "", c))
            views += [(c, sub, f"{c} / {sub}") for sub in cfg.subcategories.get(c, [])]
        menu = QMenu(self)
        for cat, sub, text in views:
            n = len(self._in(cat, sub))
            on = self._is_on(cat, sub)
            a = menu.addAction(f"{text}  ({n})".replace("&", "&&"),
                               lambda c=cat, s=sub, t=text, change=self.remove_category if on
                               else self.add_category: change(c, s, t))
            a.setCheckable(True)
            a.setChecked(on)
            a.setEnabled(n > 0)
        return menu

    def _in(self, cat: str, sub: str) -> list[str]:
        cfg = self.ov.host.cfg
        return [m.id for m in cfg.sounds
                if tags.in_view(m.tags, cat, sub, cfg.hidden_from_all)]

    def _is_on(self, cat: str, sub: str) -> bool:
        """Is every sound of it on a tile, or as many as there's room for?"""
        p = self._preset()
        if p is None or not (its := set(self._in(cat, sub))):
            return False
        shown = {p["slots"][i] for i, __ in preset_cells(p, KEYSETS[self.ov.s.keys])}
        full = p["cols"] == p["rows"] == MAX_SIDE and not self._empty(p)
        return its <= shown or full and bool(its & shown)

    def remove_category(self, cat: str, sub: str, name: str):
        """Every sound of a category off the tiles (the ones past a smaller grid too, or
        making it bigger brought them back). The other sounds stay where they are."""
        p = self._preset()
        if p is None:
            return
        before, its = copy.deepcopy(p), set(self._in(cat, sub))
        presets = copy.deepcopy(self.ov.s.presets)
        q = next(q for q in presets if q["id"] == p["id"])
        gone = len({sid for sid in q["slots"] if sid in its})
        q["slots"] = [None if sid in its else sid for sid in q["slots"]]
        self._commit(presets, p["id"])
        log.info("overlay preset %s: a category's %d sounds taken off", p["id"], gone)
        usage.used("overlay-preset-category-off")
        busy.toast(self.window(), _("Took {count} out of {name}", count=count(gone),
                                    name=html.escape(name)),
                   "ok", action=(_("Undo"), lambda: self._put_back(before)))

    def _put_back(self, before: dict):
        """Undo: the preset as it was."""
        now = [before if q["id"] == before["id"] else q for q in self.ov.s.presets]
        self._commit(copy.deepcopy(now), self.ov.s.preset)

    def add_category(self, cat: str, sub: str, name: str):
        """Every sound of a category that isn't on a tile yet, in the pads' order, onto the
        empty tiles. The grid grows (as square as it can) until they fit, up to the most
        tiles a preset can have."""
        p = self._preset()
        if p is None:
            return
        before = copy.deepcopy(p)
        presets = copy.deepcopy(self.ov.s.presets)
        q = next(q for q in presets if q["id"] == p["id"])
        while True:
            showing = {q["slots"][i] for i, __ in preset_cells(q, KEYSETS[self.ov.s.keys])}
            new = [sid for sid in self._in(cat, sub) if sid not in showing]
            empty = self._empty(q)
            if len(new) <= len(empty) or q["cols"] == q["rows"] == MAX_SIDE:
                break
            taller = q["rows"] < MAX_SIDE and (q["rows"] < q["cols"] or q["cols"] == MAX_SIDE)
            q["rows" if taller else "cols"] += 1
            q["slots"] += [None] * max(0, q["cols"] * q["rows"] - len(q["slots"]))
        name = html.escape(name)
        if not new:
            busy.toast(self.window(), _("Everything in {category} is already in this preset.",
                                        category=name), "ok")
            return
        added = min(len(new), len(empty))
        for i, sid in zip(empty, new):
            q["slots"][i] = sid
        text = ngettext("Added {n} sound from {category}.", "Added {n} sounds from {category}.",
                        added, category=name)
        if left := len(new) - added:
            text += " " + _("{n} didn't fit: a preset holds {limit} at most.", n=left,
                            limit=MAX_SIDE * MAX_SIDE)
        self._commit(presets, p["id"])
        log.info("overlay preset %s: a category's %d sounds added, %d didn't fit", p["id"], added,
                 left)
        usage.used("overlay-preset-category")
        busy.toast(self.window(), text, "warn" if left else "ok",
                   action=(_("Undo"), lambda: self._put_back(before)))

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
        self.new.setChecked(False)
        self._commit(copy.deepcopy(self.ov.s.presets), self.pick.itemData(i) or "")

    def _name(self, title: str, verb: str, text: str) -> str | None:
        return modalframe.ask_text(self, title, _("Name"), text, verb=verb,
                                   max_len=PRESET_NAME_MAX)

    def add(self):
        if len(self.ov.s.presets) >= MAX_PRESETS:
            return
        name = self._name(_("New preset"), _("Create"),
                          _("Preset {n}", n=len(self.ov.s.presets) + 1))
        presets = copy.deepcopy(self.ov.s.presets)
        if not name or len(presets) >= MAX_PRESETS:
            return
        p = new_preset(name, presets)
        cols, rows = self.starters.size_picked()
        p.update(cols=cols, rows=rows, slots=[None] * (cols * rows))
        if self.starters.populate.isChecked():
            for index, sound in zip(self._empty(p), self.ov.sounds()):
                p["slots"][index] = sound.id
        self.new.setChecked(False)
        presets.append(p)
        self._commit(presets, p["id"])
        log.info("overlay preset %s made: %d x %d, %d sounds", p["id"], cols, rows,
                 sum(1 for s in p["slots"] if s))
        usage.used("overlay-preset-added")
        self.slots[1].setFocus()   # Create is hidden now: on to the first tile

    def rename(self):
        p = self._preset()
        if p is None:
            return
        name = self._name(_("Rename preset"), _("Rename"), p["name"])
        if not name:
            return
        presets = copy.deepcopy(self.ov.s.presets)
        next(q for q in presets if q["id"] == p["id"])["name"] = name[:PRESET_NAME_MAX]
        self._commit(presets, self.ov.s.preset)   # (a game may have switched it meanwhile)

    def duplicate(self):
        p = self._preset()
        presets = copy.deepcopy(self.ov.s.presets)
        if p is None or len(presets) >= MAX_PRESETS:
            return
        twin = new_preset(_("{name} copy", name=p["name"]), presets)
        twin = {**copy.deepcopy(p), "id": twin["id"], "name": twin["name"]}
        presets.insert(presets.index(next(q for q in presets if q["id"] == p["id"])) + 1, twin)
        self._commit(presets, twin["id"])
        log.info("overlay preset %s copied to %s", p["id"], twin["id"])
        usage.used("overlay-preset-duplicated")

    def delete(self):
        p = self._preset()
        if p is None:
            return
        before = self.ov.s.presets
        at = before.index(p)
        self._commit([q for q in before if q["id"] != p["id"]], "")
        log.info("overlay preset %s deleted", p["id"])
        usage.used("overlay-preset-deleted")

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

    def pad_in_use(self) -> bool:
        """Is there a gamepad to speak of? Everyone else isn't told about its buttons."""
        host = self.ov.host
        return hasattr(host, "hotkeys") and overlaypad.in_use(host)

    def ask_button(self, digit: int):
        """Ask for the gamepad button that plays this tile while the overlay is open."""
        from soundboard.ui.kit.controls.hotkeypick import HotkeyDialog
        host, p = self.ov.host, self._preset()
        dlg = HotkeyDialog(host.hotkeys, self, gamepad_only=True)
        combo = dlg.result_combo if dlg.exec() and dlg.result_combo else ""
        dlg.deleteLater()
        host.hkctl.register_hotkeys()   # the capture paused them
        if combo and self._preset() == p and digit in self.slots:
            self.set_button(digit, combo)
            self.slots[digit].setFocus()

    def set_button(self, digit: int, combo: str):
        """Tile `digit`'s gamepad button ("" = none). It comes off any other tile."""
        p = self._preset()
        if p is None:
            return
        if self.ov.pad.reserved(combo):
            busy.toast(self.window(), _("{button} already does something else in the overlay. "
                                        "Pick another, or hold one button and press a second.",
                                        button=html.escape(pads.pretty(combo))), "warn")
            return
        presets = copy.deepcopy(self.ov.s.presets)
        q = next(q for q in presets if q["id"] == p["id"])
        q["pads"] = {s: c for s, c in q.get("pads", {}).items()
                     if c != combo and s != str(digit - 1)}
        if combo:
            q["pads"][str(digit - 1)] = combo
        self._commit(presets, p["id"])

    def swap(self, a: int, b: int):
        p = self._preset()
        if p is None:
            return
        presets = copy.deepcopy(self.ov.s.presets)
        q = next(q for q in presets if q["id"] == p["id"])
        q["slots"][a - 1], q["slots"][b - 1] = q["slots"][b - 1], q["slots"][a - 1]
        self._commit(presets, p["id"])
