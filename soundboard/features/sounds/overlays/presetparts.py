"""The parts of Settings → Overlay → Overlay builder that aren't the tiles: the starter
grids a new preset begins from (Starters), and its size, opacity and colours (LookPanel)."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QActionGroup, QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QButtonGroup, QColorDialog, QGridLayout, QHBoxLayout,
                               QLabel, QMenu, QPushButton, QSlider, QSpinBox, QVBoxLayout,
                               QWidget)

from soundboard.features.sounds.overlays.overlaylook import look
from soundboard.features.sounds.overlays.overlaysettings import (
    MAX_SIDE, OPACITY_MIN, SCALE_MAX)
from soundboard.i18n import _
from soundboard.sounds.config import PAD_COLORS
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.controls.wrapbutton import WrapCheck
from soundboard.ui.kit.panels.panel import icon_button
from soundboard.ui.kit.panels.panellayouts import Flow
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.wheelguard import no_wheel

if TYPE_CHECKING:
    from soundboard.features.sounds.overlays.overlay import Overlay


def _swatch(colour: str, ticked: bool = False, gap: int = 0) -> QIcon:
    """A round dot of `colour`, with an edge (black on a dark button, white on a light one
    didn't show); `ticked`: a check mark on it; `gap`: room between it and a
    button's words."""
    icon = QIcon()
    pm = QPixmap(32 + 2 * gap, 32)
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(icons.lead(gap), 0)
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


def with_label(text: str, *widgets) -> QWidget:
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


def flow_row() -> tuple[QWidget, Flow]:
    box = QWidget()
    flow = Flow(box, gap=8)
    return box, flow


# ---------------------------------------------------------------------------- a new one
STARTERS = ((3, 3), (6, 1), (1, 6), (5, 2), (4, 4))


class GridSample(QPushButton):
    """A miniature of the layout above its dimensions, using the current theme."""

    def __init__(self, cols, rows):
        super().__init__()
        self.cols, self.rows = cols, rows
        self.setCheckable(True)
        self.label = f"{cols} × {rows}"
        self.setAccessibleName(self.label)
        self.setToolTip(_("New preset") + " · " + self.label)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def sizeHint(self):  # noqa: N802 - Qt
        fm = self.fontMetrics()
        return QSize(max(80, fm.horizontalAdvance(self.label) + 20), 60 + fm.height())

    def paintEvent(self, event):  # noqa: N802 - Qt
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        token = "on_accent" if self.isChecked() else "accent_text"
        ink = QColor(theme.T[token if self.isEnabled() else "muted"])
        side = min(10, 42 / self.rows - 2, (self.width() - 14) / self.cols - 2)
        pitch = side + 2
        for y in range(self.rows):
            for x in range(self.cols):
                ink.setAlphaF(1 if self.hasFocus() or self.underMouse() or (x + y) % 3 == 0
                              else 0.55)
                p.setBrush(ink)
                left = (self.width() - self.cols * pitch) / 2 + 1 + x * pitch
                top = (54 - self.rows * pitch) / 2 + 1 + y * pitch
                p.drawRoundedRect(QRectF(left, top, side, side), 2, 2)
        token = "on_accent" if self.isChecked() else "text"
        p.setPen(QColor(theme.T[token if self.isEnabled() else "muted"]))
        p.drawText(self.rect().adjusted(0, 48, 0, -6), Qt.AlignmentFlag.AlignCenter, self.label)
        p.end()


class Starters(QWidget):
    """The grids to begin a preset from, or Custom with its columns and rows, whether to
    copy the category's sounds in, and Create."""

    def __init__(self, has_sounds: bool):
        super().__init__()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        intro = QLabel(_("Choose a layout to customize."))
        intro.setWordWrap(True)
        v.addWidget(intro)
        samples, flow = flow_row()
        self.layouts = QButtonGroup(self)
        for c, r in STARTERS:
            sample = GridSample(c, r)
            self.layouts.addButton(sample)
            sample.setChecked((c, r) == STARTERS[0])
            flow.addWidget(sample)
        self.custom = QPushButton(_("Custom"))
        icons.set_icon(self.custom, "edit", "accent_text")
        self.custom.setCheckable(True)
        self.layouts.addButton(self.custom)
        self.custom.setMinimumHeight(sample.sizeHint().height())
        flow.addWidget(self.custom)
        v.addWidget(samples)
        self.dimensions, dims = flow_row()
        self.cols, self.rows = QSpinBox(), QSpinBox()
        for box, label in ((self.cols, _("Columns")), (self.rows, _("Rows"))):
            box.setRange(1, MAX_SIDE)
            box.setValue(3)
            box.setAlignment(Qt.AlignmentFlag.AlignCenter)
            box.setAccessibleName(label)
            no_wheel(box)
            dims.addWidget(with_label(label, box))
        self.dimensions.hide()
        self.custom.toggled.connect(self.dimensions.setVisible)
        v.addWidget(self.dimensions)
        self.populate = WrapCheck(_("Copy sounds from this category"))
        self.populate.setChecked(has_sounds)
        self.create_btn = QPushButton(_("Create"))
        self.create_btn.setObjectName("primary")
        confirm, controls = flow_row()
        controls.addWidget(self.populate)
        controls.addWidget(self.create_btn)
        v.addWidget(confirm)

    def size_picked(self) -> tuple[int, int]:
        """(columns, rows) of the grid that's ticked."""
        b = self.layouts.checkedButton()
        if isinstance(b, GridSample):
            return b.cols, b.rows
        return self.cols.value(), self.rows.value()


# ---------------------------------------------------------------------------- its look
class LookPanel(QWidget):
    """Size, opacity and colours: the preset's own, or with Follow Sounds the ones every
    preset without its own uses."""

    def __init__(self, overlay: Overlay, set_look):
        """`set_look(key, value)`: change one; None or "" for back to the default."""
        super().__init__()
        self.ov, self._set = overlay, set_look
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        self.scope = QLabel()
        self.scope.setWordWrap(True)
        self.scope.setObjectName("hint")
        v.addWidget(self.scope)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setColumnStretch(1, 1)
        self.sliders: dict[str, QSlider] = {}
        self.values: dict[str, QLabel] = {}
        self.resets: dict[str, QPushButton] = {}
        for i, (key, title, low, high) in enumerate((("scale", _("Size"), 60, SCALE_MAX),
                                                    ("opacity", _("Opacity"), OPACITY_MIN, 100))):
            sl = self.sliders[key] = QSlider(Qt.Orientation.Horizontal)
            sl.setAccessibleName(title)
            sl.setRange(low, high)
            no_wheel(sl)
            sl.valueChanged.connect(lambda value, k=key: self._set(k, value))
            val = self.values[key] = QLabel()
            val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            reset = self.resets[key] = icon_button("reload", title + " · " + _("Default"))
            keep = reset.sizePolicy()   # hidden, it keeps its room: the slider stays put
            keep.setRetainSizeWhenHidden(True)
            reset.setSizePolicy(keep)
            reset.clicked.connect(lambda checked=False, k=key: self._reset(k))
            for col, item in enumerate((QLabel(title), sl, val, reset)):
                grid.addWidget(item, i, col)
        v.addLayout(grid)
        colours, row = flow_row()
        self.colours: dict[str, QPushButton] = {}
        for key, text, name in (("bg", _("Background"), _("Background colour")),
                                ("tile", _("Tiles"), _("Tile colour"))):
            b = self.colours[key] = QPushButton(text + " ▾")
            b.setToolTip(name)
            b.setAccessibleName(name)
            b.clicked.connect(lambda __=False, k=key: self._colour_menu(k))
            row.addWidget(b)
        v.addWidget(colours)
        self._fit_values()

    def changeEvent(self, e):  # noqa: N802 - Qt
        super().changeEvent(e)
        if e.type() in (QEvent.Type.StyleChange, QEvent.Type.FontChange):
            self._fit_values()   # a theme's font can be wider

    def _fit_values(self):
        """Room for the widest value, so the slider keeps its length as it moves."""
        for val in getattr(self, "values", {}).values():
            val.ensurePolished()
            val.setFixedWidth(max(48, 2 + val.fontMetrics().horizontalAdvance(
                _("{percent}%", percent=SCALE_MAX))))

    def refresh(self):
        s, p = self.ov.s, self.ov.preset()
        self.scope.setText(_("Changes apply only to this preset.") if p else
                           _("These defaults apply to presets unless you override them."))
        for key, value in (("scale", self.ov.scale()), ("opacity", self.ov.opacity())):
            sl = self.sliders[key]
            sl.blockSignals(True)
            sl.setValue(value)
            sl.blockSignals(False)
            self.values[key].setText(_("{percent}%", percent=value))
            reset = self.resets[key]
            reset.setVisible(p is not None)
            own = p is not None and key in p
            reset.setEnabled(own)
            icons.recolor(reset, "accent" if own else None)
            reset.setToolTip(_("Default ({percent}%)", percent=getattr(s, key)))
        L = look(self.ov)
        for key, colour in (("bg", L["panel"]), ("tile", L["tile"])):
            self.colours[key].setIcon(_swatch(colour, gap=4))
            self.colours[key].setIconSize(QSize(20, 16))

    def _reset(self, key: str):
        self.sliders[key].setFocus()   # the button turns off next: don't lose the keyboard
        self._set(key, None)

    def _colour_menu(self, key: str):
        menu = self.colour_menu(key)
        b = self.colours[key]
        menu.exec(b.mapToGlobal(b.rect().bottomLeft()))
        menu.deleteLater()

    def colour_menu(self, key: str) -> QMenu:
        """Default, black, white, the pads' colours, or any other."""
        from soundboard.features.sounds.editor.dialogs import COLOUR_NAMES
        p = self.ov.preset()
        pid = self.ov.s.preset
        now = (p or self.ov.s.to_dict()).get(key) or ""

        def use(colour: str):   # not on another preset, switched to in a game meanwhile
            if self.ov.s.preset == pid:
                self._set(key, colour)
        menu, group = QMenu(self), QActionGroup(self)
        menu.aboutToHide.connect(group.deleteLater)
        named = {"#000000": _("Black"), "#ffffff": _("White"), **COLOUR_NAMES}
        fallback = getattr(self.ov.s, key) if p else ""
        rows = [("", _("Default"), fallback or theme.T["bg" if key == "bg" else "card"]),
                *((c, named.get(c, c), c) for c in ("#000000", "#ffffff", *PAD_COLORS))]
        if now and now not in named:
            rows.append((now, _("Custom"), now))
        for value, text, colour in rows:
            a = menu.addAction(_swatch(colour, value == now), text, lambda c=value: use(c))
            a.setCheckable(True)
            a.setChecked(value == now)
            group.addAction(a)
        menu.addSeparator()

        def wheel():   # once the menu has closed, so the dialog sits over the window
            L = look(self.ov)
            c = QColorDialog.getColor(QColor(L["panel" if key == "bg" else "tile"]),
                                      self.window(), _("Pick a colour"))
            if c.isValid():
                use(c.name())
        menu.addAction(icons.icon("palette"), _("Custom colour…"), wheel)
        return menu
