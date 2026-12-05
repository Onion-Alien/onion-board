"""The Sounds tab's volume pop-up: a ▾ beside *Sounds for others* opens a small card
with Quiet / Normal / Max and a box that takes an exact volume to two decimals
(0.50 %: the slider's whole percents stopped at 1 %, still too loud for one player).
Its two arrow buttons, the arrow keys and the mouse wheel over it (no click first)
step it: 0.1 % at a time under 10 %, 1 % from there up.
It sets the same volume as the slider beside it (`VolumeControl.set_value`).
A click outside it, Escape or the ▾ again closes it."""
from __future__ import annotations

import time

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtWidgets import (QAbstractSpinBox, QApplication, QDialog, QDoubleSpinBox,
                               QHBoxLayout, QLabel, QPushButton, QVBoxLayout)

from soundboard.i18n import _
from soundboard.ui.kit import fit, icons
from soundboard.ui.kit.panelcontrols import VolumeControl
from soundboard.ui.window.responsive import touch

TOP = 300.0   # % the box takes: as far as the slider goes


def presets() -> list[tuple[str, float]]:
    """(name, %) for each preset button."""
    return [(_("Quiet"), 50.0), (_("Normal"), 100.0), (_("Max"), TOP)]


FINE_BELOW = 10.0   # % under which a step is FINE, not 1 %
FINE = 0.1


class _ExactBox(QDoubleSpinBox):
    """0.00-300.00 %. A step (arrow, key, wheel) is FINE under FINE_BELOW %, 1 % above;
    the wheel works while the mouse is over it, focused or not."""

    def __init__(self):
        super().__init__()
        self.setObjectName("volexact")   # its text spans the box (themesheet.py)
        self.setFocusPolicy(Qt.FocusPolicy.WheelFocus)

    def stepBy(self, steps: int):
        v = self.value()
        for _i in range(abs(steps)):
            up = steps > 0
            fine = v < FINE_BELOW or (v == FINE_BELOW and not up)
            v += (FINE if fine else 1.0) * (1 if up else -1)
            v = round(min(max(v, self.minimum()), self.maximum()), 2)
        self.setValue(v)

    def wheelEvent(self, e):
        notches = e.angleDelta().y() // 120
        if notches:
            self.stepBy(notches)
        e.accept()   # never scrolls what's under the pop-up


class VolumePresetsButton(QPushButton):
    """The ▾ that opens the pop-up for `vol` (the Sounds for others volume)."""

    def __init__(self, vol: VolumeControl):
        super().__init__()
        self._room = True   # off while the title is only its speaker icon (set_compact)
        self._title: QLabel | None = None
        self.vol = vol
        self.setObjectName("iconbutton")
        self.setProperty("quiet", True)
        icons.set_icon(self, "fold_open", size=16)
        tip = _("Volume presets and an exact volume")
        self.setToolTip(tip)
        self.setAccessibleName(tip)
        self.setFixedSize(24, 24)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hidden_at = 0.0

        self.pop = QDialog(self, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        fit.watch(self.pop)
        self.pop.setWindowTitle(_("Sounds for others"))
        self.pop.setProperty("popover", True)   # its edge (theme.py)
        self.pop.setObjectName("transport")
        self.pop.setStyleSheet("QDialog#transport { }")   # (styled whole, as Live controls)
        self.pop.installEventFilter(self)
        v = QVBoxLayout(self.pop)
        v.setContentsMargins(12, 10, 12, 12)
        v.setSpacing(8)

        title = QLabel(_("Sounds for others"))
        title.setStyleSheet("font-weight:700;")
        v.addWidget(title)

        row = QHBoxLayout()
        row.setSpacing(4)
        self.buttons: list[tuple[QPushButton, float]] = []
        for name, pct in presets():
            b = QPushButton(f"{name}\n{pct:g}%")
            b.setObjectName("volpreset")
            b.setCheckable(True)
            b.setAutoDefault(False)   # Enter in the box: the box's number, not Quiet
            b.setMinimumWidth(64)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setAccessibleName(name)
            b.clicked.connect(lambda __=False, pct=pct: self._set(pct))
            self.buttons.append((b, pct))
            row.addWidget(b)
        v.addLayout(row)

        exact = QHBoxLayout()
        exact.setSpacing(6)
        lbl = QLabel(_("Exact"))
        lbl.setObjectName("muted")
        exact.addWidget(lbl)
        exact.addStretch(1)
        self.box = _ExactBox()
        self.box.setRange(0.0, TOP)
        self.box.setDecimals(2)
        self.box.setSingleStep(1.0)
        self.box.setSuffix("%")
        self.box.setKeyboardTracking(False)   # typed: counts on Enter or a pause
        self.box.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.box.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.box.setAccessibleName(_("Exact volume"))
        self.box.setMinimumWidth(84)
        self.box.valueChanged.connect(self._set)
        lbl.setBuddy(self.box)
        exact.addWidget(self.box)
        # the arrows as two buttons of their own: Qt's stacked pair inside the box
        # were each 7 px tall
        self.up_btn = self._arrow("fold_up", _("Louder"), 1)
        self.down_btn = self._arrow("fold_open", _("Quieter"), -1)
        exact.addWidget(self.up_btn)
        exact.addWidget(self.down_btn)
        v.addLayout(exact)

        self.clicked.connect(self._toggle)
        vol.changed.connect(lambda _g: self._show_value())

    def attach_title(self, title: QLabel):
        """The bar's *Sounds for others* opens it too: a narrower window hides this ▾
        first (set_compact), then turns the title into its speaker icon; either way the
        title is the way in."""
        self._title = title
        title.setCursor(Qt.CursorShape.PointingHandCursor)
        title.installEventFilter(self)

    def set_compact(self, compact: bool):
        """No room for the ▾ (or room again): it goes (or comes back), before the title's
        words give way, so the bar is no wider than before it had one."""
        self._room = not compact
        group_shown = not self.vol.isHidden()
        super().setVisible(self._room and group_shown)
        touch(self)   # the bar's layouts measure again (responsive.hide does the same)

    def setVisible(self, visible: bool):
        # (responsive.hide shows and hides the volume group, this with it)
        super().setVisible(visible and self._room)

    def _arrow(self, icon: str, tip: str, step: int) -> QPushButton:
        b = QPushButton()
        b.setObjectName("volstep")
        icons.set_icon(b, icon, size=14)
        b.setToolTip(tip)
        b.setAccessibleName(tip)
        b.setFixedSize(28, 28)
        b.setAutoDefault(False)
        b.setAutoRepeat(True)   # held down: keeps stepping
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(lambda: self.box.stepBy(step))
        return b

    def _set(self, pct: float):
        self.vol.set_value(pct / 100)   # the slider and its box follow; saved, applied
        self._show_value()

    def _show_value(self):
        pct = round(self.vol.value() * 100, 2)
        self.box.blockSignals(True)
        self.box.setValue(min(pct, TOP))
        self.box.blockSignals(False)
        for b, p in self.buttons:
            b.setChecked(abs(p - pct) < 0.005)

    def eventFilter(self, obj, ev):
        if obj is self.pop and ev.type() == QEvent.Type.Hide:
            self._hidden_at = time.monotonic()
        elif (obj is self._title and ev.type() == QEvent.Type.MouseButtonRelease
              and ev.button() == Qt.MouseButton.LeftButton):
            self._toggle()
            return True
        return super().eventFilter(obj, ev)

    def _toggle(self):
        # a click on the ▾ while it's open closes it first (Qt does that on the press):
        # don't open it again on the release
        if time.monotonic() - self._hidden_at < 0.3:
            return
        self.open_pop()

    def open_pop(self):
        self._show_value()
        self.pop.setScreen(self.screen())
        lay = self.pop.layout()
        if lay is not None:
            lay.activate()
        self.pop.adjustSize()
        pos = self.mapToGlobal(QPoint(0, 0))
        area = (QApplication.screenAt(pos) or self.screen()
                or QApplication.primaryScreen()).availableGeometry()
        y = pos.y() - self.pop.height() - 4     # above the bar, unless there's no room
        if y < area.top():
            y = pos.y() + self.height() + 4
        y = max(area.top(), min(y, area.bottom() - self.pop.height() + 1))
        x = pos.x() + self.width() - self.pop.width()   # its right edge on the ▾'s
        x = max(area.left(), min(x, area.right() - self.pop.width() + 1))
        self.pop.move(x, y)
        self.pop.show()
        # the focus on the card, not left in the box with part of its words selected
        self.box.lineEdit().deselect()
        self.pop.setFocus(Qt.FocusReason.PopupFocusReason)
