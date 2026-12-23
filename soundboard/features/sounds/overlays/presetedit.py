"""The overlay editor's Sounds tab: make your own sets of sounds for the in-game overlay,
in a grid of any size (1 to 10 columns and rows; the first nine tiles on the number keys),
and pick which one it shows ("Follow Sounds" shows the Sounds tab's category, nine pads a
page, as before).

Changes apply at once, like in Settings: there's nothing to save. Deleting a
preset offers Undo; it never deletes a sound. A slot keeps the id of a sound that was
deleted since (shown as such), so the sound is back in it if it's restored."""
from __future__ import annotations

import copy
import html
import math
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (QActionGroup, QColor, QDrag, QFont, QFontMetrics, QIcon, QPainter,
                           QPainterPath, QPen, QPixmap)
from PySide6.QtWidgets import (QApplication, QColorDialog, QComboBox, QDialog, QGridLayout,
                               QHBoxLayout, QLabel, QMenu, QPushButton, QSizePolicy, QSpinBox,
                               QStyle, QStyleOptionComboBox, QVBoxLayout, QWidget)

from soundboard.core.diagnostics import hangwatch
from soundboard.i18n import _, ngettext
from soundboard.sounds.boards import tags, thumbs
from soundboard.sounds.config import PAD_COLORS
from soundboard.ui.kit import busy
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.controls.cutcombo import CutCombo
from soundboard.ui.kit.controls.soundticks import ROW_H, SoundTicks
from soundboard.ui.kit.dialogs import modalframe, modals
from soundboard.ui.kit.panels.panel import icon_button
from soundboard.ui.kit.panels.panellayouts import Flow
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.wheelguard import no_wheel
from soundboard.features.sounds.overlays.overlaylook import look
from soundboard.features.sounds.overlays.overlayface import (
    PIC_SHADE, PIC_SHADE_HOVER, _SHADOW, _WHITE, OverlayFace)
from soundboard.features.sounds.overlays.overlaysettings import (
    KEYSETS, MAX_PRESETS, MAX_SIDE, OPACITY_MIN, PRESET_NAME_MAX,
    SCALE_MAX, key_label, new_preset, preset_cells)

if TYPE_CHECKING:
    from soundboard.features.sounds.overlays.overlay import Overlay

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
class PercentPick(QComboBox):
    """Default (85%) or a percentage of its own. Always as wide as its widest choice, asked
    afresh each time: a QComboBox keeps the width it worked out before it had the theme's
    font and padding ("Default (10"), and grew and shrank with what was picked."""

    def __init__(self, name: str, choices: tuple[int, ...]):
        super().__init__()
        self._choices = choices
        self.setAccessibleName(name)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        no_wheel(self)

    def show_value(self, default: int, own: int | None):
        self.clear()
        self.addItem(_("Default ({percent}%)", percent=default), None)
        for n in sorted({*self._choices, *([own] if own else [])}):
            self.addItem(_("{percent}%", percent=n), n)
        self.setCurrentIndex(self.findData(own) if own else 0)

    def sizeHint(self):  # noqa: N802 - Qt
        self.ensurePolished()
        fm, opt = self.fontMetrics(), QStyleOptionComboBox()
        self.initStyleOption(opt)
        widest = fm.horizontalAdvance(_("Default ({percent}%)", percent=max(self._choices)))
        return self.style().sizeFromContents(QStyle.ContentsType.CT_ComboBox, opt,
                                             QSize(widest + 8, max(fm.height(), 14)), self)

    minimumSizeHint = sizeHint  # noqa: N815 - Qt


class PresetPick(CutCombo):
    """The presets' names, a long one cut with "…". As wide as `room` lets it, up to WIDE,
    whatever it says: the buttons after it stay put."""
    NARROW, WIDE = 90, 320

    def __init__(self):
        super().__init__(whole_names=True)
        self.room = self.WIDE
        self.setMinimumWidth(self.NARROW)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def set_room(self, room: int):
        room = max(self.NARROW, min(self.WIDE, room))
        if room != self.room:
            self.room = room
            self.updateGeometry()

    def sizeHint(self):  # noqa: N802 - Qt
        return QSize(self.room, super().sizeHint().height())


def _swatch(colour: str, ticked: bool = False, gap: int = 0) -> QIcon:
    """A round dot of `colour`, with an edge (black on a dark button, white on a light one
    didn't show); `ticked`: a check mark on it; `gap`: room after it, before a button's
    words."""
    icon = QIcon()
    pm = QPixmap(32 + 2 * gap, 32)
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor(theme.T["muted"]), 1))
    p.setBrush(QColor(colour))
    p.drawEllipse(QRectF(1.5, 1.5, 13, 13))
    if ticked:
        ink = "#ffffff" if theme._contrast("#ffffff", colour) >= 3 else "#111111"
        p.setPen(QPen(QColor(ink), 1.8))
        p.drawPolyline([QPointF(5, 8.2), QPointF(7.2, 10.4), QPointF(11.2, 5.8)])
    p.end()
    for state in (QIcon.State.Off, QIcon.State.On):
        icon.addPixmap(pm, QIcon.Mode.Normal, state)
    return icon


def _with_label(text: str, *widgets) -> QWidget:
    """A label and its controls as one piece, so a narrow window wraps them together."""
    box = QWidget()
    row = QHBoxLayout(box)
    row.setContentsMargins(0, 0, 6, 0)
    row.setSpacing(8)
    if text:
        row.addWidget(QLabel(text))
    for w in widgets:
        row.addWidget(w)
    return box


def _flow_row() -> tuple[QWidget, Flow]:
    box = QWidget()
    flow = Flow(box, gap=8)
    return box, flow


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
    """What goes in the Presets card: which set the overlay shows, the buttons to make
    and change presets, and the chosen preset's slots in its keys' layout."""

    def __init__(self, overlay: Overlay, save):
        """`save(settings dict)`: apply the overlay's new settings and write them."""
        super().__init__()
        self.ov, self._save = overlay, save
        both = QVBoxLayout(self)
        both.setContentsMargins(0, 0, 0, 0)
        both.setSpacing(10)
        self._tall = 0   # the height the slots may fill (0: SLOT_MAX each at most)
        # the buttons and the slots: the editor puts them side by side
        self.controls, self.board = QWidget(), QWidget()
        for part in (self.controls, self.board):
            box = QVBoxLayout(part)
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(10)
            both.addWidget(part)
            part.setMinimumWidth(1)   # (its rows follow the width, they never set it)
            part.installEventFilter(self)
        v = self.controls.layout()
        assert isinstance(v, QVBoxLayout)

        shows, row = _flow_row()
        self.pick = PresetPick()
        self.pick.setAccessibleName(_("Overlay shows"))
        self.pick.currentIndexChanged.connect(self._picked)
        no_wheel(self.pick)
        self.pick_box = _with_label(_("Overlay shows"), self.pick)
        row.addWidget(self.pick_box)
        self.new = QPushButton(_("New preset"))
        self.new.clicked.connect(self.add)
        self.more = icon_button("more", _("More options"))
        self.more.clicked.connect(self._menu)
        self.make_box = _with_label("", self.new, self.more)
        row.addWidget(self.make_box)
        v.addWidget(shows)

        self.tools, t = _flow_row()   # what you can do to the preset showing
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
        t.addWidget(_with_label("", self.shape, self.cols, QLabel("×"), self.rows))
        self.size_pick = PercentPick(_("Size"),
                                     (60, 75, 100, 125, 150, 175, 200, 250, SCALE_MAX))
        self.size_pick.activated.connect(
            lambda i: self.set_look("scale", self.size_pick.itemData(i)))
        t.addWidget(_with_label(_("Size"), self.size_pick))
        v.addWidget(self.tools)

        # how it looks: a preset's own, or with Follow Sounds the whole overlay's
        looks, lk = _flow_row()
        self.colours: dict[str, QPushButton] = {}
        for key, text, name in (("bg", _("Background"), _("Background colour")),
                                ("tile", _("Tiles"), _("Tile colour"))):
            b = self.colours[key] = QPushButton(text + " ▾")
            b.setToolTip(name)
            b.setAccessibleName(name)
            b.clicked.connect(lambda __=False, k=key: self._colour_menu(k))
            lk.addWidget(b)
        self.opacity_pick = PercentPick(_("Opacity"),
                                        (OPACITY_MIN, 40, 50, 60, 70, 80, 90, 100))
        self.opacity_pick.activated.connect(
            lambda i: self.set_look("opacity", self.opacity_pick.itemData(i)))
        self.opacity_box = _with_label(_("Opacity"), self.opacity_pick)
        lk.addWidget(self.opacity_box)
        v.addWidget(looks)

        self.action_row, actions = _flow_row()
        self.fill = QPushButton(_("Fill empty slots"))
        self.fill.setObjectName("primary")
        self.fill.clicked.connect(self._fill)
        actions.addWidget(self.fill)
        self.whole = QPushButton(_("Add category") + " ▾")
        self.whole.setToolTip(_("Adds every sound in a category. The grid grows to fit them."))
        self.whole.clicked.connect(self._categories)
        actions.addWidget(self.whole)
        preview = QPushButton(_("Show on screen"))
        preview.clicked.connect(lambda: self.ov.preview(6))
        actions.addWidget(preview)
        self.count = QLabel()   # last: its width changes, and nothing is after it to move
        self.count.setObjectName("hint")
        self.count.setMinimumHeight(preview.sizeHint().height())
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
        self.opacity_box.setVisible(p is not None)   # (the overlay's own has its slider)
        L = look(self.ov)
        for key, colour in (("bg", L["panel"]), ("tile", L["tile"])):
            self.colours[key].setIcon(_swatch(colour, gap=4))
            self.colours[key].setIconSize(QSize(20, 16))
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
            self.size_pick.show_value(s.scale, p.get("scale"))
            self.opacity_pick.show_value(s.opacity, p.get("opacity"))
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
                                             by_id.get(sid or ""))
            active = next((b for b in self.slots.values() if b.underMouse() or b.hasFocus()), None)
            self.describe(active)
            self._fit_slots()
            keys = " / ".join(key_label(ks[k]) for k in ("prev", "next", "preset"))
            self.hint.setText(_("In a game, {key} switches presets.", key=keys)
                              + " " + _("Or click the arrows at the top of the overlay.")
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
        return False

    def _fit_pick(self):
        """The preset's name takes what New preset and ⋯ leave of the row, or a row of its
        own where that's too little."""
        words = self.pick_box.sizeHint().width() - self.pick.sizeHint().width()
        room = self.controls.width() - words
        beside = room - self.new.sizeHint().width() - self.more.width() - 8 - 14
        self.pick.set_room(beside if beside >= 150 else room)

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

    def set_look(self, key: str, value):
        """`key` ("scale", "opacity", "bg", "tile") of the preset showing, or of the whole
        overlay with Follow Sounds. None or "": back to the default."""
        p = self._preset()
        if p is None:
            d = self.ov.s.to_dict()
            d[key] = value
            self._save(d)
            self.refresh()
            return
        presets = copy.deepcopy(self.ov.s.presets)
        q = next(q for q in presets if q["id"] == p["id"])
        if value:
            q[key] = value
        else:
            q.pop(key, None)
        self._commit(presets, p["id"])

    def _colour_menu(self, key: str):
        menu = self.colour_menu(key)
        b = self.colours[key]
        menu.exec(b.mapToGlobal(b.rect().bottomLeft()))
        menu.deleteLater()

    def colour_menu(self, key: str) -> QMenu:
        """Default, black, white, the pads' colours, or any other."""
        from soundboard.features.sounds.editor.dialogs import COLOUR_NAMES
        now = (self._preset() or self.ov.s.to_dict()).get(key) or ""
        menu, group = QMenu(self), QActionGroup(self)
        menu.aboutToHide.connect(group.deleteLater)
        named = {"#000000": _("Black"), "#ffffff": _("White"), **COLOUR_NAMES}
        fallback = getattr(self.ov.s, key) if self._preset() else ""
        rows = [("", _("Default"), fallback or theme.T["bg" if key == "bg" else "card"]),
                *((c, named.get(c, c), c) for c in ("#000000", "#ffffff", *PAD_COLORS))]
        if now and now not in named:
            rows.append((now, _("Custom"), now))
        for value, text, colour in rows:
            a = menu.addAction(_swatch(colour, value == now), text,
                               lambda c=value: self.set_look(key, c))
            a.setCheckable(True)
            a.setChecked(value == now)
            group.addAction(a)
        menu.addSeparator()

        def wheel():   # once the menu has closed, so the dialog sits over the window
            L = look(self.ov)
            c = QColorDialog.getColor(QColor(L["panel" if key == "bg" else "tile"]),
                                      self.window(), _("Pick a colour"))
            if c.isValid():
                self.set_look(key, c.name())
        menu.addAction(icons.icon("palette"), _("Custom colour…"), wheel)
        return menu

    def _categories(self):
        menu = self.category_menu()
        menu.exec(self.whole.mapToGlobal(self.whole.rect().bottomLeft()))
        menu.deleteLater()

    def category_menu(self) -> QMenu:
        """All sounds, then each category (and what's inside it) with how many it has."""
        cfg = self.ov.host.cfg
        views = [("", "", _("All sounds"))]
        for c in cfg.categories:
            views.append((c, "", c))
            views += [(c, sub, f"{c} / {sub}") for sub in cfg.subcategories.get(c, [])]
        menu = QMenu(self)
        for cat, sub, text in views:
            n = len(self._in(cat, sub))
            a = menu.addAction(f"{text}  ({n})".replace("&", "&&"),
                               lambda c=cat, s=sub, t=text: self.add_category(c, s, t))
            a.setEnabled(n > 0)
        return menu

    def _in(self, cat: str, sub: str) -> list[str]:
        cfg = self.ov.host.cfg
        return [m.id for m in cfg.sounds
                if tags.in_view(m.tags, cat, sub, cfg.hidden_from_all)]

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

        def undo():
            now = [before if x["id"] == before["id"] else x for x in self.ov.s.presets]
            self._commit(copy.deepcopy(now), self.ov.s.preset)
        busy.toast(self.window(), text, "warn" if left else "ok", action=(_("Undo"), undo))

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
