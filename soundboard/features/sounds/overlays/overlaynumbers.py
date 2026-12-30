"""The numbers over the list in the overlay editor's Layout tab (`Numbers`): where the piece
picked is and how big it is, or, with none picked, how big the whole overlay is. They follow
what's dragged on the canvas, and typing one moves or resizes it. The sounds' cards have a
slider as well, for all of them at once."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QGridLayout, QHBoxLayout, QLabel, QSlider, QSpinBox, QVBoxLayout,
                               QWidget)

from soundboard.i18n import _
from soundboard.ui.kit.wheelguard import no_wheel
from soundboard.features.sounds.overlays.overlaypieces import NAMES

ONE_ROW = 520    # from this wide all of them are in one row
FIELD = 150      # a number and its name: no wider
# its number -> (written before it, what it is)
BOXES = {"x": ("X", _("From the left")), "y": ("Y", _("From the top")),
         "scale": (_("Size"), _("Size")), "w": (_("Width"), _("Width")),
         "h": (_("Height"), _("Height"))}


class Numbers(QWidget):
    """`typed(numbers)`: one was changed, by its name in BOXES. `slid(percent, done)`: the
    cards' size, not `done` while the slider is held."""
    typed = Signal(dict)
    slid = Signal(int, bool)

    def __init__(self):
        super().__init__()
        v = QVBoxLayout(self)
        v.setContentsMargins(8, 0, 8, 0)
        v.setSpacing(8)
        self.title = QLabel()
        self.title.setObjectName("pointtitle")
        v.addWidget(self.title)
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(10)
        self.grid.setVerticalSpacing(8)
        v.addLayout(self.grid)
        self.box: dict[str, QSpinBox] = {}
        self.field: dict[str, QWidget] = {}
        for key, (short, name) in BOXES.items():
            box = self.box[key] = QSpinBox()
            box.setObjectName("stepper")
            box.setKeyboardTracking(False)   # (typing "150" mustn't go to 1 and 15 first)
            box.setAccessibleName(name)
            box.setToolTip(name)
            box.setFixedSize(64, 32)
            box.lineEdit().setTextMargins(6, 0, 0, 0)
            no_wheel(box)
            box.valueChanged.connect(lambda n, k=key: self.typed.emit({k: n}))
            label = QLabel(short)
            label.setToolTip(name)
            label.setBuddy(box)
            field = self.field[key] = QWidget(self)
            field.setMaximumWidth(FIELD)
            row = QHBoxLayout(field)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(4)
            row.addWidget(label, 1)
            row.addWidget(box)
        self.box["scale"].setSuffix("%")
        self.cards = QWidget()
        self.cards.setMaximumWidth(2 * FIELD + 10)
        both, row = QVBoxLayout(self.cards), QHBoxLayout()
        both.setContentsMargins(0, 0, 0, 0)
        both.setSpacing(4)
        self.slider, self.percent = QSlider(Qt.Orientation.Horizontal), QLabel()
        self.slider.setAccessibleName(_("Card size"))
        no_wheel(self.slider)
        self.slider.valueChanged.connect(
            lambda n: self.slid.emit(n, not self.slider.isSliderDown()))
        self.slider.sliderReleased.connect(lambda: self.slid.emit(self.slider.value(), True))
        row.addWidget(QLabel(_("Card size")), 1)
        row.addWidget(self.percent)
        both.addLayout(row)   # (over the slider: a long word beside it would leave no room)
        both.addWidget(self.slider)
        self.cards.hide()
        v.addWidget(self.cards)
        self._laid: tuple | None = None
        self._lay(True)

    def _lay(self, whole: bool):
        """The fields that count now: in two rows, or one where there's room."""
        one = self.width() >= ONE_ROW
        # (more room than they take: each stays by its name)
        self.grid.setColumnStretch(4, 1 if self.width() > 2 * FIELD + 30 else 0)
        # (the size has a row to itself: a long word for it may take more than its half)
        half = min(FIELD, (self.width() - 26) // 2)
        size = self.field["scale"]
        size.setFixedWidth(max(size.minimumSizeHint().width(), half))
        if self._laid == (one, whole):
            return
        self._laid = one, whole
        top = ("scale",) if whole else ("x", "y")
        for key, field in self.field.items():
            self.grid.removeWidget(field)
            field.setVisible(key in (*top, "w", "h"))
        for i, key in enumerate((*top, "w", "h")):
            row, col = (0, i) if one else (0, i) if key in top else (1, "wh".index(key))
            self.grid.addWidget(self.field[key], row, col, 1, 2 if key == "scale" and not one
                                else 1)
        for col in range(4):
            self.grid.setColumnStretch(col, 2 if one or col < 2 else 0)

    def resizeEvent(self, e):  # noqa: N802 - Qt
        super().resizeEvent(e)
        if self._laid is not None:
            self._lay(self._laid[1])

    def show_numbers(self, piece: str, now: dict[str, int],
                     limits: dict[str, tuple[int, int]], boxed: bool):
        """`boxed`: the overlay has a background, so its box can be bigger than its pieces."""
        whole = "scale" in now
        self.title.setText(_("Whole overlay") if whole else NAMES.get(piece, ""))
        self._lay(whole)
        for key, n in now.items():
            box = self.box[key]
            box.blockSignals(True)
            low, high = limits[key]
            box.setRange(min(low, n), max(high, n))   # (dragged further than can be typed)
            box.setValue(n)
            box.blockSignals(False)
        for key in "wh":
            self.field[key].setEnabled(not whole or boxed)

    def show_cards(self, now: tuple[int, int, int] | None):
        """The cards' size, its smallest and its biggest; None: they aren't what's picked."""
        self.cards.setVisible(now is not None)
        if now is None:
            return
        size, low, high = now
        self.slider.blockSignals(True)
        self.slider.setRange(min(low, size), max(high, size))
        self.slider.setValue(size)
        self.slider.blockSignals(False)
        self.percent.setText(_("{percent}%", percent=size))
